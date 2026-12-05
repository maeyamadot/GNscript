"""Live / hot-reload core. Runs inside Blender, no UI (the add-on draws the UI).

A node group remembers its source script (custom RNA properties registered by
the add-on, see __init__.py at the repository root):

    group.gnscript_source   path of the .py (may be //relative to the .blend)
    group.gnscript_auto     rebuild automatically when the file changes
    group.gnscript_status   last result, shown in the UI
    group.gnscript_mtime    repr() of the source mtime at the last build, then
                            "|<file>=<mtime>" for each script it read with gnscript.use()
    group.gnscript_owner    on groups a script made itself: "<source>::<tree name>"
    group.gnscript_category Add-menu category of a library node (load_library)

One script run rebuilds every group made from it (main tree on a modifier's group,
helper trees, the public nodes of a library). Trees of a script read with
gnscript.use() go to the groups that script owns (shared, not copied), and a change
to that script rebuilds the scripts that use it.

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


def source_stamp(src: str, deps=()) -> str:
    """gnscript_mtime of a script and the scripts it uses ("missing" for a file that is gone)."""
    def mt(p):
        try:
            return repr(os.path.getmtime(p))
        except OSError:
            return "missing"
    return "|".join([mt(src)] + [f"{d}={mt(d)}" for d in deps])


def stamp_deps(stamp: str) -> list[str]:
    """The used scripts recorded in a gnscript_mtime."""
    return [part.rsplit("=", 1)[0] for part in (stamp or "").split("|")[1:]]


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
    """Execute a DSL script. Returns (Document, main tree name or None, public tree names).

    Public trees (the nodes a library offers): `nodes = [a, b]` in the script,
    else `main`, else the last tree.
    """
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
    doc = gnscript.document()
    main = ns.get("main")
    main_name = main.name if isinstance(main, gnscript.Tree) else None
    pub = ns.get("nodes")
    if isinstance(pub, gnscript.Tree):
        pub = [pub]
    if isinstance(pub, (list, tuple)) and all(isinstance(t, gnscript.Tree) for t in pub):
        public = [t.name for t in pub]
    else:
        public = [main_name or (doc.trees[-1].name if doc.trees else "")]
    return doc, main_name, [n for n in public if n]


def _format_exc(path: str) -> str:
    """Short traceback: the error plus frames from the user's script."""
    etype, err, tb = sys.exc_info()
    frames = [f for f in traceback.extract_tb(tb) if os.path.normcase(f.filename) == os.path.normcase(path)]
    lines = [f"{etype.__name__}: {err}"]
    lines += [f"  line {f.lineno}: {f.line}" for f in frames[-3:]]
    return "\n".join(lines)


def source_groups(src: str) -> list:
    """Groups that show the script `src` (absolute path) as their source."""
    p = os.path.normcase(src)
    return [g for g in bpy.data.node_groups
            if getattr(g, "gnscript_source", "") and os.path.normcase(abspath(g.gnscript_source)) == p]


def _owned(src: str, name: str):
    owner = f"{src}::{name}"
    return next((g for g in bpy.data.node_groups if getattr(g, "gnscript_owner", "") == owner), None)


