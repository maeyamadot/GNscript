"""gnscript CLI.

  python tools/gn.py doc set_position noise_texture   # node signatures
  python tools/gn.py doc --search noise               # find nodes
  python tools/gn.py doc --list                       # all node aliases
  python tools/gn.py compile script.py [-o ir.json]   # run DSL + static check (no Blender)
  python tools/gn.py build script.py|ir.json [--render out.png] [--blend out.blend] [--json]
  python tools/gn.py live [script.py] [--blend f]      # Blender GUI with hot reload
  python tools/gn.py install [--uninstall] [--copy]    # use this repo as the Blender extension (development)
  python tools/gn.py dump-schema                       # re-dump schema from Blender

Blender: env GN_BLENDER, else "blender" on PATH. Schema: env GN_SCHEMA.
"""
import argparse
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEFAULT_BLENDER = "blender"  # set GN_BLENDER to the full path of blender(.exe) if it is not on PATH


def blender_exe():
    return os.environ.get("GN_BLENDER", DEFAULT_BLENDER)


def cmd_doc(a):
    from gnscript.schema import load_schema
    s = load_schema()
    if a.list:
        by_base = {}
        for n in s.nodes.values():
            by_base.setdefault(n.raw.get("base"), []).append(n.alias)
        for base, names in sorted(by_base.items()):
            print(f"# {base} ({len(names)})")
            print("  " + ", ".join(sorted(names)))
        return 0
    if a.search:
        for n in s.search(a.search):
            print(f"{n.alias:40s} {n.bl_idname}")
        return 0
    rc = 0
    for name in a.names:
        try:
            print(s.get(name).summary())
            print()
        except KeyError as e:
            print(e, file=sys.stderr)
            rc = 1
    return rc


def cmd_compile(a):
    import gnscript
    from gnscript.ir import Document
    from gnscript.validate import validate
    if a.src.endswith(".json"):
        doc = Document.from_json(Path(a.src).read_text(encoding="utf-8"))
    else:
        gnscript.reset()
        try:
            runpy.run_path(a.src, run_name="__main__")
        except gnscript.GNScriptError as e:
            print(f"[error] {e}")
            return 1
        doc = gnscript.document()
    issues = validate(doc)
    for i in issues:
        print(i)
    n_nodes = sum(len(t.nodes) for t in doc.trees)
    print(f"{len(doc.trees)} tree(s), {n_nodes} nodes, "
          f"{sum(i.level == 'error' for i in issues)} error(s), {sum(i.level == 'warning' for i in issues)} warning(s)")
    if a.output:
        Path(a.output).parent.mkdir(parents=True, exist_ok=True)
        Path(a.output).write_text(doc.to_json(), encoding="utf-8")
        print(f"IR -> {a.output}")
    return 1 if any(i.level == "error" for i in issues) else 0


def cmd_build(a):
    cmd = [blender_exe(), "-b", "--factory-startup", "--python", str(ROOT / "tools" / "run_in_blender.py"),
           "--", "--src", os.path.abspath(a.src), "--base", a.base, "--frames", str(a.frames)]
    for flag, val in (("--main", a.main), ("--blend", a.blend), ("--render", a.render), ("--ir-out", a.ir_out)):
        if val and flag != "--main":
            Path(val).resolve().parent.mkdir(parents=True, exist_ok=True)
        if val:
            cmd += [flag, os.path.abspath(val) if flag != "--main" else val]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    line = next((l for l in p.stdout.splitlines() if l.startswith("GNSCRIPT_RESULT ")), None)
    if line is None:
        print("Blender did not report a result. Tail of output:")
        print("\n".join((p.stdout + p.stderr).splitlines()[-30:]))
        return 2
    res = json.loads(line[len("GNSCRIPT_RESULT "):])
    if a.json:
        print(json.dumps(res, indent=1, ensure_ascii=False))
    else:
        print(f"Blender {res.get('blender')}  main={res.get('main')}  frame={res.get('frame')}  ok={res['ok']}")
        if res.get("error"):
            print(f"ERROR: {res['error']}")
        if res.get("traceback"):
            print(res["traceback"])
        for i in res.get("issues", []):
            print(f"[{i['level']}] {i['where']}: {i['msg']}")
        for w in res.get("node_warnings", []):
            print(f"[node {w['type'].lower()}] {w['message']}")
        if "stats" in res:
            print("stats:", json.dumps(res["stats"], ensure_ascii=False))
        for k in ("render", "blend"):
            if res.get(k):
                print(f"{k}: {res[k]}")
    return 0 if res["ok"] else 1


