"""Triangle surface distance. Executed on the Houdini host without per-point RPC."""


def surface_gap(left, right):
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
    if len(a) * len(b) > 1000000:
        raise ValueError("Triangle pair budget exceeded")
    best = float("inf")
    witness = None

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
    for start in range(0, len(a) * len(b), 8192):
        ids = np.arange(start, min(start + 8192, len(a) * len(b)))
        x, y = a[ids // len(b)], b[ids % len(b)]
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
    if witness is None:
        raise ValueError("No finite surface distance")
    return {"gap": best**0.5, "closest_points": witness}
