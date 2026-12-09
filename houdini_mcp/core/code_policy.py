"""Static safety policy for Python sent to Houdini.

This module has no MCP, RPyC, or ``hou`` dependency. It classifies source code
before a tool decides whether a program may run.
"""

from __future__ import annotations

import ast
import re

# Dangerous code patterns for safety scanning
# Note: patterns tolerate arbitrary whitespace around ``.`` and ``(`` so that
# trivial obfuscation (``hou . exit ( )``) cannot slip past the scanner.
DANGEROUS_PATTERNS: list[tuple[str, str]] = [
    (r"\bhou\s*\.\s*exit\s*\(", "hou.exit() - will close Houdini"),
    (r"\bos\s*\.\s*remove\s*\(", "os.remove() - file deletion"),
    (r"\bos\s*\.\s*unlink\s*\(", "os.unlink() - file deletion"),
    (r"\bos\s*\.\s*rmdir\s*\(", "os.rmdir() - directory deletion"),
    (r"\bshutil\s*\.\s*rmtree\s*\(", "shutil.rmtree() - directory deletion"),
    (r"\bshutil\s*\.\s*move\s*\(", "shutil.move() - file move/overwrite"),
    (r"\bsubprocess\b", "subprocess - shell execution"),
    (r"\bos\s*\.\s*system\s*\(", "os.system() - shell execution"),
    (r"\bos\s*\.\s*popen\s*\(", "os.popen() - shell execution"),
    (r"\bos\s*\.\s*exec[lv]", "os.exec*() - process replacement"),
    (r"\bos\s*\.\s*kill\s*\(", "os.kill() - signal a process"),
    (r"\bpty\s*\.\s*spawn\s*\(", "pty.spawn() - shell execution"),
    (r'\bopen\s*\([^)]*["\'][wax]', "open() with write mode - file writing"),
    (r"\bhou\s*\.\s*hipFile\s*\.\s*clear\s*\(", "hou.hipFile.clear() - scene wipe"),
    # Replacing or renaming the open scene discards the artist's current
    # session. Saving to a *new* file (hipFile.save) is not listed: it does not
    # discard the open scene.
    (
        r"\bhou\s*\.\s*hipFile\s*\.\s*load\s*\(",
        "hou.hipFile.load() - replaces the open scene",
    ),
    (
        r"\bhou\s*\.\s*hipFile\s*\.\s*setName\s*\(",
        "hou.hipFile.setName() - renames the open scene file",
    ),
    (
        r"\bhou\s*\.\s*hscript\s*\(",
        "hou.hscript() - HScript command execution (bypasses Python policy)",
    ),
    # Dynamic execution primitives (common evasion vectors).
    # Standalone builtin eval only; Houdini's safe parameter read `.eval()` is
    # an ordinary method call and must remain usable under normal policy.
    (r"(?<![.\w])eval\s*\(", "eval() - dynamic code execution"),
    (r"\bexec\s*\(", "exec() - dynamic code execution"),
    (r"\bcompile\s*\(", "compile() - dynamic code compilation"),
    (r"\b__import__\s*\(", "__import__() - dynamic import (evasion vector)"),
    (r"\bgetattr\s*\(\s*__builtins__", "getattr(__builtins__ ...) - builtins evasion"),
    # Network egress: exfiltration / remote control risk.
    (r"\b(?:import\s+socket\b|from\s+socket\s+import\b)", "socket - raw network access"),
    (r"\bsocket\s*\.\s*socket\s*\(", "socket.socket() - raw network access"),
    (
        r"\b(?:import\s+requests\b|from\s+requests\s+import\b)",
        "requests - HTTP network access",
    ),
    (r"\brequests\s*\.\s*(get|post|put|delete|request)\s*\(", "requests.* - HTTP network access"),
    (r"\b(?:import\s+urllib\b|from\s+urllib(?:\.\w+)?\s+import\b)", "urllib - HTTP network access"),
    (r"\burllib\b", "urllib - HTTP network access"),
    (r"\bimport\s+http\b", "http - HTTP network access"),
    (r"\bfrom\s+http\b", "http - HTTP network access"),
    (r"\bhttp\s*\.\s*client\b", "http.client - HTTP network access"),
    (r"\b(?:import\s+ftplib\b|from\s+ftplib\s+import\b)", "ftplib - FTP network access"),
]


