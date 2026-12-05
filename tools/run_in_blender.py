"""Runs inside Blender (launched by tools/gn.py build).

    blender -b --factory-startup --python tools/run_in_blender.py -- \
        --src script.py|ir.json [--main TREE] [--base cube|empty] \
        [--blend out.blend] [--render out.png] [--ir-out out.json]

Prints one line `GNSCRIPT_RESULT {json}` with issues, stats and node warnings.
"""
import argparse
import json
import math
import os
import runpy
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402

import gnscript  # noqa: E402
from gnscript import ir  # noqa: E402
from gnscript.validate import validate  # noqa: E402
from gnscript.blender_build import build  # noqa: E402


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--src", required=True)
    p.add_argument("--main")
    p.add_argument("--base", default="cube", choices=["cube", "empty"])
    p.add_argument("--blend")
    p.add_argument("--render")
    p.add_argument("--ir-out")
    p.add_argument("--frames", type=int, default=1, help="step frames 1..N (simulation zones)")
    return p.parse_args(argv)


def load_doc(src, result):
    if src.endswith(".json"):
        with open(src, encoding="utf-8") as f:
            return ir.Document.from_json(f.read()), None
    gnscript.reset()
    sys.path.insert(0, os.path.dirname(os.path.abspath(src)))  # helper modules next to the script, as in live
    try:
        ns = runpy.run_path(src, run_name="__main__")
    finally:
        sys.path.pop(0)
    main = ns.get("main")
    return gnscript.document(), (main.name if isinstance(main, gnscript.Tree) else None)


def stats_of(obj):
    dg = bpy.context.evaluated_depsgraph_get()
    oe = obj.evaluated_get(dg)
    st = {}
    if oe.type == "MESH":
        m = oe.data
        st["mesh"] = {"vertices": len(m.vertices), "edges": len(m.edges), "faces": len(m.polygons),
                      "attributes": {a.name: f"{a.domain}/{a.data_type}" for a in m.attributes
                                     if not a.name.startswith(".")}}
    inst_types = {}
    corners = []
    n_inst = 0
    for inst in dg.object_instances:
        is_ours = (inst.is_instance and inst.parent and inst.parent.original == obj) or \
                  (not inst.is_instance and inst.object.original == obj)
        if not is_ours:
            continue
        if inst.is_instance:
            n_inst += 1
            typ = inst.object.type
            inst_types[typ] = inst_types.get(typ, 0) + 1
            # non-mesh components (point clouds, curves) show up as instances: report their attributes once
            data = inst.object.data
            if typ in ("POINTCLOUD", "CURVES") and typ.lower() not in st and hasattr(data, "attributes"):
                size = len(data.points) if typ == "POINTCLOUD" else len(data.curves)
                st[typ.lower()] = {"count": size, "attributes": {a.name: f"{a.domain}/{a.data_type}"
                                                                for a in data.attributes if not a.name.startswith(".")}}
        if len(corners) < 40000:
            mw = inst.matrix_world.copy()
            corners += [mw @ Vector(c) for c in inst.object.bound_box]
    st["instances"] = {"count": n_inst, "by_type": inst_types}
    if corners:
        lo = Vector((min(c.x for c in corners), min(c.y for c in corners), min(c.z for c in corners)))
        hi = Vector((max(c.x for c in corners), max(c.y for c in corners), max(c.z for c in corners)))
        st["bounds"] = {"min": [round(v, 4) for v in lo], "max": [round(v, 4) for v in hi]}
    return st


def render(obj, bounds, path):
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "MATERIAL"
    scene.display.shading.show_cavity = True
    scene.render.resolution_x, scene.render.resolution_y = 800, 600
    scene.render.image_settings.file_format = "PNG"
    lo, hi = Vector(bounds["min"]), Vector(bounds["max"])
    center = (lo + hi) / 2
    radius = max((hi - lo).length / 2, 0.01)
    cam = scene.camera
    if cam is None:
        cam = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
        scene.collection.objects.link(cam)
        scene.camera = cam
    cam.data.lens = 50
    fov = cam.data.angle
    d = Vector((1.0, -1.2, 0.9)).normalized()
    cam.location = center + d * (radius / math.sin(fov / 2) * 1.05)
    cam.rotation_euler = (-d).to_track_quat("-Z", "Y").to_euler()
    cam.data.clip_end = max(1000, radius * 20)
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)


def main():
    args = parse_args()
    result = {"ok": False, "blender": bpy.app.version_string, "issues": []}
    try:
        doc, main_name = load_doc(args.src, result)
    except Exception as e:
        tb = traceback.format_exc().splitlines()
        result["error"] = f"{type(e).__name__}: {e}"
        result["traceback"] = "\n".join(tb[-12:])
        return result
    if args.ir_out:
        with open(args.ir_out, "w", encoding="utf-8") as f:
            f.write(doc.to_json())
    if not doc.trees:
        result["error"] = "script created no Tree"
        return result

    issues = [{"level": i.level, "where": i.where, "msg": i.msg} for i in validate(doc)]
    result["issues"] = issues
    if any(i["level"] == "error" for i in issues):
        result["error"] = "static validation failed"
        return result

    trees, build_issues = build(doc)
    result["issues"] += build_issues
    main_name = args.main or main_name or doc.trees[-1].name
    result["main"] = main_name

    # base object
    cube = bpy.data.objects.get("Cube")
    if args.base == "cube" and cube is not None:
        obj = cube
    else:
        if cube is not None:
            bpy.data.objects.remove(cube)
        obj = bpy.data.objects.new("GN_Result", bpy.data.meshes.new("GN_Result"))
        bpy.context.scene.collection.objects.link(obj)
    mod = obj.modifiers.new("GNScript", "NODES")
    mod.node_group = trees[main_name]

    scene = bpy.context.scene
    scene.frame_start = 1
    scene.frame_end = max(scene.frame_end, args.frames)
    for f in range(1, max(1, args.frames) + 1):
        scene.frame_set(f)
    result["frame"] = scene.frame_current
    bpy.context.view_layer.update()
    result["stats"] = stats_of(obj)
    result["node_warnings"] = [{"type": w.type, "message": w.message} for w in mod.node_warnings]

    if args.render and "bounds" in result["stats"]:
        render(obj, result["stats"]["bounds"], os.path.abspath(args.render))
        result["render"] = os.path.abspath(args.render)
    if args.blend:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(args.blend))
        result["blend"] = os.path.abspath(args.blend)

    result["ok"] = not any(i["level"] == "error" for i in result["issues"])
    return result


res = main()
print("GNSCRIPT_RESULT " + json.dumps(res, ensure_ascii=False))
