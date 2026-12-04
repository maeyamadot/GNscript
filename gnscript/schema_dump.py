"""Dump the Geometry Nodes schema of the running Blender to JSON (needs bpy).

Usage:
    blender -b --factory-startup --python tools/dump_schema.py -- out.json
or from Python inside Blender:
    from gnscript.schema_dump import dump; dump("out.json")

For every node type that can be added to a GeometryNodeTree, records:
  - bl_idname, label, category-ish info
  - enum / bool / int / float properties (node-level settings like Math.operation)
  - input / output sockets with identifier, name, type, default value, enabled
  - per enum value: socket sets that differ from the default state
"""
import bpy
import json
import sys

NODE_BASE_PROPS = {p.identifier for p in bpy.types.Node.bl_rna.properties}
# Also skip properties defined on common intermediate base classes
for base in ("NodeInternal", "GeometryNode", "FunctionNode", "ShaderNode"):
    cls = getattr(bpy.types, base, None)
    if cls is not None:
        NODE_BASE_PROPS |= {p.identifier for p in cls.bl_rna.properties}


def to_jsonable(v):
    if isinstance(v, (bool, int, float, str)) or v is None:
        return v
    try:
        return [to_jsonable(x) for x in v]
    except TypeError:
        pass
    if hasattr(v, "name"):
        return v.name
    return str(v)


def socket_info(s):
    d = {
        "identifier": s.identifier,
        "name": s.name,
        "type": s.type,            # e.g. GEOMETRY, VALUE, VECTOR, RGBA, INT, BOOLEAN ...
        "bl_idname": s.bl_idname,  # e.g. NodeSocketFloat
        "enabled": bool(s.enabled),
    }
    if getattr(s, "is_multi_input", False):
        d["multi_input"] = True
    if hasattr(s, "default_value"):
        try:
            d["default"] = to_jsonable(s.default_value)
        except Exception:
            pass
    # Field-ness / structure type (4.x+): "SINGLE", "FIELD", "DYNAMIC", ...
    for attr in ("display_shape", "structure_type"):
        if hasattr(s, attr):
            try:
                d[attr] = getattr(s, attr)
            except Exception:
                pass
    return d


def socket_sig(node):
    return (
        [(s.identifier, s.type, bool(s.enabled)) for s in node.inputs],
        [(s.identifier, s.type, bool(s.enabled)) for s in node.outputs],
    )


def sockets_of(node):
    return {
        "inputs": [socket_info(s) for s in node.inputs],
        "outputs": [socket_info(s) for s in node.outputs],
    }


def prop_info(node, p):
    d = {"identifier": p.identifier, "name": p.name, "type": p.type}
    if p.type == "ENUM":
        d["items"] = [i.identifier for i in p.enum_items]
        d["is_flag"] = bool(p.is_enum_flag)
    try:
        d["default"] = to_jsonable(getattr(node, p.identifier))
    except Exception:
        pass
    return d


def node_props(node):
    out = []
    for p in node.bl_rna.properties:
        if p.identifier in NODE_BASE_PROPS or p.is_readonly:
            continue
        if p.type not in {"ENUM", "BOOLEAN", "INT", "FLOAT", "STRING", "POINTER"}:
            continue
        out.append(prop_info(node, p))
    return out


def enum_variants(tree, node, props):
    """For each enum prop, record socket sets that differ from the default."""
    variants = {}
    base_sig = socket_sig(node)
    for p in props:
        if p["type"] != "ENUM" or p.get("is_flag"):
            continue
        ident = p["identifier"]
        default = getattr(node, ident)
        per_value = {}
        for item in p["items"]:
            try:
                setattr(node, ident, item)
            except Exception:
                continue
            sig = socket_sig(node)
            if sig != base_sig:
                per_value[item] = sockets_of(node)
        try:
            setattr(node, ident, default)
        except Exception:
            pass
        if per_value:
            variants[ident] = per_value
    return variants


def candidate_node_classes():
    for name in dir(bpy.types):
        cls = getattr(bpy.types, name)
        try:
            if not issubclass(cls, bpy.types.Node):
                continue
        except TypeError:
            continue
        idname = getattr(cls, "bl_idname", name)
        if idname in {"Node", "NodeInternal", "GeometryNode", "FunctionNode",
                      "ShaderNode", "CompositorNode", "TextureNode", "NodeCustomGroup"}:
            continue
        yield idname, cls


def dump(out_path: str) -> int:
    tree = bpy.data.node_groups.new("__schema_probe__", "GeometryNodeTree")
    nodes = {}
    skipped = []
    # Don't pre-filter with cls.poll(): the Python-side poll of shared
    # Shader/Function nodes is unreliable. nodes.new() itself refuses
    # node types that are not allowed in a GeometryNodeTree.
    for idname, cls in sorted(candidate_node_classes()):
        try:
            node = tree.nodes.new(idname)
        except Exception:
            skipped.append(idname)
            continue
        try:
            allowed = node.poll_instance(tree)
        except Exception:
            allowed = True
        if not allowed:
            tree.nodes.remove(node)
            skipped.append(idname)
            continue
        try:
            props = node_props(node)
            entry = {
                "bl_idname": idname,
                "label": node.bl_label if hasattr(node, "bl_label") else node.name,
                "base": next((b.__name__ for b in cls.__mro__[1:]
                              if b.__name__ in {"GeometryNode", "FunctionNode", "ShaderNode", "NodeInternal"}), "Node"),
                "description": getattr(cls, "bl_description", "") or cls.bl_rna.description,
                "properties": props,
                **sockets_of(node),
            }
            variants = enum_variants(tree, node, props)
            if variants:
                entry["variants"] = variants
            nodes[idname] = entry
        finally:
            tree.nodes.remove(node)

    bpy.data.node_groups.remove(tree)
    data = {
        "blender_version": bpy.app.version_string,
        "node_count": len(nodes),
        "nodes": nodes,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    print(f"[dump_schema] wrote {len(nodes)} nodes to {out_path} (skipped {len(skipped)})")
    return len(nodes)
