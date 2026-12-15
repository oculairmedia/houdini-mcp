"""Embedded source for the polder Python SOPs, executed by Houdini itself."""

import math
import random

import hou

g = hou.pwd().geometry()
layer = hou.pwd().name()
V = hou.Vector3
r = random.Random(1812)
u = r.uniform
cd = g.addAttrib(hou.attribType.Point, "Cd", (1.0, 1.0, 1.0))
wood = (0.23, 0.12, 0.06)
white = (0.93, 0.86, 0.65)
green = (0.034, 0.145, 0.12)
grass = (0.23, 0.39, 0.105)
brick = (0.52, 0.15, 0.066)


def solid(coords, faces, color):
    pts = g.createPoints(coords)
    center = sum((V(p) for p in coords), V()) / len(coords)
    for p in pts:
        p.setAttribValue(cd, color)
    for ids in faces:
        a, b, c = (V(coords[i]) for i in ids[:3])
        if (b - a).cross(c - a).dot(a - center) > 0:
            ids = ids[::-1]
        poly = g.createPolygon()
        for i in ids:
            poly.addVertex(pts[i])


def beam(a, b, w, d, c):
    a, b = V(a), V(b)
    axis = (b - a).normalized()
    right = axis.cross(V(0, 1, 0) if abs(axis[1]) < 0.99 else V(0, 0, 1)).normalized()
    up = right.cross(axis)
    solid(
        [
            tuple(p + right * (i * w / 2) + up * (j * d / 2))
            for p in (a, b)
            for i, j in [(-1, -1), (1, -1), (1, 1), (-1, 1)]
        ],
        [(0, 1, 2, 3), (4, 5, 6, 7)] + [(i, (i + 1) % 4, 4 + (i + 1) % 4, i + 4) for i in range(4)],
        c,
    )


def box(x, y, z, w, h, d, c):
    beam((x, y - h / 2, z), (x, y + h / 2, z), w, d, c)


def crown(x, y, z, s, c):
    pts = [(x, y - s * 0.6, z), (x, y + s, z)] + [
        (
            x + s * math.cos(i * math.pi / 3),
            y + u(-0.18, 0.18) * s,
            z + s * math.sin(i * math.pi / 3),
        )
        for i in range(6)
    ]
    solid(pts, [(k, i + 2, (i + 1) % 6 + 2) for k in (0, 1) for i in range(6)], c)


if layer == "HORIZON":
    beam((-226, 40, -114), (8, 40, 264), 1, 90, (1.6, 2.9, 4.1))
    for _ in range(100):
        x = u(-94, 25)
        z = u(66, 95)
        crown(x, 1, z, u(2, 5), (0.13, 0.25, 0.14))
        crown(u(-87, -64), 1, u(-60, 65), u(2, 5), (0.17, 0.29, 0.15))

if layer == "POLDER":
    box(0, -0.35, 0, 260, 0.6, 280, grass)
    for i in range(-7, 8):
        if i in (0, 1):
            continue
        box(
            i * 16,
            0.005,
            0,
            15.65,
            0.04,
            240,
            r.choice([grass, (0.38, 0.49, 0.13), (0.48, 0.53, 0.21), (0.3, 0.44, 0.13)]),
        )
        box(i * 16 + 8, 0.022, 0, 0.46, 0.04, 240, (0.095, 0.26, 0.28))
    box(0, 0.017, 0, 18, 0.04, 240, grass)
    box(21, 0.017, 0, 8, 0.04, 240, grass)
    box(13, 0.045, 0, 8, 0.08, 240, (0.047, 0.28, 0.36))
    for x in (9, 17):
        box(x, 0.095, 0, 0.52, 0.19, 240, (0.32, 0.41, 0.135))
    for _ in range(320):
        box(
            u(9.5, 16.5),
            0.087,
            u(-30, 30),
            u(0.09, 0.89),
            0.004,
            u(0.014, 0.064),
            r.choice([(0.32, 0.63, 0.66), (0.095, 0.39, 0.43)]),
        )
    for a, b in [
        ((0, 0.06, -3), (0, 0.06, -7)),
        ((0, 0.06, -7), (9, 0.06, -7)),
        ((17, 0.06, -7), (27, 0.06, -7)),
    ]:
        beam(a, b, 1.85, 0.048, (0.72, 0.56, 0.32))
    for z in (-7.65, -6.35):
        box(4.6, 0.087, z, 8.6, 0.01, 0.095, (0.53, 0.37, 0.22))

if layer == "FOOTBRIDGE":

    def deck(x):
        return 0.13 + 0.74 * math.sin(math.pi * (x - 8) / 10)

    for i in range(50):
        x = 8.1 + i * 0.2
        box(x, deck(x), -7, 0.194, 0.1, 2.12, (u(0.34, 0.47), 0.235, 0.11))
    for z in (-7.95, -6.05):
        for i in range(11):
            x = 8 + i
            y = deck(x)
            box(x, y + 0.49, z, 0.12, 1.14, 0.12, white)
            box(x, y + 1.08, z, 0.16, 0.09, 0.16, green)
            if i % 2:
                box(x, y / 2, z, 0.22, y, 0.22, wood)
            if i < 10:
                for off, c in [(-0.11, wood), (0.54, white), (0.97, green)]:
                    beam((x, y + off, z), (x + 1, deck(x + 1) + off, z), 0.12, 0.12, c)