HEAVY_GEOMETRY_PATTERNS: list[tuple[str, str]] = [
    (
        r"\.geometry\s*\(",
        "node.geometry() - can force a heavy SOP cook and destabilize Houdini",
    ),
    (
        r"\.points\s*\(",
        "geo.points() - can materialize/iterate large point arrays",
    ),
    (
        r"\.prims\s*\(",
        "geo.prims() - can materialize/iterate large primitive arrays",
    ),
    (
        r"\.vertices\s*\(",
        "geo.vertices() - can materialize/iterate large vertex arrays",
    ),
    (
        r"\.iterPoints\s*\(",
        "geo.iterPoints() - can iterate large point arrays",
    ),
    (
        r"\.iterPrims\s*\(",
        "geo.iterPrims() - can iterate large primitive arrays",
    ),
]


def _detect_dangerous_code(code: str) -> list[str]:
    """Scan code for dangerous operations, including imported aliases."""
    detected: list[str] = []
    for pattern, description in DANGEROUS_PATTERNS:
        if re.search(pattern, code):
            detected.append(description)

    # Regexes are useful for malformed/dynamic source, while AST inspection
    # closes ordinary alias forms such as `from os import remove; remove(...)`.
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return list(dict.fromkeys(detected))

    dangerous_from_imports = {
        "os": {"remove", "unlink", "rmdir", "system", "popen", "kill"},
        "shutil": {"rmtree", "move"},
        "subprocess": {"run", "call", "Popen", "check_call", "check_output"},
        "requests": {"get", "post", "put", "delete", "request"},
        "urllib.request": {"urlopen", "Request"},
        "socket": {"socket", "create_connection"},
        "ftplib": {"FTP", "FTP_TLS"},
    }
    imported_aliases: dict[str, set[str]] = {}
    # `from hou import hipFile` / `from hou import hscript` rebind the dangerous
    # attribute under a bare name, which the regex layer never sees.
    hou_submodules = {"hipFile": "hou.hipFile", "hscript": "hou.hscript"}
    # Phase 1: build the alias map completely before checking any call, because
    # ast.walk is breadth-first and a call nested in a function/if can be
    # visited before the top-level assignment that creates its alias.
    # Deliberate over-approximation (fail closed): an alias is treated as
    # dangerous for the whole module, regardless of later reassignment. A name
    # carries every classification it ever receives (fail closed): the map is
    # set-valued and only ever grows, so rebinding can never hide an earlier
    # classification and propagation cannot oscillate.
    assignments: list[tuple[list[ast.expr], ast.expr]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in dangerous_from_imports:
            for alias in node.names:
                if alias.name in dangerous_from_imports[node.module]:
                    imported_aliases.setdefault(alias.asname or alias.name, set()).add(
                        f"{node.module}.{alias.name}"
                    )
        elif isinstance(node, ast.ImportFrom) and node.module == "hou":
            for alias in node.names:
                if alias.name in hou_submodules:
                    imported_aliases.setdefault(alias.asname or alias.name, set()).add(
                        hou_submodules[alias.name]
                    )
        elif isinstance(node, ast.Assign):
            assignments.append((node.targets, node.value))
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            assignments.append(([node.target], node.value))

    # `hip = hou.hipFile` / `hs = hou.hscript`: a plain attribute rebinding,
    # which the import scan above never sees.
    for targets, value in assignments:
        if (
            isinstance(value, ast.Attribute)
            and isinstance(value.value, ast.Name)
            and value.value.id == "hou"
            and value.attr in hou_submodules
        ):
            for target in targets:
                if isinstance(target, ast.Name):
                    imported_aliases.setdefault(target.id, set()).add(hou_submodules[value.attr])

    # Propagate name-to-name assignments (`other = hip`) to a fixed point.
    # Union-only over a finite set of classifications, so it is monotone and
    # terminates. The pass cap is belt and braces: it can never be reached with
    # union semantics, but a scanner must never be able to hang a request.
    max_passes = len(assignments) + 1
    changed = True
    passes = 0
    while changed and passes < max_passes:
        changed = False
        passes += 1
        for targets, value in assignments:
            if isinstance(value, ast.Name) and value.id in imported_aliases:
                for target in targets:
                    if isinstance(target, ast.Name):
                        target_set = imported_aliases.setdefault(target.id, set())
                        before = len(target_set)
                        target_set |= imported_aliases[value.id]
                        changed |= len(target_set) != before

    # Phase 2: check calls against the completed alias map.
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in imported_aliases:
                for classification in sorted(imported_aliases[node.func.id]):
                    detected.append(f"{classification}() - imported dangerous operation")
            # `hip = hou.hipFile` then `hip.load(...)`: attribute rebinding.
            elif (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in {"load", "setName", "clear"}
                and isinstance(node.func.value, ast.Name)
                and "hou.hipFile" in imported_aliases.get(node.func.value.id, ())
            ):
                detected.append(f"hou.hipFile.{node.func.attr}() - imported scene replacement")
            elif (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "builtins"
                and node.func.attr in {"eval", "exec", "compile", "__import__"}
            ):
                detected.append(f"builtins.{node.func.attr}() - dynamic code execution")
    return list(dict.fromkeys(detected))


def _detect_heavy_geometry_code(code: str) -> list[str]:
    """
    Scan code for geometry access patterns that can cook or iterate very large SOP data.

    These are not inherently destructive, but in production Houdini scenes they can
    block the UI, drop the RPC connection, or crash Houdini. Prefer dedicated
    summary tools that run bounded analysis on the Houdini side.
    """
    detected: list[str] = []
    for pattern, description in HEAVY_GEOMETRY_PATTERNS:
        if re.search(pattern, code):
            detected.append(description)
    return detected


def _detect_import_hou(code: str) -> bool:
    """
    Detect if code tries to import hou module.

    The execute_code tool pre-injects hou as a global via RPyC, so importing
    it as a module will fail with ModuleNotFoundError. This is a common mistake
    for users familiar with running Python inside Houdini.

    Args:
        code: Python code to scan

    Returns:
        True if code contains import hou or from hou import patterns
    """
    # Match "import hou" or "from hou import ..."
    import_patterns = [
        r"^\s*import\s+hou\s*(?:$|#|;|,|\s)",
        r"^\s*from\s+hou\s+import\s+",
    ]
    return any(re.search(pattern, code, re.MULTILINE) for pattern in import_patterns)


# Scene-mutation patterns. These are perfectly legal under the ``normal`` and
# ``privileged`` policies, but forbidden under ``read-only`` where the caller has
# declared they only intend to inspect the scene.
MUTATION_PATTERNS: list[tuple[str, str]] = [
    (r"\.\s*createNode\s*\(", "createNode() - creates a node"),
    (r"\.\s*createOutputNode\s*\(", "createOutputNode() - creates a node"),
    (r"\.copyTo\s*\(", "copyTo() - copies nodes"),
    (r"\.destroy\s*\(", "destroy() - deletes a node"),
    (r"\.deleteItems\s*\(", "deleteItems() - deletes nodes"),
    (r"\.setInput\s*\(", "setInput() - rewires a node"),
    (r"\.setFirstInput\s*\(", "setFirstInput() - rewires a node"),
    (r"\.setNamedInput\s*\(", "setNamedInput() - rewires a node"),
    (r"\.\s*parm\s*\([^)]*\)\s*\.\s*set\s*\(", "parm().set() - mutates a parameter"),
    (
        r"\.\s*parmTuple\s*\([^)]*\)\s*\.\s*set\s*\(",
        "parmTuple().set() - mutates a parameter",
    ),
    (r"\.setParms\s*\(", "setParms() - mutates parameters"),
    (r"\.setName\s*\(", "setName() - renames a node"),
    (r"\.setColor\s*\(", "setColor() - mutates node appearance"),
    (r"\.setDisplayFlag\s*\(", "setDisplayFlag() - mutates node flags"),
    (r"\.setRenderFlag\s*\(", "setRenderFlag() - mutates node flags"),
    (r"\.setBypass\s*\(", "setBypass() - mutates node flags"),
    (r"\bhou\s*\.\s*hipFile\s*\.\s*(save|load|clear|merge|new)\s*\(", "hou.hipFile mutation"),
    (r"\.save\s*\(", "save() - writes to disk"),
]


def _detect_mutation_code(code: str) -> list[str]:
    """Scan scene mutations using regex fallback plus AST call semantics."""
    detected: list[str] = []
    for pattern, description in MUTATION_PATTERNS:
        if re.search(pattern, code):
            detected.append(description)
    detected.extend(_detect_dangerous_code(code))

    # Method names are semantic regardless of whitespace or aliases (`p.set`).
    mutation_methods = {
        "createNode",
        "createOutputNode",
        "copyTo",
        "destroy",
        "deleteItems",
        "setInput",
        "setFirstInput",
        "setNamedInput",
        "set",
        "setParms",
        "setName",
        "setColor",
        "setDisplayFlag",
        "setRenderFlag",
        "setBypass",
        "setPosition",
        "layoutChildren",
        "createNetworkBox",
        "addNode",
        "save",
    }
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return list(dict.fromkeys(detected))

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr in mutation_methods:
            detected.append(f"{node.func.attr}() - scene mutation")
        if (
            node.func.attr == "hscript"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "hou"
        ):
            # HScript is a command language; read-only fails closed instead of
            # attempting an incomplete allowlist of non-mutating commands.
            detected.append("hou.hscript() - command may mutate scene")
    return list(dict.fromkeys(detected))
