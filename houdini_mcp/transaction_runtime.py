"""Server-side transaction runtime shared by mutating MCP wrappers."""

from __future__ import annotations

import inspect
import os
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .adapters.revision import scene_revision
from .connection import HoudiniConnectionError, ensure_connected, get_connection
from .tools._common import _handle_connection_error, is_connection_error
from .tools.transactions import (
    RollbackConflict,
    TransactionConflict,
    TransactionManager,
    TransactionPolicy,
    TransactionRecord,
)

_manager: TransactionManager | None = None
_manager_endpoint: tuple[str, int] | None = None
_manager_connection: Any = None
_manager_init_lock = threading.Lock()
# Manager identity can change on reconnect; the mutation boundary must not.
_mutation_lock = threading.Lock()
_owner = threading.local()


@contextmanager
def _exclusive(*, wait: bool, operation: str) -> Iterator[None]:
    if getattr(_owner, "active", False) or not _mutation_lock.acquire(blocking=wait):
        raise TransactionConflict("A scene transaction is active")
    try:
        _owner.active = True
        yield
    except Exception as error:
        if not isinstance(error, HoudiniConnectionError) and not is_connection_error(error):
            raise
        # Reset before the next waiting writer can reconnect.
        result = _handle_connection_error(error, operation)
        result.update(outcome="unknown", retry_safe=False)
        raise TransactionConnectionLoss(result) from error
    finally:
        _owner.active = False
        _mutation_lock.release()


def _revision_reader(connection: Any):
    # Send only fixed package source, once per connection. No scene or user strings.
    if connection is not None and callable(getattr(connection, "execute", None)):
        try:
            namespace = connection.builtin.dict()
            connection.builtin.exec(inspect.getsource(scene_revision), namespace)
            return namespace["scene_revision"]
        except (ImportError, AttributeError, KeyError, OSError) as exc:
            raise HoudiniConnectionError(
                "Unable to initialize the scene revision reader over classic hrpyc"
            ) from exc

    return scene_revision


def transaction_manager(host: str, port: int) -> TransactionManager:
    global _manager, _manager_endpoint, _manager_connection
    endpoint = (host, port)
    with _manager_init_lock:
        hou = ensure_connected(host, port)
        connection = get_connection()
        if (
            _manager is None
            or _manager_endpoint != endpoint
            or _manager.hou is not hou
            or _manager_connection is not connection
        ):
            revision = _revision_reader(connection)
            checkpoint_dir = Path(
                os.getenv(
                    "HOUDINI_MCP_CHECKPOINT_DIR",
                    str(Path(tempfile.gettempdir()) / "houdini-mcp-checkpoints"),
                )
            )
            audit_path = Path(
                os.getenv(
                    "HOUDINI_MCP_TRANSACTION_AUDIT",
                    str(Path(tempfile.gettempdir()) / "houdini-mcp-transactions.jsonl"),
                )
            )
            _manager = TransactionManager(
                hou,
                lambda: str(revision(hou)),
                capture_before=False,
                scoped_revision=lambda paths: str(revision(hou, paths)),
                checkpoint_dir=checkpoint_dir,
                audit_path=audit_path,
            )
            _manager_endpoint = endpoint
            _manager_connection = connection
        return _manager


def _attach_receipt(result: dict[str, Any], record: TransactionRecord) -> None:
    result["_transaction"] = _record_metadata(record)
    if record.result == "no_undo_entry":
        result.update(
            retry_safe=False,
            undo_available=False,
            undo_warning="Edit may have applied without an undo entry. Inspect the scene before retrying.",
        )


def _record_metadata(record: TransactionRecord) -> dict[str, Any]:
    return {
        "transaction_id": record.transaction_id,
        "transaction_policy": record.policy.value,
        "transaction_result": record.result,
        "scene_revision_before": record.before_revision,
        "scene_revision_after": record.after_revision,
        "revision_scope": "affected_paths" if record.affected_paths else "scene",
        "transaction_duration_ms": record.duration_ms,
        "affected_paths": list(dict.fromkeys(record.affected_paths)),
        "external_side_effects": record.side_effects,
        "checkpoint_path": record.checkpoint_path,
    }


