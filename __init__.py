# GNScript Live: drive a Geometry Nodes modifier from a gnscript .py file, with hot reload.
# Blender extension (blender_manifest.toml), loaded as bl_ext.user_default.gnscript_live.
#
# The repository itself is the extension: the GitHub zip can be installed with
# Preferences > Get Extensions > Install from Disk (or `python tools/gn.py install`
# links this folder for development). The bundled gnscript package is imported
# relatively (extension policy: no sys.path changes, no top-level modules); user
# scripts still write `from gnscript import Tree`: gnscript.live provides that name
# only while a script runs.
import os
import sys

import bpy
from bpy.props import BoolProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

POLL_INTERVAL = 0.5


def _live():
    from .gnscript import live
    return live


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
        # the file browser hands over "//..." when the operator has relative_path
        path = os.path.normpath(bpy.path.abspath(self.filepath))
        group, mod = _live().load_script(context.object, path, relative=self.relative_path)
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


def _edit_tree(context):
    space = context.space_data
    if space and space.type == "NODE_EDITOR" and space.edit_tree and space.edit_tree.bl_idname == "GeometryNodeTree":
        return space.edit_tree
    return None


def _uses(group, target) -> bool:
    """Does `group` contain `target` (directly or nested)?"""
    if group == target:
        return True
    return any(n.type == "GROUP" and n.node_tree and _uses(n.node_tree, target) for n in group.nodes)


def _place(context, group, move=False, event=None):
    """Add a group node for `group` to the node editor's tree; None if not possible."""
    tree = _edit_tree(context)
    if tree is None or _uses(group, tree):
        return None
    space = context.space_data
    if event is not None and context.region and context.region.type == "WINDOW":
        space.cursor_location_from_region(event.mouse_region_x, event.mouse_region_y)
    for n in tree.nodes:
        n.select = False
    node = tree.nodes.new("GeometryNodeGroup")
    node.node_tree = group
    node.location = space.cursor_location
    node.select = True
    tree.nodes.active = node
    if move:
        bpy.ops.node.translate_attach_remove_on_cancel("INVOKE_DEFAULT")
    return node


def _load_library(op, context, path):
    cat, groups, errors = _live().load_library(path, relative=op.relative_path)
    for src, msg in errors:
        op.report({"WARNING"}, f"{os.path.basename(src)}: {msg.splitlines()[0]} {' '.join(msg.splitlines()[1:2])}")
    _sync_menus()
    if op.place and len(groups) == 1:
        _place(context, groups[0])
    op.report({"ERROR" if errors and not groups else "INFO"},
              f"{cat}: {len(groups)} node(s)" + (f", {len(errors)} script(s) failed" if errors else ""))
    return {"FINISHED"}


class GNSCRIPT_OT_load_library(bpy.types.Operator, ImportHelper):
    """Build the nodes of a gnscript .py as node groups in a GNScript Add-menu category
    (the file name). No modifier is changed"""
    bl_idname = "gnscript.load_library"
    bl_label = "Load Script as Node"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".py"
    filter_glob: StringProperty(default="*.py", options={"HIDDEN"})
    relative_path: BoolProperty(name="Relative Path", default=True,
                                description="Store the paths relative to the .blend file")
    place: BoolProperty(name="Add to Tree", default=True,
                        description="When one node is loaded, add it to the tree in the node editor")

    def execute(self, context):
        path = os.path.normpath(bpy.path.abspath(self.filepath))  # may come as "//..."
        if not os.path.isfile(path):
            self.report({"ERROR"}, f"not a file: {path}")
            return {"CANCELLED"}
        return _load_library(self, context, path)


class GNSCRIPT_OT_load_library_folder(bpy.types.Operator):
    """Build the nodes of every gnscript .py in a folder (not _*.py) as node groups in a
    GNScript Add-menu category (the folder name). No modifier is changed"""
    bl_idname = "gnscript.load_library_folder"
    bl_label = "Load Folder as Nodes"
    bl_options = {"REGISTER", "UNDO"}

    directory: StringProperty(subtype="DIR_PATH")
    filter_folder: BoolProperty(default=True, options={"HIDDEN"})
    relative_path: BoolProperty(name="Relative Path", default=True,
                                description="Store the paths relative to the .blend file")
    place: BoolProperty(name="Add to Tree", default=True,
                        description="When one node is loaded, add it to the tree in the node editor")

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        path = os.path.normpath(bpy.path.abspath(self.directory))
        if not os.path.isdir(path):
            self.report({"ERROR"}, f"not a folder: {self.directory}")
            return {"CANCELLED"}
        if not _live().library_scripts(path):
            self.report({"WARNING"}, f"no .py in {path}")
            return {"CANCELLED"}
        return _load_library(self, context, path)


