import json
import socket
import sqlite3

from houdini_mcp import doctor


def test_offline_missing_and_secret_safe(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Network access")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(doctor.metadata, "version", lambda _name: "5.3.1")
    monkeypatch.setenv("HOUDINI_HOST", "secret-host")
    monkeypatch.setenv("HOUDINI_PORT", "secret-port")
    monkeypatch.setenv("API_KEY", "secret-token")
    report = doctor.diagnose(index=tmp_path / "absent")
    assert report["index"]["status"] == "missing"
    assert not report["config"]["port_valid"]
    assert "secret" not in json.dumps(report)
    assert not (tmp_path / "absent").exists()


def test_index_provenance_and_staleness(tmp_path):
    index = tmp_path / "index.sqlite"
    with sqlite3.connect(index) as db:
        db.execute("CREATE TABLE installation(version TEXT)")
        db.execute("INSERT INTO installation VALUES ('20.5.1')")
        db.execute("CREATE TABLE docs(path TEXT)")
        db.execute("INSERT INTO docs VALUES ('nodes/sop/box')")
    before = index.read_bytes()
    report = doctor.diagnose(index=index, expected_version="21.0.1")
    assert report["index"]["status"] == "stale"
    assert report["index"]["version"] == "20.5.1"
    assert doctor.diagnose(index=index)["index"]["version_match"] is None
    assert index.read_bytes() == before


def test_missing_dependency_and_invalid_index(tmp_path, monkeypatch, capsys):
    def missing(name):
        raise doctor.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(doctor.metadata, "version", missing)
    index = tmp_path / "bad"
    index.write_text("not sqlite")
    assert doctor.main(["--index", str(index)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["index"]["status"] == "invalid"
    assert "rpyc" in report["missing_dependencies"]
