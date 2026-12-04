"""Intermediate representation of geometry node trees.

Pure data, JSON-serializable, no bpy. Shape:

{
  "format": "gnscript-ir/1",
  "trees": [
    {
      "name": "MyTree",
      "interface": [
        {"in_out": "INPUT", "name": "Geometry", "socket_type": "NodeSocketGeometry"},
        {"in_out": "INPUT", "name": "Height", "socket_type": "NodeSocketFloat",
         "default": 1.0, "min": 0.0}
      ],
      "nodes": [
        {"id": "group_input", "type": "NodeGroupInput"},
        {"id": "n3", "type": "GeometryNodeSetPosition",
         "props": {}, "inputs": {"Offset": [0, 0, 1]}, "label": "lift"}
      ],
      "links": [
        {"from": ["group_input", "Geometry"], "to": ["n3", "Geometry"]}
      ]
    }
  ]
}

Socket keys are schema identifiers for regular nodes, and interface socket
*names* for group input/output nodes and group nodes.

Zones (see gnscript/zones.py): the zone input node has "paired_output"; item
collections live in "items" of the owning node; item sockets are keyed by
item name, fixed zone sockets (Iterations, Delta Time, Skip, ...) by identifier.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict

FORMAT = "gnscript-ir/1"


@dataclass
class InterfaceSocket:
    in_out: str              # "INPUT" | "OUTPUT"
    name: str
    socket_type: str         # NodeSocketGeometry, NodeSocketFloat, ...
    default: object = None
    min: float | None = None
    max: float | None = None
    description: str = ""


@dataclass
class Node:
    id: str
    type: str                                   # bl_idname
    props: dict = field(default_factory=dict)   # node properties (enums etc.)
    inputs: dict = field(default_factory=dict)  # socket key -> constant value
    label: str = ""
    # zones: input node -> id of its output node
    paired_output: str = ""
    # dynamic item collections: {"repeat_items": [{"name": "Geometry", "socket_type": "GEOMETRY"}]}
    items: dict = field(default_factory=dict)
    # node data that is neither a property nor a socket:
    #   {"color_ramp": {"interpolation": "LINEAR", "elements": [[0.0, [r, g, b, a]], ...]}}
    #   {"mapping": {"curves": [[[x, y], [x, y, "VECTOR"], ...], ...], "clip": [x0, y0, x1, y1] | null}}
    data: dict = field(default_factory=dict)


@dataclass
class Link:
    from_: tuple[str, str]   # (node id, output socket key)
    to: tuple[str, str]      # (node id, input socket key)


@dataclass
class Tree:
    name: str
    interface: list[InterfaceSocket] = field(default_factory=list)
    nodes: list[Node] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)

    def node(self, node_id: str) -> Node | None:
        return next((n for n in self.nodes if n.id == node_id), None)


@dataclass
class Document:
    trees: list[Tree] = field(default_factory=list)

    # -- (de)serialization ---------------------------------------------------
    def to_dict(self) -> dict:
        def tree_d(t: Tree):
            return {
                "name": t.name,
                "interface": [{k: v for k, v in asdict(s).items() if v not in (None, "")}
                              for s in t.interface],
                "nodes": [{k: v for k, v in asdict(n).items() if v not in ({}, "")}
                          for n in t.nodes],
                "links": [{"from": list(l.from_), "to": list(l.to)} for l in t.links],
            }
        return {"format": FORMAT, "trees": [tree_d(t) for t in self.trees]}

    def to_json(self, indent=1) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict) -> "Document":
        if d.get("format") != FORMAT:
            raise ValueError(f"unsupported IR format {d.get('format')!r}")
        trees = []
        for td in d["trees"]:
            trees.append(Tree(
                name=td["name"],
                interface=[InterfaceSocket(**s) for s in td.get("interface", [])],
                nodes=[Node(**n) for n in td.get("nodes", [])],
                links=[Link(tuple(l["from"]), tuple(l["to"])) for l in td.get("links", [])],
            ))
        return cls(trees)

    @classmethod
    def from_json(cls, s: str) -> "Document":
        return cls.from_dict(json.loads(s))
