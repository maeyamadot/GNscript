"""Live / hot-reload core. Runs inside Blender, no UI (the add-on draws the UI).

A node group remembers its source script (custom RNA properties registered by
the add-on, see __init__.py at the repository root):

    group.gnscript_source   path of the .py (may be //relative to the .blend)
    group.gnscript_auto     rebuild automatically when the file changes
    group.gnscript_status   last result, shown in the UI
    group.gnscript_mtime    repr() of the source mtime at the last build
    group.gnscript_owner    on helper groups: "<source>::<tree name>" of the script that made them

Rebuilding updates the group in place: interface sockets with the same
name/type keep their identifiers, so values set on modifiers survive.
On any error the previous tree is left untouched and the error is stored
in gnscript_status.
"""
from __future__ import annotations

import importlib
import os
import runpy
import sys
import time
import traceback
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = Path(__file__).resolve().parent
# This package's real name: "gnscript" (CLI, tools) or, inside the Blender extension,
# e.g. "bl_ext.user_default.gnscript_live.gnscript".
PKG = __package__
# reload order: dependencies first
_MODULES = [f"{PKG}.{m}" for m in ("schema", "ir", "zones", "dsl", "validate", "blender_build")] + [PKG]

_lib_mtime = 0.0
last_main_name: str | None = None  # main tree name of the last successful script run


def abspath(p: str) -> str:
    return os.path.normpath(bpy.path.abspath(p)) if p else ""


def library_mtime() -> float:
    return max((f.stat().st_mtime for f in PKG_DIR.glob("*.py")), default=0.0)


def reload_library():
    """Reload gnscript so edits to the library itself are hot too."""
    for name in _MODULES:
        mod = sys.modules.get(name)
        if mod is not None:
            importlib.reload(mod)


def ensure_schema() -> Path:
    """Schema for the running Blender version; dumped on first use if missing."""
    from .schema import schema_path_for
    p = schema_path_for(*bpy.app.version[:2])
    if not p.exists():
        from .schema_dump import dump
        p.parent.mkdir(parents=True, exist_ok=True)
        dump(str(p))
    return p


class NotAGnscriptScript(Exception):
    pass


FORBIDDEN_MODULES = {"bpy", "bmesh"}


def check_script(path: str):
    """Refuse files that are not gnscript scripts before running them.

    A gnscript script only describes a tree; it must import gnscript and must not
    touch Blender data (bpy/bmesh) - running a Blender script here would modify
    the open file (and on every save, with auto reload).
    """
    import ast
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            mods.add(node.module.split(".")[0])
    bad = sorted(mods & FORBIDDEN_MODULES)
    if bad:
        raise NotAGnscriptScript(
            f"not a gnscript script: it imports {', '.join(bad)} (Blender scripts are not run here). "
            f"Load a script that builds a gnscript Tree, e.g. examples/particles_fall.py")
    if "gnscript" not in mods:
        raise NotAGnscriptScript("not a gnscript script: it does not import gnscript")


class _GnscriptName:
    """While a script runs, make `import gnscript` (and gnscript.<sub>) mean this package,
    then put sys.modules back: the extension adds no top-level module for good."""

    def __enter__(self):
        pkg = sys.modules[PKG]
        names = {"gnscript": pkg}
        names.update({"gnscript." + n[len(PKG) + 1:]: m for n, m in list(sys.modules.items())
                      if n.startswith(PKG + ".")})
        self.saved = {n: sys.modules.get(n) for n in names}
        if PKG != "gnscript":
            sys.modules.update(names)
        return pkg

    def __exit__(self, *exc):
        if PKG != "gnscript":
            for n, m in self.saved.items():
                if m is None:
                    sys.modules.pop(n, None)
                else:
                    sys.modules[n] = m


def run_script(path: str):
    """Execute a DSL script and return (Document, main tree name or None)."""
    check_script(path)
    script_dir = os.path.dirname(path)
    sys.path.insert(0, script_dir)  # helper modules next to the script (only while it runs)
    try:
        with _GnscriptName() as gnscript:
            gnscript.reset()
            ns = runpy.run_path(path, run_name="__main__")
    finally:
        try:
            sys.path.remove(script_dir)
        except ValueError:
            pass
    main = ns.get("main")
    return gnscript.document(), (main.name if isinstance(main, gnscript.Tree) else None)


def _format_exc(path: str) -> str:
    """Short traceback: the error plus frames from the user's script."""
    etype, err, tb = sys.exc_info()
    frames = [f for f in traceback.extract_tb(tb) if os.path.normcase(f.filename) == os.path.normcase(path)]
    lines = [f"{etype.__name__}: {err}"]
    lines += [f"  line {f.lineno}: {f.line}" for f in frames[-3:]]
    return "\n".join(lines)


