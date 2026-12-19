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
            # Blank lines are allowed inside a run, not at either end.
            or not targets[0]
            or not targets[-1]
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
    # Number each distinct line once, then find runs with a linear-time
    # substring search on those numbers, so repeated lines cannot make
    # matching quadratic.
    ids = {}
    codes = [ids.setdefault(body, len(ids)) for body in bodies]
    claimed = {}
    starts = []
    for targets, new in rules:
        width = len(targets)
        if any(target not in ids for target in targets):
            raise ValueError("Missing line match")
        hits = _find_runs(codes, [ids[target] for target in targets])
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


def _find_runs(seq: list[int], pattern: list[int]) -> list[int]:
    """Knuth-Morris-Pratt search; stops after two hits, enough to prove ambiguity."""
    fail = [0] * len(pattern)
    k = 0
    for i in range(1, len(pattern)):
        while k and pattern[i] != pattern[k]:
            k = fail[k - 1]
        if pattern[i] == pattern[k]:
            k += 1
        fail[i] = k
    hits = []
    k = 0
    for i, value in enumerate(seq):
        while k and value != pattern[k]:
            k = fail[k - 1]
        if value == pattern[k]:
            k += 1
        if k == len(pattern):
            hits.append(i - k + 1)
            if len(hits) == 2:
                break
            k = fail[k - 1]
    return hits
