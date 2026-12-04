# GNScript Live: drive a Geometry Nodes modifier from a gnscript .py file, with hot reload.
# Blender extension (blender_manifest.toml), loaded as bl_ext.user_default.gnscript_live.
#
# Install: `python tools/gn.py install` junctions this folder into the Blender's
# extensions/user_default, then enable "GNScript Live" in Preferences > Add-ons.
# The gnscript library (and user scripts' `from gnscript import Tree`) is found
# through the junction: the repository root is put on sys.path.
import os
import sys
from pathlib import Path

import bpy
from bpy.props import BoolProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

POLL_INTERVAL = 0.5


def _default_root() -> str:
    """The gnscript repository: written by `gn.py install` for copy installs, else found
    above this file (<repo>/blender/gnscript_live/__init__.py; resolve() follows a junction)."""
    here = Path(__file__).resolve().parent
    marker = here / "_repo_root.txt"
    if marker.is_file():
        p = Path(marker.read_text(encoding="utf-8").strip())
        if (p / "gnscript" / "__init__.py").is_file():
            return str(p)
    for p in here.parents:
        if (p / "gnscript" / "__init__.py").is_file():
            return str(p)
    return ""


def _ensure_path(root: str):
    if root and root not in sys.path and (Path(root) / "gnscript").is_dir():
        sys.path.insert(0, root)


_ensure_path(_default_root())


def _live():
    from gnscript import live
    return live


# ---------------------------------------------------------------------------
# preferences
# ---------------------------------------------------------------------------

def _prefs_update(self, context):
    _ensure_path(bpy.path.abspath(self.repo_root))


class GNSCRIPT_AP_prefs(bpy.types.AddonPreferences):
    bl_idname = __package__ or __name__

    repo_root: StringProperty(name="GNscript repository", subtype="DIR_PATH",
                              default=_default_root(), update=_prefs_update)

    def draw(self, context):
        self.layout.prop(self, "repo_root")
        ok = (Path(bpy.path.abspath(self.repo_root)) / "gnscript").is_dir()
        self.layout.label(text="gnscript package found" if ok else "gnscript package NOT found here",
                          icon="CHECKMARK" if ok else "ERROR")


# ---------------------------------------------------------------------------
# operators
# ---------------------------------------------------------------------------

def _context_group(context):
    """Node group the UI is about: the node editor's tree, else the active modifier's group."""
    space = context.space_data
    if space and space.type == "NODE_EDITOR" and space.edit_tree and space.edit_tree.bl_idname == "GeometryNodeTree":
        return space.edit_tree
    obj = context.object
    mod = obj.modifiers.active if obj else None
    if mod and mod.type == "NODES":
        return mod.node_group
    return None


class GNSCRIPT_OT_load(bpy.types.Operator, ImportHelper):
    """Build a node group from a gnscript .py file and put it on the active Geometry Nodes modifier"""
    bl_idname = "gnscript.load"
    bl_label = "Load Script"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".py"
    filter_glob: StringProperty(default="*.py", options={"HIDDEN"})
    relative_path: BoolProperty(name="Relative Path", default=True,
                                description="Store the path relative to the .blend file")

    @classmethod
    def poll(cls, context):
        return context.object is not None

    def execute(self, context):
        group, mod = _live().load_script(context.object, self.filepath, relative=self.relative_path)
        status = group.gnscript_status.splitlines()[0] if group.gnscript_status else ""
        self.report({"ERROR" if status.startswith("ERROR") else "INFO"}, f"{group.name}: {status}")
        return {"FINISHED"}


class GNSCRIPT_OT_reload(bpy.types.Operator):
    """Rebuild the node group from its source script now"""
    bl_idname = "gnscript.reload"
    bl_label = "Reload"
    bl_options = {"REGISTER", "UNDO"}

    group: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        g = bpy.data.node_groups.get(self.group) if self.group else _context_group(context)
        if g is None or not g.gnscript_source:
            self.report({"WARNING"}, "no node group with a source script")
            return {"CANCELLED"}
        ok = _live().rebuild_group(g)
        self.report({"INFO" if ok else "ERROR"}, g.gnscript_status.splitlines()[0])
        return {"FINISHED"}


class GNSCRIPT_OT_open_source(bpy.types.Operator):
    """Open the source script in the system's default editor"""
    bl_idname = "gnscript.open_source"
    bl_label = "Open Source"

    group: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        g = bpy.data.node_groups.get(self.group) if self.group else _context_group(context)
        path = bpy.path.abspath(g.gnscript_source) if g else ""
        if not os.path.isfile(path):
            self.report({"WARNING"}, f"file not found: {path}")
            return {"CANCELLED"}
        if hasattr(os, "startfile"):
            os.startfile(path)
        else:
            import subprocess
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
        return {"FINISHED"}


