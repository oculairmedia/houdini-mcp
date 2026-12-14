import json
from types import SimpleNamespace

import numpy as np
import pytest

from houdini_mcp.geometry_health import inspect_geometry


class Vector(np.ndarray):
    def cross(self, other):
        return np.cross(self, other)


class Mesh:
    def __init__(self):
        self.vertices = []
        self.faces = []

    def points(self):
        return self.vertices

    def prims(self):
        return self.faces

    def boundingBox(self):
        return SimpleNamespace(center=lambda: np.zeros(3))

    def point(self, xyz):
        index = len(self.vertices)
        self.vertices.append(
            SimpleNamespace(number=lambda: index, position=lambda: np.array(xyz).view(Vector))
        )

    def cube(self, radius=1, reverse=False):
        start = len(self.vertices)
        for i in range(8):
            self.point([radius if i & axis else -radius for axis in (1, 2, 4)])
        for face in (
            (0, 1, 3, 2),
            (4, 6, 7, 5),
            (0, 4, 5, 1),
            (2, 3, 7, 6),
            (0, 2, 6, 4),
            (1, 5, 7, 3),
        ):
            pts = [self.vertices[start + i] for i in (face[::-1] if reverse else face)]
            center = np.mean([p.position() for p in pts], axis=0)
            self.faces.append(
                SimpleNamespace(
                    number=lambda n=len(self.faces): n,
                    points=lambda ps=pts: ps,
                    isClosed=lambda: True,
                    intrinsicValue=lambda _key: 4 * radius**2,
                    normal=lambda c=center: -c if reverse else c,
                    boundingBox=lambda c=center: SimpleNamespace(center=lambda: c),
                )
            )


@pytest.mark.parametrize("case", ["clean", "cavity", "open", "far_point", "conflict"])
def test_shell_verdict(case):
    def verb(name):
        return SimpleNamespace(
            setParms=lambda _: None, execute=lambda geo, _: geo.cube(reverse=name == "reverse")
        )

    hou = SimpleNamespace(
        Geometry=Mesh,
        Polygon=SimpleNamespace,
        sopNodeTypeCategory=lambda: SimpleNamespace(nodeVerb=verb),
        isUIAvailable=lambda: False,
    )
    mesh = Mesh()
    mesh.cube()
    if case == "cavity":
        mesh.cube(0.5, True)
    if case == "open":
        mesh.faces.pop()
    if case == "far_point":
        mesh.point([1e16] * 3)
    if case == "conflict":
        mesh.faces[0].points().reverse()
    report = json.loads(inspect_geometry(hou, ["/part"], snapshot=mesh))
    assert report["calibration"]["verified"]
    part = report["parts"]["/part"]
    assert part["whole_node_reverse"] == "do_not_reverse"
    if case == "cavity":
        assert part["orientation_counts"] == {"inward": 1, "outward": 1, "unknown": 0}
        assert report["status"] == "unknown" and report["offending_nodes"] == []
    elif case == "open":
        assert part["totals"]["boundary_edges"] == 4 and report["status"] == "unknown"
    elif case == "conflict":
        assert part["totals"]["winding_conflicts"] == 4 and report["status"] == "fail"
    else:
        assert report["status"] == "pass" and part["shells"][0]["signed_volume"] == pytest.approx(
            -8
        )