class GNSCRIPT_OT_add_node(bpy.types.Operator):
    """Add this script node to the tree"""
    bl_idname = "gnscript.add_node"
    bl_label = "Add Script Node"
    bl_options = {"REGISTER", "UNDO"}

    group: StringProperty(options={"HIDDEN"})
    move: BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _edit_tree(context) is not None

    def invoke(self, context, event):
        return self._run(context, event)

    def execute(self, context):
        return self._run(context, None)

    def _run(self, context, event):
        g = bpy.data.node_groups.get(self.group)
        if g is None:
            self.report({"WARNING"}, f"no node group {self.group!r}")
            return {"CANCELLED"}
        if _place(context, g, move=self.move and event is not None, event=event) is None:
            self.report({"WARNING"}, f"cannot add {g.name} here (it would contain itself)")
            return {"CANCELLED"}
        return {"FINISHED"}


class GNSCRIPT_OT_reload_category(bpy.types.Operator):
    """Rebuild every script of this library category now"""
    bl_idname = "gnscript.reload_category"
    bl_label = "Reload Library"
    bl_options = {"REGISTER", "UNDO"}

    category: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        live = _live()
        done, bad = set(), 0
        for g in live.categories().get(self.category, []):
            src = os.path.normcase(live.abspath(g.gnscript_source))
            if src not in done:
                done.add(src)
                bad += not live.rebuild_group(g)
        self.report({"ERROR" if bad else "INFO"}, f"{self.category}: {len(done)} script(s), {bad} failed")
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------

def _draw_nodes(layout, groups, move: bool):
    """Nodes grouped by the file they come from: a file with several nodes gets a heading."""
    for i, (stem, gs) in enumerate(_live().by_file(groups)):
        if len(gs) > 1:
            if i:
                layout.separator()
            layout.label(text=stem, icon="FILE_SCRIPT")
        for g in gs:
            bad = (g.gnscript_status or "").startswith("ERROR")
            row = layout.row()
            row.alert = bad
            op = row.operator("gnscript.add_node", text=g.name, icon="ERROR" if bad else "NODETREE")
            op.group = g.name
            op.move = move


# One Add submenu per category folder ("vellum", "vellum/solvers"), registered on demand.
_menus: dict[str, type] = {}


def _menu_id(path: str) -> str:
    import hashlib
    return "GNSCRIPT_MT_cat_" + hashlib.md5(path.encode("utf-8")).hexdigest()[:12]


def _draw_folder(layout, path: str):
    live = _live()
    subs = [p for p in live.category_paths() if p.rsplit("/", 1)[0] == path and "/" in p]
    for p in subs:
        if p in _menus:
            layout.menu(_menu_id(p), text=p.rsplit("/", 1)[-1], icon="FILE_FOLDER")
    groups = live.categories().get(path, [])
    if subs and groups:
        layout.separator()
    _draw_nodes(layout, groups, move=True)


def _sync_menus():
    """Register a submenu for every category folder (cheap when nothing changed)."""
    for path in _live().category_paths():
        if path in _menus:
            continue
        cls = type(_menu_id(path), (bpy.types.Menu,), {
            "bl_idname": _menu_id(path), "bl_label": path.rsplit("/", 1)[-1], "gn_path": path,
            "draw": lambda self, context: _draw_folder(self.layout, self.gn_path),
        })
        bpy.utils.register_class(cls)
        _menus[path] = cls


def _unregister_menus():
    for cls in _menus.values():
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
    _menus.clear()


