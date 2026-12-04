"""Socket model of zone nodes and other nodes with dynamic item lists.

Zone item sockets have unstable identifiers (Item_3, Main_2, ...), so the IR
refers to them by item *name*. Fixed sockets are referred to by identifier.

Items are stored in the IR on the node that owns the collection in Blender
(the zone output node, or Evaluate Closure itself):

    {"id": "repeat_output_3", "type": "GeometryNodeRepeatOutput",
     "items": {"repeat_items": [{"name": "Geometry", "socket_type": "GEOMETRY"}]}}
    {"id": "repeat_input_2", "type": "GeometryNodeRepeatInput",
     "paired_output": "repeat_output_3"}
"""
from __future__ import annotations

# item socket_type (Blender enum) <-> schema socket type
ITEM_TO_SCHEMA = {"FLOAT": "VALUE"}
SCHEMA_TO_ITEM = {"VALUE": "FLOAT"}
ITEM_TYPES = ["FLOAT", "INT", "BOOLEAN", "VECTOR", "RGBA", "ROTATION", "MATRIX", "STRING", "MENU",
              "OBJECT", "IMAGE", "GEOMETRY", "COLLECTION", "MATERIAL", "BUNDLE", "CLOSURE", "INT_VECTOR"]


def item_schema_type(socket_type: str) -> str:
    return ITEM_TO_SCHEMA.get(socket_type, socket_type)


# For each node type:
#   in / out:   fixed sockets [(identifier, type)] placed before the items
#   items_in / items_out: item collections whose items appear as sockets
#   owner: "self" or "pair" (collections live on the paired output node)
SPEC = {
    "GeometryNodeRepeatInput": dict(owner="pair", in_=[("Iterations", "INT")], items_in=["repeat_items"],
                                    out=[("Iteration", "INT")], items_out=["repeat_items"]),
    "GeometryNodeRepeatOutput": dict(owner="self", in_=[], items_in=["repeat_items"],
                                     out=[], items_out=["repeat_items"]),
    "GeometryNodeSimulationInput": dict(owner="pair", in_=[], items_in=["state_items"],
                                        out=[("Delta Time", "VALUE")], items_out=["state_items"]),
    "GeometryNodeSimulationOutput": dict(owner="self", in_=[("Skip", "BOOLEAN")], items_in=["state_items"],
                                         out=[], items_out=["state_items"]),
    "GeometryNodeForeachGeometryElementInput": dict(
        owner="pair", in_=[("Geometry", "GEOMETRY"), ("Selection", "BOOLEAN")], items_in=["input_items"],
        out=[("Index", "INT"), ("Element", "GEOMETRY")], items_out=["input_items"]),
    "GeometryNodeForeachGeometryElementOutput": dict(
        owner="self", in_=[], items_in=["main_items", "generation_items"],
        out=[("Geometry", "GEOMETRY")], items_out=["main_items", "generation_items"]),
    "NodeClosureInput": dict(owner="pair", in_=[], items_in=[], out=[], items_out=["input_items"]),
    "NodeClosureOutput": dict(owner="self", in_=[], items_in=["output_items"],
                              out=[("Closure", "CLOSURE")], items_out=[]),
    "NodeEvaluateClosure": dict(owner="self", in_=[("Closure", "CLOSURE")], items_in=["input_items"],
                                out=[], items_out=["output_items"]),
    # Capture Attribute (5.x): any number of captured fields
    "GeometryNodeCaptureAttribute": dict(owner="self", in_=[("Geometry", "GEOMETRY"), ("Selection", "BOOLEAN")],
                                         items_in=["capture_items"],
                                         out=[("Geometry", "GEOMETRY"), ("Selection", "BOOLEAN")],
                                         items_out=["capture_items"]),
    # Menu Switch: one input per menu item; outputs Output + one boolean per item (special-cased below)
    "GeometryNodeMenuSwitch": dict(owner="self", in_=[("Menu", "MENU")], items_in=["enum_items"],
                                   out=[("Output", "UNKNOWN")], items_out=["enum_items"]),
}

ZONE_PAIRS = {
    "GeometryNodeRepeatInput": "GeometryNodeRepeatOutput",
    "GeometryNodeSimulationInput": "GeometryNodeSimulationOutput",
    "GeometryNodeForeachGeometryElementInput": "GeometryNodeForeachGeometryElementOutput",
    "NodeClosureInput": "NodeClosureOutput",
}


def is_dynamic(node_type: str) -> bool:
    return node_type in SPEC


def socket_table(node, owner_items: dict | None) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(inputs, outputs) as [(key, schema_type)] for a zone/dynamic node.

    owner_items: the `items` dict of the node owning the collections
    (the node itself or its paired output).
    """
    spec = SPEC[node.type]
    items = owner_items or {}

    if node.type == "GeometryNodeMenuSwitch":
        dt = item_schema_type(node.props.get("data_type", "GEOMETRY"))
        names = [it["name"] for it in items.get("enum_items", [])]
        return [("Menu", "MENU")] + [(n, dt) for n in names], [("Output", dt)] + [(n, "BOOLEAN") for n in names]

    def coll(names):
        return [(it["name"], item_schema_type(it["socket_type"])) for c in names for it in items.get(c, [])]

    return list(spec["in_"]) + coll(spec["items_in"]), list(spec["out"]) + coll(spec["items_out"])


def fixed_names(node_type: str) -> set[str]:
    spec = SPEC[node_type]
    return {k for k, _ in spec["in_"]} | {k for k, _ in spec["out"]}