class GNSCRIPT_OT_detach(bpy.types.Operator):
    """Forget the source script: the node group becomes a normal, hand-editable group"""
    bl_idname = "gnscript.detach"
    bl_label = "Detach Source"
    bl_options = {"REGISTER", "UNDO"}

    group: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        g = bpy.data.node_groups.get(self.group) if self.group else _context_group(context)
        if g:
            g.gnscript_source = ""
            g.gnscript_status = ""
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------

def draw_group(layout, group, width: int = 0):
    if group is None or not group.gnscript_source:
        layout.operator("gnscript.load", icon="FILE_SCRIPT")
        if group is not None:
            layout.label(text="(replaces the active modifier's node group)", icon="INFO")
        return

    row = layout.row(align=True)
    row.prop(group, "gnscript_source", text="")
    row.operator("gnscript.load", text="", icon="FILEBROWSER")  # load another script on the active modifier
    row = layout.row(align=True)
    row.prop(group, "gnscript_auto", text="Auto Reload", toggle=True, icon="FILE_REFRESH")
    op = row.operator("gnscript.reload", text="", icon="PLAY")
    op.group = group.name
    op = row.operator("gnscript.open_source", text="", icon="TEXT")
    op.group = group.name
    op = row.operator("gnscript.detach", text="", icon="UNLINKED")
    op.group = group.name

    import textwrap
    lines = (group.gnscript_status or "not built yet").splitlines()
    box = layout.box()
    bad = lines[0].startswith("ERROR")
    box.alert = bad
    bcol = box.column(align=True)
    bcol.label(text=lines[0], icon="ERROR" if bad else "CHECKMARK")
    chars = max(30, int(width / 7)) if width else 70
    shown = 0
    for ln in lines[1:]:
        indent = " " * (len(ln) - len(ln.lstrip()))
        for part in textwrap.wrap(ln, chars, subsequent_indent=indent + "  ") or [""]:
            if shown >= 14:
                break
            bcol.label(text=part)
            shown += 1
    layout.label(text="Generated: manual node edits are overwritten on reload", icon="INFO")


class GNSCRIPT_PT_modifier(bpy.types.Panel):
    bl_label = "GNScript"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "modifier"

    @classmethod
    def poll(cls, context):
        return context.object is not None

    def draw(self, context):
        obj = context.object
        mod = obj.modifiers.active
        group = mod.node_group if (mod and mod.type == "NODES") else None
        if mod is not None and mod.type == "NODES":
            self.layout.label(text=f"Modifier: {mod.name}", icon="GEOMETRY_NODES")
        draw_group(self.layout, group, context.region.width)


class GNSCRIPT_PT_node_editor(bpy.types.Panel):
    bl_label = "GNScript"
    bl_space_type = "NODE_EDITOR"
    bl_region_type = "UI"
    bl_category = "GNScript"

    @classmethod
    def poll(cls, context):
        return context.space_data.tree_type == "GeometryNodeTree"

    def draw(self, context):
        draw_group(self.layout, context.space_data.edit_tree, context.region.width)


# ---------------------------------------------------------------------------
# hot reload timer
# ---------------------------------------------------------------------------

def _tick():
    try:
        _live().check_sources()
    except Exception as e:  # never kill the timer
        print(f"[gnscript] watcher error: {e}")
    return POLL_INTERVAL


def _source_changed(self, context):
    self.gnscript_mtime = ""  # force a rebuild on the next tick


classes = (GNSCRIPT_AP_prefs, GNSCRIPT_OT_load, GNSCRIPT_OT_reload, GNSCRIPT_OT_open_source,
           GNSCRIPT_OT_detach, GNSCRIPT_PT_modifier, GNSCRIPT_PT_node_editor)


def register():
    T = bpy.types.GeometryNodeTree
    T.gnscript_source = StringProperty(name="Source", subtype="FILE_PATH", update=_source_changed,
                                       description="gnscript .py file this node group is built from")
    T.gnscript_auto = BoolProperty(name="Auto Reload", default=True,
                                   description="Rebuild when the source file is saved")
    T.gnscript_status = StringProperty(name="Status")
    T.gnscript_mtime = StringProperty(name="Source mtime")  # repr(float): FloatProperty is single precision
    T.gnscript_owner = StringProperty(name="Owner", description="Script that generated this helper group")
    for c in classes:
        bpy.utils.register_class(c)
    try:
        prefs = bpy.context.preferences.addons[GNSCRIPT_AP_prefs.bl_idname].preferences
        _ensure_path(bpy.path.abspath(prefs.repo_root))
    except (KeyError, AttributeError):
        pass
    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=POLL_INTERVAL, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
    T = bpy.types.GeometryNodeTree
    for p in ("gnscript_source", "gnscript_auto", "gnscript_status", "gnscript_mtime", "gnscript_owner"):
        if hasattr(T, p):
            delattr(T, p)