def rebuild_source(src: str, stored: str | None = None, main_group=None, category: str | None = None):
    """Run the script `src` (absolute path) once and rebuild every group made from it.

    main_group: the group that gets the main tree (a modifier's group). Without one, all
    trees go to groups owned by the script (made on first use); the public ones show the
    source (`stored`, as it is kept in the .blend), so they reload and appear in the UI.
    category: put the public groups in this Add-menu category (a library).
    Returns (ok, status, public groups).
    """
    stamp = time.strftime("%H:%M:%S")
    groups = source_groups(src)
    if main_group is None:
        main_group = next((g for g in groups if not g.gnscript_owner), None)
    stored = stored or (groups[0].gnscript_source if groups else src)

    def fail(status):
        for g in groups + ([main_group] if main_group and main_group not in groups else []):
            g.gnscript_status = status
        return False, status, []

    if not os.path.isfile(src):
        return fail(f"ERROR {stamp}\nsource not found: {src}")
    old_deps = stamp_deps(groups[0].gnscript_mtime) if groups else []
    for g in groups:  # a failing script is not run again until a file changes
        g.gnscript_mtime = source_stamp(src, old_deps)

    try:
        reload_library()
        os.environ["GN_SCHEMA"] = str(ensure_schema())
        doc, main_name, public = run_script(src)
        from .dsl import dependencies, origins
        deps, origin = dependencies(), origins()
    except Exception:
        print(f"[gnscript] {src}: script failed\n{traceback.format_exc()}")
        return fail(f"ERROR {stamp}\n" + _format_exc(src))
    if not doc.trees:
        return fail(f"ERROR {stamp}\nscript created no Tree")
    from .validate import validate
    issues = validate(doc)
    errors = [i for i in issues if i.level == "error"]
    if errors:
        return fail(f"ERROR {stamp} (validation, tree unchanged)\n" + "\n".join(str(i) for i in errors[:8]))

    main_name = main_name or doc.trees[-1].name
    global last_main_name
    last_main_name = main_name
    targets = {}
    for t in doc.trees:
        if main_group is not None and t.name == main_name:
            targets[t.name] = main_group
            continue
        owner = origin.get(t.name, src)  # a used script's trees: the groups that script owns
        g = _owned(owner, t.name)
        if g is None:
            g = bpy.data.node_groups.new(t.name, "GeometryNodeTree")  # Blender adds .001 if taken
            g.gnscript_owner = f"{owner}::{t.name}"
        targets[t.name] = g
    from .blender_build import build
    try:
        _, build_issues = build(doc, targets=targets)
    except Exception:
        print(f"[gnscript] {src}: build failed\n{traceback.format_exc()}")
        return fail(f"ERROR {stamp} (build)\n" + traceback.format_exc().splitlines()[-1])

    warnings = [str(i) for i in issues if i.level == "warning"] + \
               [f"[{i['level']}] {i['where']}: {i['msg']}" for i in build_issues]
    n_nodes = sum(len(t.nodes) for t in doc.trees)
    head = f"OK {stamp}  {len(doc.trees)} tree(s), {n_nodes} nodes"
    if warnings:
        head += f", {len(warnings)} warning(s)"
    status = "\n".join([head] + warnings[:8])

    mtime = source_stamp(src, deps)
    pub = [targets[n] for n in public if n in targets]
    for g in pub:
        if not g.gnscript_source:
            g.gnscript_source = stored  # (update callback clears mtime: set it again below)
        if category is not None:  # the latest load decides the category
            g.gnscript_category = category
        if g.gnscript_category:
            g.use_fake_user = True  # library nodes stay in the .blend even when unused
    for g in set(source_groups(src)) | set(pub) | ({main_group} if main_group else set()):
        g.gnscript_status = status
        g.gnscript_mtime = mtime
    return True, status, pub


def rebuild_group(group) -> bool:
    """Rebuild the script `group` was made from. Returns True on success."""
    src = abspath(group.gnscript_source)
    if not src or not os.path.isfile(src):
        group.gnscript_status = f"ERROR {time.strftime('%H:%M:%S')}\nsource not found: {src or '(none)'}"
        return False
    ok, _, _ = rebuild_source(src, main_group=None if group.gnscript_owner else group)
    return ok


def _stored_path(path: str, relative: bool) -> str:
    if relative and bpy.data.filepath:
        try:
            return bpy.path.relpath(path)
        except ValueError:  # different drive
            pass
    return path


def find_group_for_source(path: str):
    groups = source_groups(abspath(path))
    return next((g for g in groups if not g.gnscript_owner), groups[0] if groups else None)


