"""Exact, simultaneous whole-line edits for unexpanded parameter text."""

LINE_ENDINGS = "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"


MAX_LINES = 100_000


def patch_lines(text: str, edits: list[dict[str, str]]) -> str:
    return patch_lines_counted(text, edits)[0]


def patch_lines_counted(text: str, edits: list[dict[str, str]]) -> tuple[str, int]:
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
    if len(lines) > MAX_LINES:
        raise ValueError(f"Expected at most {MAX_LINES} lines")
    bodies = [line.rstrip(LINE_ENDINGS) for line in lines]
    # Index first lines once, so each rule only compares its own candidates.
    positions = {}
    for i, body in enumerate(bodies):
        positions.setdefault(body, []).append(i)
    claimed = {}
    starts = []
    for targets, new in rules:
        width = len(targets)
        start = None
        for i in positions.get(targets[0], ()):
            if bodies[i : i + width] == targets:
                if start is not None:
                    raise ValueError("Ambiguous line match")
                start = i
        if start is None:
            raise ValueError("Missing line match")
        span = range(start, start + width)
        if any(i in claimed for i in span):
            raise ValueError("Overlapping line matches")
        claimed.update(dict.fromkeys(span, start))
        starts.append((start, width, new))

    # Fall back to the text's own ending style for an unterminated last line.
    style = next(
        (line[len(body) :] for line, body in zip(lines, bodies, strict=True) if line != body),
        "\n",
    )
    result = list(lines)
    for start, width, new in sorted(starts, reverse=True):
        first, last = lines[start], lines[start + width - 1]
        joiner = first[len(bodies[start]) :] or style
        ending = last[len(bodies[start + width - 1]) :]
        result[start : start + width] = [joiner.join(new.split("\n")) + ending]
    patched = "".join(result)
    if patched == text:
        raise ValueError("No change requested")
    return patched, len(claimed)
