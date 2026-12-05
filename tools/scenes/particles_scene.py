"""Blender script (NOT a gnscript script - don't load it in the GNScript panel).

Builds a test scene for examples/particles_fall.py, steps the simulation, reports
and renders:

    blender -b --python tools/scenes/particles_scene.py -- [--frames 60] [--shots 1,15,30,60]
            [--out out/particles] [--blend out/particles.blend]

Non-destructive: everything goes into a new scene "GNScript Particles" (Emitter 2x2
plane at z=3, Floor 10x10 plane at z=0, Particles object with the ParticleSim
modifier, camera, sun). The saved .blend keeps the script attached, so it
hot-reloads when opened with GNScript Live enabled.
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bmesh  # noqa: E402
import bpy  # noqa: E402
from mathutils import Vector, kdtree  # noqa: E402

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
ap = argparse.ArgumentParser()
ap.add_argument("--script", default=os.path.join(ROOT, "examples", "particles_fall.py"))
ap.add_argument("--frames", type=int, default=60)
ap.add_argument("--shots", default="1,15,30,60")
ap.add_argument("--out", default=os.path.join(ROOT, "out", "particles"))
ap.add_argument("--blend", default=os.path.join(ROOT, "out", "particles.blend"))
ap.add_argument("--volume", action="store_true",
                help="Type=Volume: the Emitter is a cube above the ramp, filled with particles")
ap.add_argument("--lens", type=float, default=35.0, help="camera focal length (zoom in with e.g. 90)")
ap.add_argument("--set", action="append", default=[], help="modifier input, e.g. --set \"Particle Collisions=0\"")
args = ap.parse_args(argv)

def _gnscript_live():
    """The add-on's own gnscript.live: GNScript Live enabled from any extension repository
    (zip install, link, or this repository's `blender` folder), else registered from the repo."""
    import importlib
    import importlib.util
    mod = next((a.module for a in bpy.context.preferences.addons if a.module.endswith(".gnscript_live")), None)
    if mod is None:
        spec = importlib.util.spec_from_file_location("gnscript_live", os.path.join(ROOT, "__init__.py"),
                                                      submodule_search_locations=[ROOT])
        m = importlib.util.module_from_spec(spec)
        sys.modules["gnscript_live"] = m
        spec.loader.exec_module(m)
        m.register()
        mod = "gnscript_live"
        print("[gnscript] registered from repo (not enabled in Preferences)")
    else:
        print("[gnscript] using", mod)
    return importlib.import_module(next(m for m in (mod + ".dev", mod) if m in sys.modules) + ".gnscript.live")


live = _gnscript_live()

# --- a new scene: never touch the user's objects ------------------------------------------
scene = bpy.data.scenes.new("GNScript Particles")
if bpy.context.window is not None:
    bpy.context.window.scene = scene
scene.world = bpy.data.worlds.get("World") or bpy.data.worlds.new("World")


def link(ob):
    scene.collection.objects.link(ob)
    return ob


def plane(name, size, z):
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=size / 2)
    bm.to_mesh(me)
    bm.free()
    ob = link(bpy.data.objects.new(name, me))
    ob.location.z = z
    return ob


if args.volume:  # Type=Volume: the Emitter is a cube that gets filled with particles
    me = bpy.data.meshes.new("Emitter")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=0.8)
    bm.to_mesh(me)
    bm.free()
    emitter = link(bpy.data.objects.new("Emitter", me))
    emitter.location = (0.3, 0.0, 2.6)
    emitter.hide_render = True          # only the particles show
    emitter.display_type = "WIRE"
else:
    emitter = plane("Emitter", 2.0, 3.0)
floor = plane("Floor", 10.0, 0.0)
ramp = plane("Ramp", 3.0, 1.5)
ramp.rotation_euler = (0.0, 0.5236, 0.0)  # 30 deg about Y
colliders = bpy.data.collections.new("Colliders")
scene.collection.children.link(colliders)
scene.collection.objects.unlink(ramp)
colliders.objects.link(ramp)
sim_obj = link(bpy.data.objects.new("Particles", bpy.data.meshes.new("Particles")))  # holder only