if layer == "PUNT":
    box(10.55, 0.22, 1, 1.18, 0.21, 4.48, wood)
    for x in (9.94, 11.16):
        box(x, 0.38, 1, 0.105, 0.49, 4.6, green)
        box(x, 0.64, 1, 0.14, 0.06, 4.65, white)
    for z in (-1.23, 3.23):
        box(10.55, 0.36, z, 1.2, 0.43, 0.12, green)
    for z in (-0.7, 1, 2.7):
        box(10.55, 0.49, z, 1.15, 0.08, 0.33, (0.64, 0.36, 0.14))
    for z in (-1, 3):
        box(9.46, 0.47, z, 0.15, 0.94, 0.15, wood)
        beam((9.46, 0.75, z), (10, 0.55, z), 0.034, 0.034, white)
    beam((10.1, 0.69, -0.9), (10.8, 0.69, 2.62), 0.07, 0.07, wood)

if layer == "FARMSTEAD":
    for x, z, s in [(-13, 12, 1.0), (-19, 19, 0.82), (-10, 24, 0.65), (-16, -18, 0.8)]:

        def b(dx, y, dz, w, h, d, c, x=x, yscale=s, z=z):
            box(x + dx * yscale, y * yscale, z + dz * yscale, w * yscale, h * yscale, d * yscale, c)

        b(0, 1.65, 0, 7, 3.3, 5, brick)
        b(0, 0.25, 0, 7.1, 0.42, 5.1, wood)
        for side in (-1, 1):
            for step in range(6):
                b(side * 3.49, 3.49 + step * 0.4, 0, 0.21, 0.41, 5 - step * 0.81, brick)
            beam(
                (x, 5.7 * s, z),
                (x, 3.18 * s, z + side * 2.8 * s),
                7.5 * s,
                0.22 * s,
                (0.37, 0.079, 0.047),
            )
            beam(
                (x + 3.78 * s, 5.75 * s, z),
                (x + 3.78 * s, 3.18 * s, z + side * 2.8 * s),
                0.14 * s,
                0.23 * s,
                white,
            )
        b(1, 5.68, 0.45, 0.55, 1.8, 0.55, brick)
        b(1, 6.6, 0.45, 0.68, 0.12, 0.68, wood)
        b(3.59, 1.23, 0, 0.15, 2.36, 1.1, green)
        for dz, y in [(-1.66, 1.8), (1.66, 1.8), (0, 4.25)]:
            b(3.62, y, dz, 0.14, 1.16, 0.84, white)
            for a in (-0.17, 0.17):
                for j in (-0.25, 0.25):
                    b(3.7, y + j, dz + a, 0.04, 0.42, 0.27, (0.12, 0.25, 0.28))
        for dx in (-2.4, -0.8, 0.8, 2.4):
            b(dx, 1.75, -2.55, 1.2, 1.4, 0.14, white)
            b(dx, 1.75, -2.64, 1, 1.2, 0.08, green)

if layer == "WILLOWS":
    for x, z in [
        (7, 11),
        (7, 17),
        (7, 24),
        (7, -16),
        (7, -23),
        (-7, -13),
        (-12, -10),
        (-9, 8),
        (-14, 5),
        (-19, 8),
        (-19, 22),
        (-12, 29),
    ]:
        h = u(2, 3.2)
        beam((x, 0, z), (x + 0.28, h, z), 0.52, 0.47, wood)
        for _ in range(9):
            a = u(0, 6.28)
            d = u(0.45, 1.56)
            top = (x + math.sin(a) * d, h + u(1.15, 2.96), z + math.cos(a) * d)
            beam((x + 0.28, h - 0.26, z), top, 0.125, 0.125, wood)
            crown(
                *top,
                u(0.85, 1.45),
                r.choice([(0.22, 0.38, 0.09), (0.39, 0.52, 0.14), (0.12, 0.29, 0.095)]),
            )
    for x in (9.23, 16.77):
        for _ in range(90):
            z = u(-21, 24)
            if abs(z + 7) < 1.45:
                continue
            for _ in range(4):
                beam(
                    (x, 0, z),
                    (x + u(-0.22, 0.22), u(0.25, 0.87), z + u(-0.24, 0.24)),
                    0.034,
                    0.034,
                    r.choice([grass, (0.54, 0.46, 0.18)]),
                )

if layer == "BULB_FIELDS":
    for j, c in enumerate(
        [(0.85, 0.14, 0.08), (0.97, 0.55, 0.05), (0.85, 0.23, 0.32), (0.9, 0.74, 0.29)]
    ):
        for i in range(4):
            x = -6 + j * 3.25 + i * 0.69
            box(x, 0.12, -20, 0.52, 0.17, 15, green)
            for k in range(50):
                box(x, u(0.27, 0.36), -27.3 + k * 0.3, 0.49, 0.18, 0.276, c)
    for z in (7, 8):
        for i in range(14):
            x = -6 + i
            box(x, 0.6, z, 0.09, 1.17, 0.09, wood)
            if i < 13:
                for y in (0.45, 0.91):
                    box(x + 0.5, y, z, 1.04, 0.096, 0.068, white)
