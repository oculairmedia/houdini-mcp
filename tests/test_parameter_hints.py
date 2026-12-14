from unittest.mock import Mock

import pytest

from houdini_mcp.tools import get_parameter_schema, set_parameter
from tests.conftest import MockHouNode


def test_tuple_hint_and_unrelated_name(mock_connection, monkeypatch):
    node = MockHouNode(params={"tx": 1})
    mock_connection.add_node(node)
    vector = Mock()
    vector.name.return_value = "translate"
    monkeypatch.setattr(node, "parmTuples", lambda: [vector], raising=False)
    result = set_parameter(node.path(), "translte", [1, 2, 3])
    assert result["suggestions"] == ["translate"]
    vector.set.assert_not_called()
    assert "suggestions" not in set_parameter(node.path(), "zzzzz", 5)


def test_hint_timeout_still_resets_connection(mock_connection, monkeypatch):
    node = MockHouNode(params={"tx": 1})
    mock_connection.add_node(node)
    node.parms = Mock(side_effect=TimeoutError("lost"))
    disconnect = Mock()
    monkeypatch.setattr("houdini_mcp.tools._common.disconnect", disconnect)
    result = set_parameter(node.path(), "txx", 5)
    assert result["error_type"] == "connection_error"
    disconnect.assert_called_once()


@pytest.mark.parametrize("write", [True, False])
def test_typo_returns_only_real_names_without_writing(mock_connection, write):
    params = dict.fromkeys(["scale", "scale1", "scale2", "scale3"], 1)
    node = MockHouNode(params=params.copy())
    mock_connection.add_node(node)
    result = (
        set_parameter(node.path(), "scle", 5)
        if write
        else get_parameter_schema(node.path(), "scle")
    )
    assert result["status"] == "error"
    assert result["suggestions"][0] == "scale"
    assert len(result["suggestions"]) == 3
    assert set(result["suggestions"]) <= params.keys()
    assert node._params == params
    for p in node.parms():
        p.eval.assert_not_called()


def test_no_hint_scan_on_success_and_no_guess_on_failure(mock_connection):
    node = MockHouNode(params={"tx": 1})
    mock_connection.add_node(node)
    node.parms = Mock(side_effect=RuntimeError("unavailable"))
    assert set_parameter(node.path(), "tx", 2)["status"] == "success"
    node.parms.assert_not_called()
    result = set_parameter(node.path(), "txx", 5)
    assert result["status"] == "error" and "suggestions" not in result
    assert node._params["tx"] == 2