cam = link(bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera")))
cam.location = (9.0, -9.0, 5.0)
cam.rotation_euler = (Vector((0, 0, 1.0)) - cam.location).to_track_quat("-Z", "Y").to_euler()
cam.data.lens = args.lens
scene.camera = cam
sun = link(bpy.data.objects.new("Sun", bpy.data.lights.new("Sun", "SUN")))
sun.rotation_euler = (0.6, 0.2, 0.8)
sun.data.energy = 3.0

group, mod = live.load_script(sim_obj, os.path.abspath(args.script), relative=False)
print("[scene]", group.name, "|", group.gnscript_status.replace("\n", " | "))
ids = {it.name: it.identifier for it in group.interface.items_tree if it.item_type == "SOCKET" and it.in_out == "INPUT"}
getattr(mod.properties.inputs, ids["Emitter"]).value = emitter
getattr(mod.properties.inputs, ids["Collision"]).value = floor
if "Collision Collection" in ids:
    getattr(mod.properties.inputs, ids["Collision Collection"]).value = colliders
# material showing the "color" attribute the script writes (Display)
mat = bpy.data.materials.new("Particle Color")
nt = mat.node_tree
attr = nt.nodes.new("ShaderNodeAttribute")
attr.attribute_name = "color"
bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
nt.links.new(attr.outputs["Color"], bsdf.inputs["Base Color"])
nt.links.new(attr.outputs["Color"], bsdf.inputs["Emission Color"])
bsdf.inputs["Emission Strength"].default_value = 0.3
if "Material" in ids:
    getattr(mod.properties.inputs, ids["Material"]).value = mat
if args.volume:
    getattr(mod.properties.inputs, ids["Type"]).value = "Volume"
for kv in args.set:
    k, val = kv.split("=", 1)
    prop = getattr(mod.properties.inputs, ids[k])
    if isinstance(prop.value, bool):
        prop.value = val not in ("0", "false", "False")
    elif isinstance(prop.value, str):
        prop.value = val
    else:
        prop.value = type(prop.value)(float(val))
radius = getattr(mod.properties.inputs, ids["Radius"]).value
print("[scene]", ", ".join(f"{k} = {getattr(mod.properties.inputs, ids[k]).value}"
                            for k in ("Type", "Display", "Show Velocity") if k in ids))

# --- step & report ----------------------------------------------------------------------
scene.frame_start, scene.frame_end = 1, max(args.frames, 250)
# Play Every Frame: when playback drops frames while the simulation computes new ones,
# the simulation cache is thrown away on the way back to the start frame
scene.sync_mode = "NONE"
shots = {int(s) for s in args.shots.split(",") if s}
scene.render.engine = "BLENDER_EEVEE"
scene.render.resolution_x, scene.render.resolution_y = 640, 480
scene.render.image_settings.file_format = "PNG"

os.makedirs(os.path.dirname(args.out), exist_ok=True)
all_warnings = {}
for f in range(1, args.frames + 1):
    scene.frame_set(f)
    for w in mod.node_warnings:  # collect from every frame (some only show at the start)
        all_warnings.setdefault(w.message, f)
    if f in shots or f == args.frames or f % 10 == 0:
        dg = bpy.context.evaluated_depsgraph_get()
        zs = []
        overlaps = 0
        for inst in dg.object_instances:
            if inst.is_instance and inst.parent and inst.parent.original == sim_obj and inst.object.type == "POINTCLOUD":
                mw = inst.matrix_world.copy()   # report in world space
                cos = [mw @ p.co for p in inst.object.data.points]
                zs = [c.z for c in cos]
                kd = kdtree.KDTree(len(cos))
                for i, c in enumerate(cos):
                    kd.insert(c, i)
                kd.balance()
                # pairs closer than 90% of the contact distance (2r)
                overlaps = sum(len(kd.find_range(c, radius * 1.8)) - 1 for c in cos) // 2
        if zs:
            inside = [c for c in cos if abs(c.x) <= 5.0 and abs(c.y) <= 5.0]   # over the 10x10 floor
            below = sum(1 for c in inside if c.z < radius * 0.5)       # through the floor
            on_floor = sum(1 for z in zs if radius * 0.5 <= z < radius * 1.5)
            print(f"[scene] frame {f:3d}: {len(zs):5d} particles, z min {min(zs):7.3f} max {max(zs):6.3f}"
                  f", on floor {on_floor:4d}, below floor {below}, off the floor {len(zs) - len(inside)}"
                  f", overlapping pairs {overlaps}")
        else:
            print(f"[scene] frame {f:3d}: 0 particles")
    if f in shots and args.out:
        scene.render.filepath = os.path.abspath(f"{args.out}_{f:03d}.png")
        bpy.ops.render.render(write_still=True, scene=scene.name)

print("[scene] node warnings (any frame):",
      [f"{m} (first at frame {f})" for m, f in all_warnings.items()] or "none")
if args.blend and bpy.app.background:
    bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(args.blend))
    print("[scene] saved", os.path.abspath(args.blend))