def load_script(obj, path: str, relative: bool = True):
    """Attach a script to `obj`: reuse the group already built from it, or make a new one,
    and put it on the active Geometry Nodes modifier (adding one if needed)."""
    group = find_group_for_source(path)
    if group is None:
        group = bpy.data.node_groups.new(Path(path).stem, "GeometryNodeTree")
        group.gnscript_source = _stored_path(path, relative)
        group.gnscript_auto = True
        if rebuild_group(group) and last_main_name and last_main_name not in bpy.data.node_groups:
            group.name = last_main_name  # name the group after the script's main tree
    mod = obj.modifiers.active if obj.modifiers.active and obj.modifiers.active.type == "NODES" else None
    if mod is None:
        mod = obj.modifiers.new("GNScript", "NODES")
    mod.node_group = group
    return group, mod


def _skip(name: str) -> bool:
    return name.startswith(("_", ".")) or name == "__pycache__"


def library_scripts(path: str, category: str | None = None) -> list[tuple[str, str]]:
    """[(script, category)] for a .py file, or for a folder and its subfolders.

    Categories are folder paths: "vellum", "vellum/solvers". Files and folders starting
    with "_" or "." are skipped (keep helper modules there).
    """
    category = category or Path(path).stem
    if not os.path.isdir(path):
        return [(path, category)]
    out = []
    for f in sorted(os.listdir(path)):
        full = os.path.join(path, f)
        if _skip(f):
            continue
        if os.path.isdir(full):
            out += library_scripts(full, f"{category}/{f}")
        elif f.endswith(".py"):
            out.append((full, category))
    return out


def load_library(path: str, relative: bool = True, category: str | None = None):
    """Build the public nodes of a script, or of every script in a folder (subfolders
    included), as node groups in Add-menu categories (the file / folder path). No modifier
    is touched. Returns (category, [public groups], [(script, error status)])."""
    path = os.path.normpath(path)
    category = category or Path(path).stem
    groups, errors = [], []
    for src, cat in library_scripts(path, category):
        try:
            check_script(src)
        except (NotAGnscriptScript, SyntaxError, OSError) as e:
            errors.append((src, str(e)))
            continue
        ok, status, pub = rebuild_source(src, stored=_stored_path(src, relative), category=cat)
        groups += pub
        if not ok:
            errors.append((src, status))
    return category, groups, errors


def categories() -> dict[str, list]:
    """Add-menu categories: {"folder/sub": [public node groups]}."""
    cats: dict[str, list] = {}
    for g in bpy.data.node_groups:
        c = getattr(g, "gnscript_category", "")
        if c and g.bl_idname == "GeometryNodeTree":
            cats.setdefault(c, []).append(g)
    return {c: sorted(gs, key=lambda g: g.name) for c, gs in sorted(cats.items())}


def category_paths() -> list[str]:
    """Every category and its parent folders ("a", "a/b", ...)."""
    paths = set()
    for c in categories():
        parts = c.split("/")
        paths |= {"/".join(parts[:i]) for i in range(1, len(parts) + 1)}
    return sorted(paths)


def by_file(groups) -> list[tuple[str, list]]:
    """[(script stem, [groups])] in file order: nodes grouped by the file they come from."""
    files: dict[str, list] = {}
    for g in groups:
        files.setdefault(Path(abspath(g.gnscript_source)).stem, []).append(g)
    return sorted(files.items())


def check_sources(force: bool = False) -> int:
    """Rebuild every auto-reload script whose file (or the gnscript library) changed,
    once per script however many groups it made."""
    global _lib_mtime
    lib = library_mtime()
    lib_changed = _lib_mtime and lib != _lib_mtime
    _lib_mtime = lib
    by_src: dict[str, list] = {}
    for g in list(bpy.data.node_groups):
        src = getattr(g, "gnscript_source", "")
        if src and getattr(g, "gnscript_auto", False):
            by_src.setdefault(os.path.normcase(abspath(src)), []).append(g)
    n = 0
    for groups in by_src.values():
        p = abspath(groups[0].gnscript_source)
        if not os.path.isfile(p):
            continue
        mt = source_stamp(p, stamp_deps(groups[0].gnscript_mtime))
        if force or lib_changed or any(g.gnscript_mtime != mt for g in groups):
            rebuild_group(groups[0])
            n += 1
    return n
