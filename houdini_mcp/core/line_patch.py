"""Exact, simultaneous whole-line edits for unexpanded parameter text."""

LINE_ENDINGS = "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"


def patch_lines(text: str, edits: list[dict[str, str]]) -> str:
    """Replace whole-line runs matched against the original text.

    A find may span several lines joined with "\\n". It must match one run of
    consecutive original lines exactly, excluding line endings. Runs may not
    overlap, so edits never cascade. A multi-line replace is written with the
    first matched line's ending between its lines.
    """
    if not 1 <= len(edits) <= 64:
        raise ValueError("Expected 1-64 edits")
    seen = set()
    rules = []
    for edit in edits:
        if set(edit) != {"find", "replace"}:
            raise ValueError("Each edit requires only find and replace")
        old, new = edit["find"], edit["replace"]
        if not isinstance(old, str) or not isinstance(new, str):
            raise ValueError("Expected string find and replace")
        targets = old.split("\n")
        if (
            not old
            or old in seen
            or not all(targets)
            or "\0" in old + new
            or any(c in part for part in targets for c in LINE_ENDINGS)
            or any(c in new for c in LINE_ENDINGS if c != "\n")
        ):
            raise ValueError(
                "Expected distinct nonempty finds of whole lines joined by \\n, "
                "without other line breaks"
            )
        seen.add(old)
        rules.append((targets, new))

    lines = text.splitlines(keepends=True)
    bodies = [line.rstrip(LINE_ENDINGS) for line in lines]
    claimed = {}
    starts = []
    for targets, new in rules:
        width = len(targets)
        hits = [i for i in range(len(bodies) - width + 1) if bodies[i : i + width] == targets]
        if not hits:
            raise ValueError("Missing line match")
        if len(hits) > 1:
            raise ValueError("Ambiguous line match")
        start = hits[0]
        span = range(start, start + width)
        if any(i in claimed for i in span):
            raise ValueError("Overlapping line matches")
        claimed.update(dict.fromkeys(span, start))
        starts.append((start, width, new))

    result = list(lines)
    for start, width, new in sorted(starts, reverse=True):
        first, last = lines[start], lines[start + width - 1]
        joiner = first[len(bodies[start]) :] or "\n"
        ending = last[len(bodies[start + width - 1]) :]
        result[start : start + width] = [joiner.join(new.split("\n")) + ending]
    patched = "".join(result)
    if patched == text:
        raise ValueError("No change requested")
    return patched