def _helper_targets(doc, main_name: str, group, src: str) -> dict:
    """Map IR tree names to node groups: the main tree -> `group`; helper trees -> groups
    previously made by this script (never someone else's group with the same name)."""
    targets = {main_name: group}
    for t in doc.trees:
        if t.name == main_name:
            continue
        owner = f"{src}::{t.name}"
        found = next((g for g in bpy.data.node_groups if getattr(g, "gnscript_owner", "") == owner), None)
        if found is None:
            found = bpy.data.node_groups.new(t.name, "GeometryNodeTree")  # Blender adds .001 if taken
            found.gnscript_owner = owner
        targets[t.name] = found
    return targets


def rebuild_group(group) -> bool:
    """Rebuild `group` from its source script. Returns True on success."""
    src = abspath(group.gnscript_source)
    stamp = time.strftime("%H:%M:%S")
    if not src or not os.path.isfile(src):
        group.gnscript_status = f"ERROR {stamp}\nsource not found: {src or '(none)'}"
        return False
    try:
        group.gnscript_mtime = repr(os.path.getmtime(src))
    except OSError:
        pass

    try:
        reload_library()
        schema_path = ensure_schema()
        os.environ["GN_SCHEMA"] = str(schema_path)
        doc, main_name = run_script(src)
    except Exception:
        group.gnscript_status = f"ERROR {stamp}\n" + _format_exc(src)
        print(f"[gnscript] {group.name}: script failed\n{traceback.format_exc()}")
        return False

    if not doc.trees:
        group.gnscript_status = f"ERROR {stamp}\nscript created no Tree"
        return False
    from .validate import validate
    issues = validate(doc)
    errors = [i for i in issues if i.level == "error"]
    if errors:
        group.gnscript_status = f"ERROR {stamp} (validation, tree unchanged)\n" + "\n".join(str(i) for i in errors[:8])
        return False

    main_name = main_name or doc.trees[-1].name
    global last_main_name
    last_main_name = main_name
    from .blender_build import build
    try:
        _, build_issues = build(doc, targets=_helper_targets(doc, main_name, group, src))
    except Exception:
        group.gnscript_status = f"ERROR {stamp} (build)\n" + traceback.format_exc().splitlines()[-1]
        print(f"[gnscript] {group.name}: build failed\n{traceback.format_exc()}")
        return False

    warnings = [str(i) for i in issues if i.level == "warning"] + \
               [f"[{i['level']}] {i['where']}: {i['msg']}" for i in build_issues]
    n_nodes = sum(len(t.nodes) for t in doc.trees)
    head = f"OK {stamp}  {len(doc.trees)} tree(s), {n_nodes} nodes"
    if warnings:
        head += f", {len(warnings)} warning(s)"
    group.gnscript_status = "\n".join([head] + warnings[:8])
    return True


def find_group_for_source(path: str):
    p = os.path.normcase(abspath(path))
    return next((g for g in bpy.data.node_groups
                 if getattr(g, "gnscript_source", "") and os.path.normcase(abspath(g.gnscript_source)) == p), None)


def load_script(obj, path: str, relative: bool = True):
    """Attach a script to `obj`: reuse the group already built from it, or make a new one,
    and put it on the active Geometry Nodes modifier (adding one if needed)."""
    group = find_group_for_source(path)
    new = group is None
    if new:
        group = bpy.data.node_groups.new(Path(path).stem, "GeometryNodeTree")
        src = path
        if relative and bpy.data.filepath:
            try:
                src = bpy.path.relpath(path)
            except ValueError:  # different drive
                src = path
        group.gnscript_source = src
        group.gnscript_auto = True
        if rebuild_group(group) and last_main_name and last_main_name not in bpy.data.node_groups:
            group.name = last_main_name  # name the group after the script's main tree
    mod = obj.modifiers.active if obj.modifiers.active and obj.modifiers.active.type == "NODES" else None
    if mod is None:
        mod = obj.modifiers.new("GNScript", "NODES")
    mod.node_group = group
    return group, mod


def check_sources(force: bool = False) -> int:
    """Rebuild every auto-reload group whose source (or the gnscript library) changed."""
    global _lib_mtime
    lib = library_mtime()
    lib_changed = _lib_mtime and lib != _lib_mtime
    _lib_mtime = lib
    n = 0
    for g in list(bpy.data.node_groups):
        src = getattr(g, "gnscript_source", "")
        if not src or not getattr(g, "gnscript_auto", False):
            continue
        p = abspath(src)
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        if force or lib_changed or repr(mt) != g.gnscript_mtime:
            rebuild_group(g)
            n += 1
    return n