def cmd_live(a):
    """Start Blender (GUI) with the GNScript Live add-on registered."""
    cmd = [blender_exe()]
    if a.blend:
        cmd.append(os.path.abspath(a.blend))
    cmd += ["--python", str(ROOT / "tools" / "live_start.py"), "--"]
    if a.script:
        cmd += ["--script", os.path.abspath(a.script)]
    subprocess.Popen(cmd)
    print("Blender started. Save the script to hot-reload; see Properties > Modifiers > GNScript.")
    return 0


EXT_ID = "gnscript_live"


def extensions_dir(exe: str) -> Path:
    """user_default extensions folder of the given Blender (asked from Blender itself:
    portable or per-user, any OS)."""
    expr = "import bpy; print('EXTDIR=' + bpy.utils.user_resource('EXTENSIONS', path='user_default'))"
    try:
        out = subprocess.run([exe, "-b", "--factory-startup", "--python-expr", expr],
                             capture_output=True, text=True, timeout=120).stdout
    except OSError as e:
        raise SystemExit(f"cannot run Blender ({exe}): {e}\nset GN_BLENDER to the path of blender(.exe)")
    line = next((l for l in out.splitlines() if l.startswith("EXTDIR=")), None)
    if line is None:
        raise SystemExit(f"cannot get the extensions folder from {exe}")
    return Path(line[len("EXTDIR="):].strip())


COPY_IGNORE = ("out", ".git", "__pycache__", "*.blend", "*.blend1", ".claude", "private")
DEV_FILE = "_dev_repo.txt"

# Development loader: a small extension that runs the add-on straight from the repository
# (for drives that can't hold links, e.g. exFAT). No sys.path change, no top-level module:
# the repository is loaded as the subpackage "<extension>.dev".
LOADER = """# GNScript Live development loader, written by `python tools/gn.py install`.
# Runs the add-on from the repository named in _dev_repo.txt, so edits there apply
# (gnscript library and scripts: hot; the add-on UI itself: after a Blender restart).
import importlib.util
import os
import sys

_HERE = os.path.dirname(__file__)
_NAME = __name__ + ".dev"


def _repo():
    with open(os.path.join(_HERE, "_dev_repo.txt"), encoding="utf-8") as f:
        return f.read().strip()


def register():
    for n in [n for n in sys.modules if n == _NAME or n.startswith(_NAME + ".")]:
        del sys.modules[n]  # fresh code from the repository on every enable
    repo = _repo()
    spec = importlib.util.spec_from_file_location(_NAME, os.path.join(repo, "__init__.py"),
                                                  submodule_search_locations=[repo])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_NAME] = mod
    spec.loader.exec_module(mod)
    mod.register()


def unregister():
    mod = sys.modules.get(_NAME)
    if mod is not None:
        mod.unregister()
"""


