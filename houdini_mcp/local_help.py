"""Offline search of the installed Houdini help archives."""

import argparse
import hashlib
import json
import re
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

INDEX = Path.home() / ".cache" / "houdini-mcp" / "help.sqlite"
ARCHIVES = ("nodes", "hom", "vex")


def _fingerprint(version: str, path: str, body: str) -> str:
    return hashlib.sha256(
        json.dumps([version, path, body], ensure_ascii=False).encode()
    ).hexdigest()[:32]


def read_handle(handle: str, offset: int, *, index: Path | None = None) -> dict:
    """Resolve a content-bound page without interpreting caller paths as filenames."""
    match = re.fullmatch(r"([1-9][0-9]{0,17})-([0-9a-f]{32})", handle)
    if not match or offset < 0:
        raise ValueError("Invalid documentation reference")
    with closing(sqlite3.connect((index or INDEX).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute(
            "SELECT version,path,body FROM installation, docs WHERE docs.rowid=?", (int(match[1]),)
        ).fetchone()
    if not row or _fingerprint(*row) != match[2]:
        raise ValueError("Stale documentation reference; repeat the lookup")
    version, path, text = row
    if offset > len(text):
        raise ValueError("Offset beyond document")
    end = offset + 1500
    return {
        "version": version,
        "path": path,
        "text": text[offset:end],
        "next_uri": f"houdini://docs/page/{handle}/{end}" if end < len(text) else None,
    }


def build(folder: Path, version: str, index: Path = INDEX) -> int:
    """Publish only complete indexes. Never extract archive paths to disk."""
    index.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=index.parent) as tmp:
        target = Path(tmp) / "index"
        with closing(sqlite3.connect(target)) as db, db:
            db.execute("CREATE TABLE installation(version TEXT)")
            db.execute("INSERT INTO installation VALUES (?)", (version,))
            db.execute("CREATE VIRTUAL TABLE docs USING fts5(path, name, body)")
            for group in ARCHIVES:
                before = db.total_changes
                with zipfile.ZipFile(folder / (group + ".zip")) as archive:
                    for item in archive.infolist():
                        if item.filename.endswith(".txt"):
                            path = group + "/" + item.filename[:-4]
                            text = archive.read(item).decode("utf-8-sig", errors="replace")
                            db.execute(
                                "INSERT INTO docs VALUES (?,?,?)", (path, path.split("/")[-1], text)
                            )
                if db.total_changes == before:
                    raise ValueError(f"No text documents in {group}.zip")
            count = db.execute("SELECT count(*) FROM docs").fetchone()[0]
        target.chmod(0o600)
        target.replace(index)
    return count


def search(query: str, offset: int = 0, *, index: Path = INDEX) -> dict:
    """Search by keywords or read a result by exact path."""
    if not index.is_file():
        return {
            "error": "No local index. Run python -m houdini_mcp.local_help --build HELP_DIR --version VERSION on the server."
        }
    query = query.strip()
    tokens = re.findall(r"\w+", query)
    if not tokens or len(query) > 256 or offset < 0:
        return {"error": "Use 1-256 characters including a word and a nonnegative offset."}
    with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        version = db.execute("SELECT version FROM installation").fetchone()[0]
        page = db.execute(
            "SELECT path,body,rowid FROM docs WHERE path=? COLLATE NOCASE", (query,)
        ).fetchone()
        if page:
            path, text, rowid = page
            end = offset + 3000
            return {
                "version": version,
                "path": path,
                "uri": f"houdini://docs/page/{rowid}-{_fingerprint(version, path, text)}/0",
                "text": text[offset:end],
                "next_offset": end if end < len(text) else None,
            }
        expression = " AND ".join(f'"{word}"' for word in tokens)
        title = re.sub(r"^(sop|lop|vop|dop|obj|top|cop|chop|vex|hou)\s+", "", query, flags=re.I)
        rows = db.execute(
            """SELECT path, snippet(docs,2,'','','...',32) FROM docs
            WHERE docs MATCH ? ORDER BY name=? COLLATE NOCASE DESC,
            instr(lower(substr(body,1,150)),lower(?))>0 DESC, bm25(docs,8,20,1) LIMIT 5""",
            (expression, tokens[-1], "= " + title + " ="),
        )
        return {"version": version, "results": [{"path": p, "excerpt": s[:350]} for p, s in rows]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path)
    parser.add_argument("--version")
    parser.add_argument("query", nargs="?")
    parser.add_argument("--offset", type=int, default=0)
    args = parser.parse_args()
    if args.build and args.version:
        print(build(args.build, args.version), "documents indexed")
    elif args.query:
        print(json.dumps(search(args.query, args.offset), ensure_ascii=False))
    else:
        parser.error("Provide a query or --build HELP_DIR --version VERSION")
