import json
import os

import pytest

from houdini_mcp import doctor, geometry_health


@pytest.mark.asyncio
async def test_summary_keeps_reverse_warning(monkeypatch):
    from houdini_mcp import application

    path = "/obj/test/out"
    warning = {"whole_node_reverse": "do_not_reverse", "action": "mixed_winding_isolate_shells"}
    monkeypatch.setattr(
        application.tools,
        "get_geo_summary",
        lambda *_a, **_kw: {"status": "success", "node_path": path},
    )
    monkeypatch.setattr(geometry_health, "validate", lambda *_a, **_kw: {"parts": {path: warning}})

    async def summarize(_raw):
        return {"status": "success", "message": "x" * 50000}

    monkeypatch.setattr(application.tools, "summarize_geometry", summarize)
    result = await application.get_geo_summary(path, 0, False, False, True, "localhost", 18811)
    assert result["geometry_health"] == warning


@pytest.mark.parametrize("paths", [["relative"], ["/obj/x"] * 65])
def test_scope_before_rpc(paths, monkeypatch):
    monkeypatch.setattr("houdini_mcp.connection.ensure_connected", lambda *_: pytest.fail("RPC"))
    with pytest.raises(ValueError):
        geometry_health.validate(paths, "localhost", 18811)


@pytest.mark.parametrize("up,verified,exit_code", [("Y", True, 0), ("Z", True, 1), ("Y", False, 1)])
def test_doctor_geometry_gate(up, verified, exit_code, monkeypatch, capsys):
    monkeypatch.setattr(
        doctor,
        "diagnose",
        lambda **_kw: {
            "missing_dependencies": [],
            "config": {"port_valid": True, "host_nonempty": True},
            "index": {"status": "ok"},
        },
    )
    monkeypatch.setattr(
        geometry_health, "validate", lambda *_: {"calibration": {"up": up, "verified": verified}}
    )
    assert doctor.main(["--geometry"]) == exit_code
    assert json.loads(capsys.readouterr().out)["geometry"]["up"] == up


@pytest.mark.skipif(
    os.getenv("TEST_HOUDINI_CALIBRATION") != "1", reason="Requires explicit live fixture opt-in"
)
def test_detached_native_controls():
    result = geometry_health.validate(
        [], os.environ["HOUDINI_HOST"], int(os.getenv("HOUDINI_PORT", "18811"))
    )
    assert result["calibration"]["verified"]
    assert result["calibration"]["box"] == pytest.approx(-8)
    assert result["calibration"]["reverse"] == pytest.approx(8)
