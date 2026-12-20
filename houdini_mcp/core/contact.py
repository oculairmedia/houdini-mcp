"""Triangle surface distance. Executed on the Houdini host without per-point RPC."""


def surface_gap(left, right, max_pairs=20_000_000, max_exact=1_000_000):
    import numpy as np

    def dot(a, b):
        return (a * b).sum(axis=-1)

    def mesh(data):
        m = np.asarray(data, dtype=float)
        if m.ndim != 3 or m.shape[1:] != (3, 3) or not len(m) or not np.isfinite(m).all():
            raise ValueError("Expected finite triangles")
        u, v = m[:, 1] - m[:, 0], m[:, 2] - m[:, 0]
        if (np.linalg.norm(np.cross(u, v), axis=-1) <= 1e-12).any():
            raise ValueError("Degenerate triangle")
        return m

    a, b = mesh(left), mesh(right)
    pairs = len(a) * len(b)
    if pairs > max_pairs:
        raise ValueError(
            f"Triangle pair budget exceeded: {pairs} pairs, budget {max_pairs}. "
            "Isolate the touching region into its own SOPs, then measure again"
        )
    # Box separation is a lower bound on surface distance; centroid separation
    # is an upper bound. Only pairs whose lower bound can beat the best upper
    # bound need the exact test, evaluated nearest first.
    lo_a, hi_a, lo_b, hi_b = a.min(1), a.max(1), b.min(1), b.max(1)
    cen_a, cen_b = a.mean(1), b.mean(1)
    # Rounding in these subtractions scales with coordinate magnitude; widen
    # both bounds by a generous margin so a valid pair is never pruned.
    scale = max(1.0, float(np.abs(a).max()), float(np.abs(b).max()))
    slack = 64 * np.finfo(float).eps * scale
    rows = max(1, 4_000_000 // len(b))
    upper = float("inf")
    for i in range(0, len(a), rows):
        d = cen_a[i : i + rows, None] - cen_b[None]
        upper = min(upper, float(np.sqrt((d * d).sum(-1)).min()))
    upper += slack
    # Keep only the max_exact nearest candidates; remember the smallest bound
    # among those dropped. Memory stays bounded, and an answer still counts as
    # exact when no dropped candidate could beat it.
    ia = np.empty(0, dtype=np.intp)
    jb = np.empty(0, dtype=np.intp)
    bound = np.empty(0)
    dropped = float("inf")
    for i in range(0, len(a), rows):
        gap = np.maximum(
            0,
            np.maximum(
                lo_a[i : i + rows, None] - hi_b[None], lo_b[None] - hi_a[i : i + rows, None]
            ),
        )
        lower = np.maximum(0, np.sqrt((gap * gap).sum(-1)) - slack)
        ii, jj = np.nonzero(lower <= upper)
        ia = np.concatenate([ia, ii + i])
        jb = np.concatenate([jb, jj])
        bound = np.concatenate([bound, lower[ii, jj]])
        if len(bound) > max_exact:
            nearest = np.argpartition(bound, max_exact - 1)[:max_exact] if max_exact else []
            rest = np.ones(len(bound), dtype=bool)
            rest[nearest] = False
            dropped = min(dropped, float(bound[rest].min()))
            ia, jb, bound = ia[nearest], jb[nearest], bound[nearest]
    order = np.argsort(bound, kind="stable")
    ia, jb, bound = ia[order], jb[order], bound[order]
    best = float("inf")
    witness = None
    evaluated = 0

    def consider(p, q, valid, indices):
        nonlocal best, witness
        d = np.where(valid, dot(p - q, p - q), np.inf)
        i = int(d.argmin())
        if d[i] < best:
            best = float(d[i])
            witness = [p[i].tolist(), q[i].tolist()]
            if indices:
                witness.reverse()

    # A closest pair is vertex-face or edge-edge, unless an edge pierces a face.
    start = 0
    while start < len(ia) and bound[start] ** 2 < best:
        stop = min(start + 8192, len(ia))
        x, y = a[ia[start:stop]], b[jb[start:stop]]
        evaluated += len(x)
        start = stop
        for swap, (s, t) in enumerate(((x, y), (y, x))):
            n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
            n /= np.linalg.norm(n, axis=1)[:, None]

            def inside(point, tri=t, normal=n):
                mask = np.ones(len(point), dtype=bool)
                for k in range(3):
                    edge = tri[:, k] - tri[:, k - 1]
                    mask &= dot(np.cross(edge, point - tri[:, k]), normal) >= 0
                return mask

            for i in range(3):
                p = s[:, i]
                u = s[:, i - 1] - p
                h = dot(t[:, 0] - p, n)
                q = p + h[:, None] * n
                consider(p, q, inside(q), swap)
                den = dot(u, n)
                f = np.divide(h, den, out=np.zeros_like(h), where=den != 0)
                hit = p + f[:, None] * u
                consider(hit, hit, (den != 0) & (f >= 0) & (f <= 1) & inside(hit), swap)
                for j in range(3):
                    r = t[:, j]
                    v = t[:, j - 1] - r
                    g = np.clip(dot(p - r, v) / dot(v, v), 0, 1)
                    consider(p, r + g[:, None] * v, True, swap)
                    if swap:
                        continue
                    cross = np.cross(u, v)
                    det = dot(cross, cross)
                    safe = np.where(det > 0, det, 1)
                    f = dot(np.cross(r - p, v), cross) / safe
                    g = dot(np.cross(r - p, u), cross) / safe
                    consider(
                        p + f[:, None] * u,
                        r + g[:, None] * v,
                        (det > 0) & (f >= 0) & (f <= 1) & (g >= 0) & (g <= 1),
                        swap,
                    )
        if best == 0:
            break
    if dropped**2 < best:
        raise ValueError(
            f"Exact pair budget exceeded: {max_exact} nearest candidates of {pairs} "
            "could not prove the minimum. Isolate the touching region, then measure again"
        )
    if witness is None:
        raise ValueError("No finite surface distance")
    return {
        "gap": best**0.5,
        "closest_points": witness,
        "pairs": pairs,
        "candidate_pairs": int(len(ia)),
        "evaluated_pairs": evaluated,
    }
