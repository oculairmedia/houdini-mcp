import builtins
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from houdini_mcp import connection, server


def test_sample(monkeypatch):
    geo = Mock()
    geo.intrinsicValue.return_value = 5
    data = np.arange(15, dtype=np.float32).reshape(5, 3)
    geo.pointFloatAttribValuesAsString.return_value = data.tobytes()
    attr = geo.findPointAttrib.return_value
    attr.name.return_value = "P"
    attr.isArrayType.return_value = False
    attr.size.return_value = 3
    attr.dataType.return_value = "Float"
    geo.point.side_effect = lambda i: SimpleNamespace(attribValue=lambda _: data[i].tolist())
    node = Mock()
    node.geometryAtFrame.return_value.freeze.return_value = geo
    node.errors.return_value = ()
    hou = SimpleNamespace(
        node=lambda _: node,
        frame=lambda: 1,
        SopNode=Mock,
        attribData=SimpleNamespace(Float="Float", Int="Int"),
    )
    monkeypatch.setattr(connection, "ensure_connected", lambda *_: hou)
    monkeypatch.setattr(connection, "get_connection", lambda: SimpleNamespace(builtin=builtins))
    result = server.sample_points("/a", [3, 4, 5, 9, 10, 11], 2)
    assert result["inside_count"] == 3 and result["sampled"]
    assert [r["point_number"] for r in result["items"]] == [1, 3]
    assert server.sample_points("/a", [-1] * 6)["items"] == []
    for bbox, limit in [([0], 1), ([0] * 6, 501)]:
        with pytest.raises(ValueError):
            server.sample_points("/a", bbox, limit)
