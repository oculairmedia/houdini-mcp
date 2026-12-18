"""Node connection and wiring tools.

This module provides tools for connecting, disconnecting, and managing
node connections in Houdini networks.
"""

import logging
from typing import Any

from ._common import (
    _handle_connection_error,
    ensure_connected,
    handle_connection_errors,
    is_connection_error,
)

logger = logging.getLogger("houdini_mcp.tools.wiring")


def _connector_count(node: Any, method_name: str) -> int | None:
    """Number of input/output connectors a node exposes, or None if unknowable.

    ``inputConnectors()``/``outputConnectors()`` exist on every hou.Node, but a
    fake or partially constructed node may not implement them; in that case we
    skip the range check and let Houdini validate. Any failure here means
    "unknown", never "zero".
    """
    try:
        return len(getattr(node, method_name)())
    except Exception as e:  # noqa: BLE001 - any failure means "unknown", not "zero"
        logger.debug(f"Could not count {method_name} on {node}: {e}")
        return None


@handle_connection_errors("connect_nodes")
def connect_nodes(
    src_path: str,
    dst_path: str,
    dst_input_index: int = 0,
    src_output_index: int = 0,
    host: str = "localhost",
    port: int = 18811,
) -> dict[str, Any]:
    """
    Wire output of source node to input of destination node.

    Validates that node types are compatible (e.g., SOP->SOP, OBJ->OBJ) before connecting.
    Automatically disconnects existing connection if the destination input is already wired.

    Args:
        src_path: Path to source node
        dst_path: Path to destination node
        dst_input_index: Input index on destination node (default: 0)
        src_output_index: Output index on source node (default: 0)

    Returns:
        Dict with connection result.

    Example:
        connect_nodes("/obj/geo1/grid1", "/obj/geo1/noise1")  # Connect grid -> noise
        connect_nodes("/obj/geo1/grid1", "/obj/geo1/merge1", dst_input_index=1)
    """
    hou = ensure_connected(host, port)

    # Get both nodes
    src_node = hou.node(src_path)
    if src_node is None:
        return {
            "status": "error",
            "outcome": "not_applied",
            "message": f"Source node not found: {src_path}",
        }

    dst_node = hou.node(dst_path)
    if dst_node is None:
        return {
            "status": "error",
            "outcome": "not_applied",
            "message": f"Destination node not found: {dst_path}",
        }

    # Validate compatible node types
    # Get category name (e.g., "Sop", "Object", "Dop")
    try:
        src_category = src_node.type().category().name()
        dst_category = dst_node.type().category().name()

        if src_category != dst_category:
            return {
                "status": "error",
                "message": f"Incompatible node types: {src_category} -> {dst_category}. "
                f"Cannot connect {src_path} ({src_category}) to {dst_path} ({dst_category})",
            }
    except Exception as e:
        logger.warning(f"Could not validate node categories: {e}")
        # Continue if category check fails - let Houdini validate

    # Refuse an index the node does not have before touching setInput(). hou
    # raises a generic error for an out-of-range index; name the offending
    # side so the caller can correct it without a round trip.
    for label, node, index, count_fn in (
        ("dst_input_index", dst_node, dst_input_index, "inputConnectors"),
        ("src_output_index", src_node, src_output_index, "outputConnectors"),
    ):
        connector_count = _connector_count(node, count_fn)
        if index < 0 or (connector_count is not None and index >= connector_count):
            if connector_count is not None:
                message = (
                    f"{label}={index} is out of range for {node.path()} (0..{connector_count - 1})"
                )
            else:
                message = f"{label}={index} must be >= 0"
            return {
                "status": "error",
                "error": "invalid_input",
                "message": message,
                "node": node.path(),
                label: index,
                "available": connector_count,
            }

    # Check if destination input is already connected
    existing_inputs = dst_node.inputs()
    if dst_input_index < len(existing_inputs) and existing_inputs[dst_input_index] is not None:
        existing_src = existing_inputs[dst_input_index]
        logger.info(
            f"Disconnecting existing connection from {existing_src.path()} to {dst_path}[{dst_input_index}]"
        )

    observed, truncated = _downstream(dst_node)
    before = [_reported_errors(node) for node in observed.values()]
    try:
        dst_node.setInput(dst_input_index, src_node, src_output_index)
    except Exception as exc:
        if not is_connection_error(exc):
            raise
        # Losing the RPC reply does not mean Houdini rejected the edit.
        failure = _handle_connection_error(exc, "connect_nodes")
        failure.update(
            outcome="unknown",
            retry_safe=False,
            phase="wire_write",
            destination_node=dst_path,
            destination_input_index=dst_input_index,
        )
        return failure

    # A successful setInput call alone does not establish which output was wired.
    try:
        wire = next(
            (w for w in dst_node.inputConnections() if w.inputIndex() == dst_input_index), None
        )
        source = wire.inputNode() if wire is not None else None
        if wire is None or (
            source is not None
            and (source.path() != src_node.path() or wire.outputIndex() != src_output_index)
        ):
            return {
                "status": "partial",
                "error": "wire_mismatch",
                "destination_node": dst_path,
                "destination_input_index": dst_input_index,
                "retry_safe": False,
                "message": "Requested wire was not observed. Inspect the destination before retrying.",
            }
        wire_unknown = source is None
    except Exception as exc:
        if is_connection_error(exc):
            failure = _handle_connection_error(exc, "connect_nodes")
            failure.update(outcome="unknown", retry_safe=False, phase="wire_verification")
            return failure
        wire_unknown = True

    result = {
        "status": "success",
        "message": f"Connected {src_path} -> {dst_path}",
        "source_node": src_path,
        "destination_node": dst_path,
        "source_output_index": src_output_index,
        "destination_input_index": dst_input_index,
    }
    findings = []
    unknown = 0
    pending = []
    for (path, node), old in zip(observed.items(), before, strict=True):
        try:
            # Last-cook errors cannot verify an edit that has not cooked yet.
            needs_cook = getattr(node, "needsToCook", None)
            if needs_cook is not None and needs_cook():
                pending.append(path)
                continue
            current = _reported_errors(node)
        except Exception as exc:
            if not is_connection_error(exc):
                unknown += 1
                continue
            failure = _handle_connection_error(exc, "connect_nodes")
            failure.update(outcome="unknown", retry_safe=False, phase="post_write_diagnostics")
            return failure
        if old is None or current is None:
            unknown += 1
            continue
        new = sorted(current - old)
        if new:
            findings.append({"node": path, "count": len(new), "errors": [e[:160] for e in new[:2]]})
    if findings or unknown or pending or truncated or wire_unknown:
        diagnostics: dict[str, Any] = {"state": "new_errors" if findings else "unknown"}
        if wire_unknown:
            diagnostics["wire"] = "unverified"
        if findings:
            diagnostics["findings"] = findings[:2]
        if unknown:
            diagnostics["unavailable"] = unknown
        if pending:
            diagnostics["pending_cook"] = pending[:2]
        if truncated or len(findings) > 2 or len(pending) > 2:
            diagnostics.update(truncated=True, checked=len(observed) - unknown - len(pending))
        result["diagnostics"] = diagnostics
    return result


