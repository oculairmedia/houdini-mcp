"""Exact, simultaneous line edits for unexpanded parameter text."""


def patch_lines(text: str, edits: list[dict[str, str]]) -> str:
    if not 1 <= len(edits) <= 64:
        raise ValueError("Expected 1-64 edits")
    replacements = {}
    for edit in edits:
        if set(edit) != {"find", "replace"}:
            raise ValueError("Each edit requires only find and replace")
        old, new = edit["find"], edit["replace"]
        if not old or old in replacements or any(c in old or c in new for c in "\r\n\0"):
            raise ValueError(
                "Expected distinct nonempty single-line targets and single-line replacements"
            )
        replacements[old] = new
    found = set()
    result = []
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        if body in replacements:
            if body in found:
                raise ValueError("Ambiguous line match")
            found.add(body)
            line = replacements[body] + line[len(body) :]
        result.append(line)
    if found != replacements.keys():
        raise ValueError("Missing line match")
    patched = "".join(result)
    if patched == text:
        raise ValueError("No change requested")
    return patched
