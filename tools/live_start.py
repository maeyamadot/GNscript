"""Startup script for `python tools/gn.py live`: makes sure GNScript Live is active
(uses the installed extension if enabled, otherwise registers it from the repo),
and optionally attaches a script to a new object.

    blender [file.blend] --python tools/live_start.py -- [--script path.py]
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import bpy  # noqa: E402

EXT = "bl_ext.user_default.gnscript_live"

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
ap = argparse.ArgumentParser()
ap.add_argument("--script")
args = ap.parse_args(argv)

if EXT in bpy.context.preferences.addons:
    print("[gnscript] using installed extension", EXT)
else:
    try:
        bpy.ops.preferences.addon_enable(module=EXT)  # installed but disabled: enable for this session
        print("[gnscript] enabled", EXT)
    except Exception:
        import importlib.util  # not installed: register straight from the repo (it is the extension)
        spec = importlib.util.spec_from_file_location("gnscript_live", os.path.join(ROOT, "__init__.py"),
                                                      submodule_search_locations=[ROOT])
        gnscript_live = importlib.util.module_from_spec(spec)
        sys.modules["gnscript_live"] = gnscript_live
        spec.loader.exec_module(gnscript_live)
        gnscript_live.register()
        print("[gnscript] registered from repo (run `python tools/gn.py install` to install)")

if args.script:
    import importlib  # the add-on's own copy of gnscript (installed, or registered from the repo above)
    live = importlib.import_module(
        next(m for m in (EXT + ".dev", EXT, "gnscript_live") if m in sys.modules) + ".gnscript.live")
    mesh = bpy.data.meshes.new("GNScript")
    obj = bpy.data.objects.new("GNScript", mesh)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    cube = bpy.data.objects.get("Cube")
    if cube is not None and not bpy.data.filepath:
        bpy.data.objects.remove(cube)  # factory scene: make room
    group, _ = live.load_script(obj, os.path.abspath(args.script), relative=False)
    print(f"[gnscript] {group.name}: {group.gnscript_status.splitlines()[0]}")