class GNSCRIPT_MT_add(bpy.types.Menu):
    bl_label = "GNScript"
    bl_idname = "GNSCRIPT_MT_add"

    def draw(self, context):
        layout = self.layout
        tops = [p for p in _live().category_paths() if "/" not in p and p in _menus]
        for p in tops:
            layout.menu(_menu_id(p), text=p, icon="FILE_FOLDER")
        if tops:
            layout.separator()
        layout.operator("gnscript.load_library", text="Load Script as Node...", icon="FILE_SCRIPT")
        layout.operator("gnscript.load_library_folder", text="Load Folder as Nodes...", icon="FILE_FOLDER")


def _draw_add_menu(self, context):
    if _edit_tree(context) is not None:
        self.layout.separator()
        self.layout.menu("GNSCRIPT_MT_add", icon="FILE_SCRIPT")


class GNSCRIPT_PT_library(bpy.types.Panel):
    bl_label = "GNScript Library"
    bl_space_type = "NODE_EDITOR"
    bl_region_type = "UI"
    bl_category = "GNScript"

    @classmethod
    def poll(cls, context):
        return context.space_data.tree_type == "GeometryNodeTree" and bool(_live().categories())

    def draw(self, context):
        layout = self.layout
        for cat, groups in _live().categories().items():
            box = layout.box()
            row = box.row()
            row.label(text=cat, icon="FILE_FOLDER")
            op = row.operator("gnscript.reload_category", text="", icon="FILE_REFRESH")
            op.category = cat
            _draw_nodes(box.column(align=True), groups, move=False)


def draw_group(layout, group, width: int = 0, modifier: bool = True):
    """modifier=False (node editor): show the group's script, never load onto the modifier."""
    if group is None or not group.gnscript_source:
        if modifier:
            layout.operator("gnscript.load", icon="FILE_SCRIPT")
            if group is not None:
                layout.label(text="(replaces the active modifier's node group)", icon="INFO")
        return

    row = layout.row(align=True)
    row.prop(group, "gnscript_source", text="")
    if modifier:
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
        layout = self.layout
        col = layout.column(align=True)
        col.operator("gnscript.load_library", icon="FILE_SCRIPT")
        col.operator("gnscript.load_library_folder", icon="FILE_FOLDER")
        tree = context.space_data.edit_tree
        if tree is not None and tree.gnscript_source:
            layout.separator()
            layout.label(text=f"This tree: {tree.name}", icon="NODETREE")
            draw_group(layout, tree, context.region.width, modifier=False)


# ---------------------------------------------------------------------------
# hot reload timer
# ---------------------------------------------------------------------------

def _tick():
    try:
        _live().check_sources()
        _sync_menus()  # categories of a newly opened .blend
    except Exception as e:  # never kill the timer
        print(f"[gnscript] watcher error: {e}")
    return POLL_INTERVAL


def _source_changed(self, context):
    self.gnscript_mtime = ""  # force a rebuild on the next tick


classes = (GNSCRIPT_OT_load, GNSCRIPT_OT_reload, GNSCRIPT_OT_open_source, GNSCRIPT_OT_detach,
           GNSCRIPT_OT_load_library, GNSCRIPT_OT_load_library_folder, GNSCRIPT_OT_add_node, GNSCRIPT_OT_reload_category,
           GNSCRIPT_MT_add, GNSCRIPT_PT_modifier, GNSCRIPT_PT_node_editor, GNSCRIPT_PT_library)


def register():
    T = bpy.types.GeometryNodeTree
    T.gnscript_source = StringProperty(name="Source", subtype="FILE_PATH", update=_source_changed,
                                       description="gnscript .py file this node group is built from")
    T.gnscript_auto = BoolProperty(name="Auto Reload", default=True,
                                   description="Rebuild when the source file is saved")
    T.gnscript_status = StringProperty(name="Status")
    T.gnscript_mtime = StringProperty(name="Source mtime")  # repr(float): FloatProperty is single precision
    T.gnscript_owner = StringProperty(name="Owner", description="Script that generated this group")
    T.gnscript_category = StringProperty(name="Category", description="GNScript Add-menu category (library)")
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.NODE_MT_add.append(_draw_add_menu)
    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=POLL_INTERVAL, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    bpy.types.NODE_MT_add.remove(_draw_add_menu)
    _unregister_menus()
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
    T = bpy.types.GeometryNodeTree
    for p in ("gnscript_source", "gnscript_auto", "gnscript_status", "gnscript_mtime", "gnscript_owner",
              "gnscript_category"):
        if hasattr(T, p):
            delattr(T, p)
