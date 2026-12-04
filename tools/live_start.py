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


argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
ap = argparse.ArgumentParser()
ap.add_argument("--script")
args = ap.parse_args(argv)

live = _gnscript_live()

if args.script:
    mesh = bpy.data.meshes.new("GNScript")
    obj = bpy.data.objects.new("GNScript", mesh)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    cube = bpy.data.objects.get("Cube")
    if cube is not None and not bpy.data.filepath:
        bpy.data.objects.remove(cube)  # factory scene: make room
    group, _ = live.load_script(obj, os.path.abspath(args.script), relative=False)
    print(f"[gnscript] {group.name}: {group.gnscript_status.splitlines()[0]}")
