"""gnscript CLI.

  python tools/gn.py doc set_position noise_texture   # node signatures
  python tools/gn.py doc --search noise               # find nodes
  python tools/gn.py doc --list                       # all node aliases
  python tools/gn.py compile script.py [-o ir.json]   # run DSL + static check (no Blender)
  python tools/gn.py build script.py|ir.json [--render out.png] [--blend out.blend] [--json]
  python tools/gn.py live [script.py] [--blend f]      # Blender GUI with hot reload
  python tools/gn.py install [--uninstall]             # junction the add-on into Blender's extensions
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


REPO_MARKER = "_repo_root.txt"  # written into copy installs: where the gnscript repository is


def cmd_install(a):
    """Put blender/gnscript_live into the Blender's extensions/user_default.

    Junction when the file system allows it (NTFS); otherwise (e.g. exFAT) a copy plus
    _repo_root.txt pointing back here. The gnscript library and user scripts are always
    read from this repository, so hot reload works either way; after editing the add-on
    itself, re-run install when it is a copy.
    """
    import shutil
    target = ROOT / "blender" / EXT_ID
    link = extensions_dir(a.blender or blender_exe()) / EXT_ID
    is_copy = link.is_dir() and not _is_link(link) and (link / REPO_MARKER).is_file()

    if a.uninstall:
        if _is_link(link):
            os.rmdir(link)  # removes the junction only
        elif is_copy:
            shutil.rmtree(link)
        elif link.exists():
            print(f"{link} was not installed by gn.py; not removing")
            return 1
        print(f"removed {link}")
        return 0

    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_dir() and not _is_link(link) and not any(link.iterdir()):
        link.rmdir()  # empty leftover of a failed junction attempt
    if _is_link(link):
        if link.resolve() == target.resolve():
            print(f"already installed (junction): {link} -> {target}")
            return 0
        os.rmdir(link)  # stale junction: remove the link only
    elif link.exists() and not is_copy:
        print(f"{link} exists and was not installed by gn.py; move it away first")
        return 1

    if not is_copy:
        try:
            if sys.platform == "win32":
                import _winapi
                _winapi.CreateJunction(str(target), str(link))
            else:
                os.symlink(target, link, target_is_directory=True)
            print(f"installed (junction): {link} -> {target}")
            print('enable "GNScript Live" in Preferences > Add-ons')
            return 0
        except OSError as e:
            print(f"cannot link on this file system (WinError {getattr(e, 'winerror', '?')}, e.g. exFAT); copying instead")
            if link.is_dir() and not any(link.iterdir()):
                link.rmdir()  # CreateJunction leaves an empty folder behind when it fails

    shutil.copytree(target, link, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    (link / REPO_MARKER).write_text(str(ROOT), encoding="utf-8")
    print(f"installed (copy): {link}  [repo: {ROOT}]")
    print("re-run `python tools/gn.py install` after editing blender/gnscript_live")
    print('enable "GNScript Live" in Preferences > Add-ons')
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
    s = sub.add_parser("dump-schema")
    s.add_argument("-o", "--output")
    a = ap.parse_args()
    return {"doc": cmd_doc, "compile": cmd_compile, "build": cmd_build, "dump-schema": cmd_dump, "live": cmd_live, "install": cmd_install}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