@contextmanager
def transactional_tool(
    tool: str,
    *,
    host: str,
    port: int,
    affected_paths: list[str] | None = None,
    caller: str = "mcp-agent",
    session_id: str = "mcp",
) -> Iterator[dict[str, Any]]:
    with _exclusive(wait=True, operation=tool):
        manager = transaction_manager(host, port)
        with manager.begin(
            [tool], affected_paths=affected_paths, caller=caller, session_id=session_id
        ) as transaction:
            result: dict[str, Any] = {}
            yield result
            if result.get("status") == "error" and result.get("outcome") == "not_applied":
                transaction.record.result = "not_applied"
            if tool == "create_node" and result.get("node_path"):
                transaction.record.affected_paths.append(result["node_path"])
            if tool == "create_material" and result.get("material_path"):
                transaction.record.affected_paths.append(result["material_path"])
        _attach_receipt(result, transaction.record)


@contextmanager
def bulk_execution(host: str, port: int, hou: Any, receipt: dict[str, Any]) -> Iterator[None]:
    """The worker owns the lock and undo group even if the caller times out."""
    with _exclusive(wait=False, operation="execute_code"):
        manager = transaction_manager(host, port)
        if manager.hou is not hou:
            raise TransactionConflict("Connection replaced before code execution")
        recording = getattr(hou.undos, "areEnabled", None)
        if recording is not None and not recording():
            receipt.update(outcome="not_applied", undo_available=False)
            raise TransactionConflict("Houdini undo recording is disabled; code was not run")
        tx = manager.begin(
            ["execute_code"],
            policy=TransactionPolicy.UNDOABLE,
            caller="mcp-agent",
            session_id="mcp",
        )
        try:
            with tx:
                tx.add_external_side_effect(
                    "Only Houdini undoable edits are covered; external effects are not reversible"
                )
                yield
        except BaseException:
            receipt.update(retry_safe=False, outcome=tx.record.result)
            raise
        finally:
            _attach_receipt(receipt, tx.record)


class TransactionConnectionLoss(RuntimeError):
    def __init__(self, result: dict[str, Any]):
        super().__init__(result["message"])
        self.result = result


class ToolResultError(RuntimeError):
    def __init__(self, result: dict[str, Any]):
        super().__init__(str(result.get("message", "Tool returned an error")))
        self.result = result


def run_transactional(
    tool: str,
    operation: Any,
    *,
    host: str,
    port: int,
    affected_paths: list[str] | None = None,
) -> dict[str, Any]:
    applied = False
    try:
        with transactional_tool(
            tool, host=host, port=port, affected_paths=affected_paths
        ) as container:
            result = operation()
            if result.get("status") == "error" and result.get("outcome") == "not_applied":
                container.update(result)
                return container
            if result.get("status") in {"error", "partial"}:
                raise ToolResultError(result)
            container.update(result)
            applied = True
        return container
    except ToolResultError as error:
        return {**error.result, "transaction_aborted": True}
    except RollbackConflict as error:
        cause = error.__cause__
        original = cause.result if isinstance(cause, ToolResultError) else {"message": str(cause)}
        return {
            **original,
            "status": "error",
            "transaction_aborted": True,
            "outcome": "unknown_consistency",
            "retry_safe": False,
            "rollback_error": str(error),
        }
    except TransactionConflict as error:
        return {"status": "conflict", "error": "transaction_conflict", "message": str(error)}
    except TransactionConnectionLoss as error:
        if applied:
            return {
                **error.result,
                "phase": "post_write_verification",
                "retry_safe": False,
                "message": "Tool returned success but transaction verification lost the connection. Inspect the scene before retrying.",
            }
        return error.result
    except Exception as error:
        if not applied:
            raise
        return {
            "status": "error",
            "phase": "post_write_verification",
            "retry_safe": False,
            "outcome": "unknown_consistency",
            "message": f"Tool returned success but verification failed: {error}",
        }


def undo_last_agent_action(host: str, port: int) -> dict[str, Any]:
    try:
        with _exclusive(wait=False, operation="undo_last_agent_action"):
            record = transaction_manager(host, port).undo_last_agent_action()
        return {"status": "success", "_transaction": _record_metadata(record)}
    except TransactionConnectionLoss as error:
        return error.result
    except TransactionConflict as conflict:
        return {
            "status": "conflict",
            "error": "transaction_conflict",
            "message": str(conflict),
        }


def reset_transaction_runtime() -> None:
    """Test hook; production retains one manager per configured endpoint."""
    global _manager, _manager_endpoint, _manager_connection
    _manager_connection = None
    _manager = None
    _manager_endpoint = None
