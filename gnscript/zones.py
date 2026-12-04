"""Socket model of zone nodes and other nodes with dynamic item lists
(zones, Closure, Capture Attribute, Menu / Index Switch, Combine / Separate Bundle).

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
    # Index Switch: inputs Index + one per item, named "0", "1", ... (special-cased below)
    "GeometryNodeIndexSwitch": dict(owner="self", in_=[("Index", "INT")], items_in=["index_switch_items"],
                                    out=[("Output", "UNKNOWN")], items_out=[]),
    # Bundles: items are named values; Separate Bundle picks them out again by name
    "NodeCombineBundle": dict(owner="self", in_=[], items_in=["bundle_items"],
                              out=[("Bundle", "BUNDLE")], items_out=[]),
    "NodeSeparateBundle": dict(owner="self", in_=[("Bundle", "BUNDLE")], items_in=[],
                               out=[], items_out=["bundle_items"]),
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

    if node.type == "GeometryNodeIndexSwitch":
        dt = item_schema_type(node.props.get("data_type", "FLOAT"))
        n = len(items.get("index_switch_items", []))
        return [("Index", "INT")] + [(str(i), dt) for i in range(n)], [("Output", dt)]

    def coll(names):
        return [(it["name"], item_schema_type(it["socket_type"])) for c in names for it in items.get(c, [])]

    return list(spec["in_"]) + coll(spec["items_in"]), list(spec["out"]) + coll(spec["items_out"])


def fixed_names(node_type: str) -> set[str]:
    spec = SPEC[node_type]
    return {k for k, _ in spec["in_"]} | {k for k, _ in spec["out"]}


# ---------------------------------------------------------------------------
# node data: Color Ramp stops and curve points (IR node "data", see ir.py)
# ---------------------------------------------------------------------------
RAMP_ENUMS = {
    "interpolation": ["EASE", "CARDINAL", "LINEAR", "B_SPLINE", "CONSTANT"],
    "color_mode": ["RGB", "HSV", "HSL"],
    "hue_interpolation": ["NEAR", "FAR", "CW", "CCW"],
}
# curve nodes: number of curves (channel order) and default clip rectangle
CURVES = {
    "ShaderNodeFloatCurve": (["value"], [0.0, 0.0, 1.0, 1.0]),
    "ShaderNodeRGBCurve": (["c", "r", "g", "b"], [0.0, 0.0, 1.0, 1.0]),
    "ShaderNodeVectorCurve": (["x", "y", "z"], [-1.0, -1.0, 1.0, 1.0]),
}
HANDLE_TYPES = ["AUTO", "AUTO_CLAMPED", "VECTOR"]


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_data(node_type: str, data: dict) -> list[str]:
    """Problems with a node's `data` (empty list = fine)."""
    errs = []
    for key, d in data.items():
        if key == "color_ramp" and node_type == "ShaderNodeValToRGB":
            for k, v in d.items():
                if k in RAMP_ENUMS:
                    if v not in RAMP_ENUMS[k]:
                        errs.append(f"color_ramp.{k}: {v!r} not in {RAMP_ENUMS[k]}")
                elif k != "elements":
                    errs.append(f"color_ramp: unknown key {k!r}")
            els = d.get("elements", [])
            if not els:
                errs.append("color_ramp: needs at least one stop")
            for e in els:
                if not (isinstance(e, (list, tuple)) and len(e) == 2 and _num(e[0]) and 0 <= e[0] <= 1
                        and isinstance(e[1], (list, tuple)) and len(e[1]) == 4 and all(_num(c) for c in e[1])):
                    errs.append(f"color_ramp stop {e!r}: want [position 0..1, [r, g, b, a]]")
        elif key == "mapping" and node_type in CURVES:
            names, _ = CURVES[node_type]
            curves = d.get("curves", [])
            if len(curves) != len(names):
                errs.append(f"mapping: want {len(names)} curve(s) ({', '.join(names)}), got {len(curves)}")
            for name, pts in zip(names, curves):
                if len(pts) < 2:
                    errs.append(f"curve {name}: needs at least 2 points")
                for p in pts:
                    if not (isinstance(p, (list, tuple)) and len(p) in (2, 3) and _num(p[0]) and _num(p[1])
                            and (len(p) == 2 or p[2] in HANDLE_TYPES)):
                        errs.append(f"curve {name} point {p!r}: want [x, y] or [x, y, handle] ({HANDLE_TYPES})")
            clip = d.get("clip")
            if clip is not None and not (isinstance(clip, (list, tuple)) and len(clip) == 4 and all(map(_num, clip))):
                errs.append(f"mapping.clip {clip!r}: want [min_x, min_y, max_x, max_y] or null")
            for k in d:
                if k not in ("curves", "clip"):
                    errs.append(f"mapping: unknown key {k!r}")
        else:
            errs.append(f"{node_type} takes no data {key!r}")
    return errs