def _downstream(root: Any, limit: int = 8) -> tuple[dict[str, Any], bool]:
    """Keep nearby coverage and spend two extra probes on important outputs."""
    nodes = [root]
    seen = {root.path(): root}
    incomplete = False
    terminals = set()
    junctions = set()
    parents = {}
    edges = 0
    linear = True
    discovery_limit = 4 * limit
    for node in nodes:
        try:
            children = node.outputs()
            if len(children) > 1:
                if linear:
                    # A late split still needs room for its immediate outputs.
                    discovery_limit = min(4 * limit, max(2 * limit, len(nodes) + 2))
                linear = False
                junctions.add(node.path())
            if not children:
                terminals.add(node.path())
            for child in children:
                edges += 1
                if edges > 4 * limit:
                    incomplete = True
                    break
                path = child.path()
                if parents.setdefault(path, node) is not node:
                    junctions.add(path)
                if path in seen:
                    continue
                if len(nodes) >= discovery_limit:
                    incomplete = True
                    continue
                seen[path] = child
                nodes.append(child)
        except Exception as exc:
            if is_connection_error(exc):
                raise
            incomplete = True
        if edges > 4 * limit:
            break
    if len(seen) <= limit:
        return seen, incomplete

    nearby = dict(list(seen.items())[:limit])
    # A long single chain has only one terminal. Sample it without querying
    # display/render flags on every intermediate SOP across RPC.
    if linear and len(seen) > 2 * limit:
        paths = list(seen)
        for path in (paths[-1], paths[len(paths) // 2]):
            nearby[path] = seen[path]
        return nearby, True

    def flagged_output(node: Any) -> bool:
        for flag in ("isDisplayFlagSet", "isRenderFlagSet"):
            try:
                if getattr(node, flag, lambda: False)():
                    return True
            except Exception as exc:
                if is_connection_error(exc):
                    raise
        return False

    priorities = []
    for order, (path, node) in enumerate(list(seen.items())[limit:]):
        priorities.append((not flagged_output(node), path not in terminals, order, path))
    # Keep the two output picks. Trade at most two ordinary nearby probes
    # for unseen splits and joins, protecting flagged outputs in the near set.
    for _, _, _, path in sorted(priorities)[:2]:
        nearby[path] = seen[path]
    if not linear:
        unseen = [path for path in seen if path in junctions and path not in nearby]
        candidates = list(nearby)[1:limit]
        replaceable = (
            p for p in reversed(candidates) if p not in junctions and not flagged_output(seen[p])
        )
        for new, old in zip(unseen[:2], replaceable, strict=False):
            del nearby[old]
            nearby[new] = seen[new]
    return nearby, incomplete or len(nearby) < len(seen)


def _reported_errors(node: Any) -> set[str] | None:
    """Read last-cook messages without triggering a cook or inferring causality."""
    try:
        return set(node.errors())
    except Exception as exc:
        if is_connection_error(exc):
            raise
        return None


@handle_connection_errors("disconnect_node_input")
def disconnect_node_input(
    node_path: str, input_index: int = 0, host: str = "localhost", port: int = 18811
) -> dict[str, Any]:
    """
    Break/disconnect an input connection on a node.

    Args:
        node_path: Path to the node
        input_index: Input index to disconnect (default: 0)

    Returns:
        Dict with disconnection result.

    Example:
        disconnect_node_input("/obj/geo1/noise1")  # Disconnect first input
        disconnect_node_input("/obj/geo1/merge1", input_index=1)  # Disconnect second input
    """
    hou = ensure_connected(host, port)

    node = hou.node(node_path)
    if node is None:
        return {
            "status": "error",
            "outcome": "not_applied",
            "message": f"Node not found: {node_path}",
        }

    # Check if input exists and is connected
    inputs = node.inputs()
    if inputs is None:
        inputs = []

    if input_index < 0 or input_index >= len(inputs):
        return {
            "status": "error",
            "message": f"Input index {input_index} out of range for node {node_path} (has {len(inputs)} inputs)",
        }

    existing_input = inputs[input_index]
    was_connected = existing_input is not None

    # An unresolved indirect wire can appear as None in inputs(). Never remove
    # it under the assumption that the slot is empty.
    if not was_connected:
        try:
            if any(w.inputIndex() == input_index for w in node.inputConnections()):
                return {
                    "status": "error",
                    "error": "unresolved_input",
                    "message": "Inspect the indirect input before disconnecting it",
                }
        except Exception as exc:
            if is_connection_error(exc):
                raise
            return {
                "status": "error",
                "error": "unverified_input",
                "message": "Cannot confirm the input is empty",
            }
    else:
        previous_path = existing_input.path()
        try:
            node.setInput(input_index, None)
            remaining = any(w.inputIndex() == input_index for w in node.inputConnections())
        except Exception as exc:
            if is_connection_error(exc):
                failure = _handle_connection_error(exc, "disconnect_node_input")
            else:
                failure = {"status": "error", "message": "Could not confirm disconnection"}
            failure.update(
                outcome="unknown", retry_safe=False, node_path=node_path, input_index=input_index
            )
            return failure
        if remaining:
            return {
                "status": "partial",
                "error": "wire_mismatch",
                "node_path": node_path,
                "input_index": input_index,
                "retry_safe": False,
                "message": "Input remains occupied. Inspect the wiring before retrying.",
            }

    result: dict[str, Any] = {
        "status": "success",
        "node_path": node_path,
        "input_index": input_index,
        "was_connected": was_connected,
    }

    if was_connected:
        result["message"] = (
            f"Disconnected input {input_index} on {node_path} (was connected to {previous_path})"
        )
        result["previous_source"] = previous_path
    else:
        result["message"] = f"Input {input_index} on {node_path} was already disconnected"

    return result


@handle_connection_errors("set_node_flags")
def set_node_flags(
    node_path: str,
    display: bool | None = None,
    render: bool | None = None,
    bypass: bool | None = None,
    host: str = "localhost",
    port: int = 18811,
) -> dict[str, Any]:
    """
    Set display, render, and bypass flags on a node.

    Only non-None values are set, allowing partial flag updates.
    Checks for flag availability using hasattr() before setting.

    Args:
        node_path: Path to the node
        display: Display flag value (True/False) or None to skip
        render: Render flag value (True/False) or None to skip
        bypass: Bypass flag value (True/False) or None to skip

    Returns:
        Dict with result and flags that were set.

    Example:
        set_node_flags("/obj/geo1/sphere1", display=True, render=True)
        set_node_flags("/obj/geo1/noise1", bypass=True)
    """
    hou = ensure_connected(host, port)

    node = hou.node(node_path)
    if node is None:
        return {
            "status": "error",
            "outcome": "not_applied",
            "message": f"Node not found: {node_path}",
        }

    flags_set: dict[str, bool] = {}
    flags_unavailable: list[str] = []

    # Resolve every requested setter before changing any linked flags.
    writes = []
    for flag, value, method in (
        ("display", display, "setDisplayFlag"),
        ("render", render, "setRenderFlag"),
        ("bypass", bypass, "bypass"),
    ):
        if value is None:
            continue
        setter = getattr(node, method, None)
        if flag == "bypass" and not callable(setter):
            setter = getattr(node, "setBypass", None)
        if callable(setter):
            writes.append((flag, value, setter))
        else:
            flags_unavailable.append(flag)
    if flags_unavailable:
        return {
            "status": "error",
            "error": "flag_unavailable",
            "outcome": "not_applied",
            "node_path": node_path,
            "flags_set": {},
            "flags_unavailable": flags_unavailable,
            "message": f"No flags changed; unsupported: {', '.join(flags_unavailable)}",
        }
    for flag, value, setter in writes:
        try:
            setter(value)
        except Exception as exc:
            if not is_connection_error(exc):
                raise
            failure = _handle_connection_error(exc, "set_node_flags")
            failure.update(
                phase="flag_write",
                flag=flag,
                node_path=node_path,
                outcome="unknown",
                retry_safe=False,
            )
            return failure
        flags_set[flag] = value

    result: dict[str, Any] = {
        "status": "success",
        "node_path": node_path,
        "flags_set": flags_set,
    }

    # Read after all writes: linked display/render flags can change each other.
    readers = {"display": "isDisplayFlagSet", "render": "isRenderFlagSet", "bypass": "isBypassed"}
    for flag, expected in flags_set.items():
        try:
            actual = getattr(node, readers[flag])()
        except Exception as exc:
            if is_connection_error(exc):
                failure = _handle_connection_error(exc, "set_node_flags")
                failure.update(
                    phase="flag_verification", outcome="unknown", retry_safe=False, flag=flag
                )
                return failure
            actual = None
        if actual != expected:
            return {
                "status": "partial",
                "error": "flag_unverified" if actual is None else "flag_mismatch",
                "node_path": node_path,
                "flag": flag,
                "expected": expected,
                "actual": actual,
                "retry_safe": False,
                "message": f"Cannot confirm {flag}={expected} on {node_path}",
            }

    if not flags_set:
        result["message"] = "No flags were set (all values were None or unavailable)"
    else:
        result["message"] = (
            f"Set flags on {node_path}: {', '.join(f'{k}={v}' for k, v in flags_set.items())}"
        )

    return result


@handle_connection_errors("reorder_inputs")
def reorder_inputs(
    node_path: str, new_order: list[int], host: str = "localhost", port: int = 18811
) -> dict[str, Any]:
    """
    Reorder inputs on a node (useful for merge nodes).

    Each entry selects the old slot for that destination. Later slots are preserved.

    Args:
        node_path: Path to the node
        new_order: List specifying new input order (e.g., [1, 0, 2] to swap first two)

    Returns:
        Dict with reordering result.

    Example:
        # Swap first two inputs on a merge node
        reorder_inputs("/obj/geo1/merge1", [1, 0, 2, 3])

        # Reverse three inputs
        reorder_inputs("/obj/geo1/merge1", [2, 1, 0])
    """
    hou = ensure_connected(host, port)

    node = hou.node(node_path)
    if node is None:
        return {
            "status": "error",
            "outcome": "not_applied",
            "message": f"Node not found: {node_path}",
        }

    # Get current inputs
    current_inputs = node.inputs()
    if current_inputs is None:
        current_inputs = []

    # Validate new_order
    if len(new_order) > len(current_inputs):
        return {
            "status": "error",
            "message": f"new_order length ({len(new_order)}) exceeds number of inputs ({len(current_inputs)})",
        }

    # Validate indices
    if not all(0 <= idx < len(current_inputs) for idx in new_order):
        return {
            "status": "error",
            "message": f"Invalid indices in new_order. Must be in range [0, {len(current_inputs) - 1}]",
        }

    if any(type(i) is not int for i in new_order) or sorted(new_order) != list(
        range(len(new_order))
    ):
        return {
            "status": "error",
            "message": "new_order must permute the first N slots without duplicates",
        }

    # inputConnectors describes ports, not the source output of each wire.
    # Read each remote wire once. Connection proxies may go stale after a write.
    wires = {w.inputIndex(): (w.inputNode(), w.outputIndex()) for w in node.inputConnections()}
    stored_connections: list[tuple[Any, int] | None] = []
    for idx, source in enumerate(current_inputs[: len(new_order)]):
        wire = wires.get(idx)
        if source is None and wire is None:
            stored_connections.append(None)
        elif source is None or wire is None or wire[0] != source:
            return {"status": "error", "message": f"Cannot safely resolve input {idx}"}
        else:
            stored_connections.append(wire)

    expected = wires.copy()
    for idx, old_idx in enumerate(new_order):
        if stored_connections[old_idx] is None:
            expected.pop(idx, None)
        else:
            expected[idx] = stored_connections[old_idx]

    # Resolve paths before the first write, so a failed lookup cannot split an edit.
    paths = [entry[0].path() if entry else None for entry in stored_connections]
    reconnection_info: list[dict[str, Any]] = []
    for new_idx, old_idx in enumerate(new_order):
        stored_connection = stored_connections[old_idx]
        if stored_connection != stored_connections[new_idx]:
            try:
                if stored_connection is None:
                    node.setInput(new_idx, None)
                else:
                    node.setInput(new_idx, *stored_connection)
            except Exception as exc:
                if is_connection_error(exc):
                    failure = _handle_connection_error(exc, "reorder_inputs")
                else:
                    failure = {"status": "error", "message": "Input reorder interrupted"}
                failure.update(
                    phase="reorder_write",
                    node_path=node_path,
                    input_index=new_idx,
                    outcome="unknown",
                    retry_safe=False,
                )
                return failure
        if stored_connection is None:
            continue

        reconnection_info.append(
            {
                "new_input_index": new_idx,
                "old_input_index": old_idx,
                "source_node": paths[old_idx],
                "source_output_index": stored_connection[1],
            }
        )

    try:
        actual = {w.inputIndex(): (w.inputNode(), w.outputIndex()) for w in node.inputConnections()}
        # RPyC equality can itself lose the transport after a successful write.
        mismatch = next(
            (
                i
                for i in sorted(actual.keys() | expected.keys())
                if actual.get(i) != expected.get(i)
            ),
            None,
        )
    except Exception as exc:
        if is_connection_error(exc):
            failure = _handle_connection_error(exc, "reorder_inputs")
        else:
            failure = {"status": "error", "message": "Cannot verify reordered inputs"}
        failure.update(
            outcome="unknown", retry_safe=False, phase="reorder_verification", node_path=node_path
        )
        return failure
    if mismatch is not None:
        return {
            "status": "partial",
            "error": "wire_mismatch",
            "node_path": node_path,
            "input_index": mismatch,
            "retry_safe": False,
            "message": "Reordered wiring differs from request. Inspect before retrying.",
        }
    return {
        "status": "success",
        "message": f"Reordered inputs on {node_path}",
        "node_path": node_path,
        "new_order": new_order,
        "reconnections": reconnection_info,
        "reconnection_count": len(reconnection_info),
    }