def cmd_install(a):
    """Install this repository (it is the extension) into the Blender's
    extensions/user_default, for development, so that edits in the repository apply:
    a junction (symlink), or where the file system can't link (e.g. exFAT) a small loader
    extension that runs the add-on from the repository. --copy: a plain copy instead.
    Users can instead install the GitHub zip with Install from Disk.
    """
    import shutil
    link = extensions_dir(a.blender or blender_exe()) / EXT_ID
    ours = ((link / "gnscript" / "__init__.py").is_file()   # a copy (install --copy, or a zip install)
            or (link / DEV_FILE).is_file()                   # a loader
            or (link / "_repo_root.txt").is_file())          # an older install

    if a.uninstall:
        if _is_link(link):
            os.rmdir(link) if sys.platform == "win32" else link.unlink()  # the link only
        elif ours:
            shutil.rmtree(link)
        elif link.exists():
            print(f"{link} is not a GNscript install; not removing")
            return 1
        print(f"removed {link}")
        return 0

    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_dir() and not _is_link(link) and not any(link.iterdir()):
        link.rmdir()  # empty leftover of a failed junction attempt
    if _is_link(link):
        if link.resolve() == ROOT.resolve():
            print(f"already installed (link): {link} -> {ROOT}")
            return 0
        os.rmdir(link) if sys.platform == "win32" else link.unlink()  # stale link
    elif link.exists() and not ours:
        print(f"{link} exists and is not a GNscript install; move it away first")
        return 1
    if link.exists():
        shutil.rmtree(link)  # our previous copy / loader: replaced below

    if a.copy:
        shutil.copytree(ROOT, link, ignore=shutil.ignore_patterns(*COPY_IGNORE))
        print(f"installed (copy): {link}\nre-run install after editing")
    else:
        try:
            if sys.platform == "win32":
                import _winapi
                _winapi.CreateJunction(str(ROOT), str(link))
            else:
                os.symlink(ROOT, link, target_is_directory=True)
            print(f"installed (link): {link} -> {ROOT}")
        except OSError as e:
            if link.is_dir() and not any(link.iterdir()):
                link.rmdir()  # CreateJunction leaves an empty folder behind when it fails
            link.mkdir()
            shutil.copy2(ROOT / "blender_manifest.toml", link / "blender_manifest.toml")
            (link / "__init__.py").write_text(LOADER, encoding="utf-8")
            (link / DEV_FILE).write_text(str(ROOT), encoding="utf-8")
            print(f"cannot link here (WinError {getattr(e, 'winerror', '?')}, e.g. exFAT): "
                  f"installed a loader that runs the add-on from {ROOT}")
    print('enable "GNScript Live" in Preferences > Add-ons (restart Blender if it was running)')
    return 0


def _is_link(p: Path) -> bool:
    try:
        return p.is_symlink() or p.is_junction()
    except AttributeError:  # Python < 3.12
        return p.is_symlink() or (p.exists() and os.path.realpath(p) != os.path.abspath(p))


def cmd_dump(a):
    out = a.output or str(ROOT / "schema" / "gn_schema_new.json")
    cmd = [blender_exe(), "-b", "--factory-startup", "--python", str(ROOT / "tools" / "dump_schema.py"), "--", out]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print("\n".join(l for l in p.stdout.splitlines() if "dump_schema" in l) or p.stderr[-2000:])
    return p.returncode


def main():
    ap = argparse.ArgumentParser(prog="gn")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("doc")
    d.add_argument("names", nargs="*")
    d.add_argument("--search")
    d.add_argument("--list", action="store_true")
    c = sub.add_parser("compile")
    c.add_argument("src")
    c.add_argument("-o", "--output")
    b = sub.add_parser("build")
    b.add_argument("src")
    b.add_argument("--main")
    b.add_argument("--base", default="cube", choices=["cube", "empty"])
    b.add_argument("--blend")
    b.add_argument("--render")
    b.add_argument("--ir-out")
    b.add_argument("--json", action="store_true")
    b.add_argument("--frames", type=int, default=1, help="step frames 1..N before measuring (simulations)")
    lv = sub.add_parser("live")
    lv.add_argument("script", nargs="?")
    lv.add_argument("--blend")
    ins = sub.add_parser("install")
    ins.add_argument("--blender", help="blender.exe whose extensions folder to use (default: GN_BLENDER)")
    ins.add_argument("--uninstall", action="store_true")
    ins.add_argument("--copy", action="store_true", help="copy the files instead of linking / loading from the repo")
    s = sub.add_parser("dump-schema")
    s.add_argument("-o", "--output")
    a = ap.parse_args()
    return {"doc": cmd_doc, "compile": cmd_compile, "build": cmd_build, "dump-schema": cmd_dump, "live": cmd_live, "install": cmd_install}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
