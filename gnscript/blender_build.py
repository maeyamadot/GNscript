"""Build IR documents into real Blender node trees. Must run inside Blender."""
from __future__ import annotations

from collections import defaultdict

import bpy

from . import ir

GROUP_IO = {"NodeGroupInput", "NodeGroupOutput"}
DATA_COLLECTIONS = {
    "OBJECT": "objects", "COLLECTION": "collections", "MATERIAL": "materials", "IMAGE": "images",
}


class BuildIssue(dict):
    pass


def _issue(level, where, msg):
    return {"level": level, "where": where, "msg": msg}


def _find_socket(node, side: str, key: str, by_name: bool):
    """Group IO / group nodes: by name. Others: by identifier, then by name
    (zone item sockets are keyed by item name since their identifiers are unstable)."""
    socks = [s for s in getattr(node, side) if s.type != "CUSTOM"]
    if not by_name:
        hit = next((s for s in socks if s.identifier == key), None)
        if hit is not None:
            return hit
    return next((s for s in socks if s.name == key), None)


def _set_default(sock, value):
    if sock.type in DATA_COLLECTIONS and isinstance(value, str):
        coll = getattr(bpy.data, DATA_COLLECTIONS[sock.type])
        value = coll.get(value)
        if value is None:
            raise ValueError(f"no {sock.type.lower()} named {value!r}")
    sock.default_value = value


def _sync_interface(t: ir.Tree, bt, issues) -> list[tuple[str, object]]:
    """Update the tree interface in place.

    Existing sockets with the same (in_out, name, socket_type) are kept, so their
    identifiers - and therefore the values users set on modifiers - survive a rebuild.
    Returns [(identifier, default)] of newly created input sockets.
    """
    existing = [it for it in bt.interface.items_tree if it.item_type == "SOCKET"]
    used = set()
    ordered = []
    created = []
    for s in t.interface:
        item = next((it for it in existing if it.identifier not in used and it.in_out == s.in_out
                     and it.name == s.name and it.socket_type == s.socket_type), None)
        if item is None:
            item = bt.interface.new_socket(name=s.name, in_out=s.in_out, socket_type=s.socket_type)
            if s.in_out == "INPUT":
                created.append((item.identifier, s.default))
        used.add(item.identifier)
        ordered.append((s, item))
    for it in existing:
        if it.identifier not in used:
            bt.interface.remove(it)

    # order: outputs first, then inputs (Blender keeps outputs above inputs)
    order = [p for p in ordered if p[0].in_out == "OUTPUT"] + [p for p in ordered if p[0].in_out == "INPUT"]
    for pos, (_, item) in enumerate(order):
        try:
            bt.interface.move(item, pos)
        except Exception:
            pass

    for s, item in ordered:
        item.description = s.description or ""
        if s.in_out == "INPUT":
            for attr, val in (("default_value", s.default), ("min_value", s.min), ("max_value", s.max)):
                if attr == "default_value" and s.socket_type == "NodeSocketMenu":
                    continue  # menu items exist only once linked to a Menu Switch: set in build()
                if val is not None and hasattr(item, attr):
                    try:
                        setattr(item, attr, val)
                    except Exception as e:
                        issues.append(_issue("warning", f"{t.name}/interface/{s.name}", f"{attr}: {e}"))
    return created


def init_modifier_values(tree, created: list[tuple[str, object]]):
    """Blender gives a socket added to an in-use group the value 0 on existing
    modifiers; set those to the socket default instead (other values untouched)."""
    if not created:
        return
    for ob in bpy.data.objects:
        for mod in ob.modifiers:
            if mod.type != "NODES" or mod.node_group != tree:
                continue
            for ident, default in created:
                if default is None:
                    continue
                prop = getattr(mod.properties.inputs, ident, None)
                if prop is not None and hasattr(prop, "value"):
                    try:
                        prop.value = default
                    except Exception:
                        pass


def build(doc: ir.Document, targets: dict | None = None) -> tuple[dict[str, bpy.types.NodeTree], list[dict]]:
    """Build every tree of `doc`. `targets` maps IR tree names to existing node
    groups to build into (e.g. a group renamed by the user); others are found
    or created by name. Existing groups are updated in place."""
    issues: list[dict] = []
    trees: dict[str, bpy.types.NodeTree] = {}
    targets = targets or {}

    # 1) find or create all trees first so groups can reference each other
    for t in doc.trees:
        bt = targets.get(t.name) or bpy.data.node_groups.get(t.name)
        if bt is None or bt.bl_idname != "GeometryNodeTree":
            bt = bpy.data.node_groups.new(t.name, "GeometryNodeTree")
        bt.nodes.clear()
        trees[t.name] = bt

    # 2) interfaces (in place)
    created = {}
    for t in doc.trees:
        bt = trees[t.name]
        bt.is_modifier = True
        created[t.name] = _sync_interface(t, bt, issues)
        init_modifier_values(bt, created[t.name])

    # 3) nodes, constants, links
    for t in doc.trees:
        issues += _build_tree(t, trees[t.name], trees)

    # 4) menu inputs: their items come from the linked Menu Switch, so defaults go last
    for t in doc.trees:
        bt = trees[t.name]
        menus = {s.name: s.default for s in t.interface
                 if s.in_out == "INPUT" and s.socket_type == "NodeSocketMenu" and s.default is not None}
        for it in bt.interface.items_tree:
            if it.item_type == "SOCKET" and it.in_out == "INPUT" and it.name in menus:
                try:
                    it.default_value = menus[it.name]
                except Exception as e:
                    issues.append(_issue("warning", f"{t.name}/interface/{it.name}",
                                         f"menu default {menus[it.name]!r}: {e}"))
        init_modifier_values(bt, [(i, d) for i, d in created[t.name] if isinstance(d, str)])

    # 5) group nodes made in 3) got their menu inputs before the menus had items and defaults:
    #    set unlinked menu inputs again (the IR constant, else the group's default)
    for t in doc.trees:
        bt = trees[t.name]
        for n in t.nodes:
            bn = bt.nodes.get(n.id)
            if n.type != "GeometryNodeGroup" or bn is None or bn.node_tree is None:
                continue
            defaults = {it.identifier: it.default_value for it in bn.node_tree.interface.items_tree
                        if it.item_type == "SOCKET" and it.in_out == "INPUT" and it.socket_type == "NodeSocketMenu"}
            for s in bn.inputs:
                if s.type != "MENU" or s.is_linked:
                    continue
                val = n.inputs.get(s.name, n.inputs.get(s.identifier, defaults.get(s.identifier)))
                if not val:
                    continue
                try:
                    s.default_value = val
                except Exception as e:
                    issues.append(_issue("warning", f"{t.name}/{n.id}.{s.name}", f"menu value {val!r}: {e}"))

    # 6) the same for group nodes of these groups in trees made by hand (e.g. a library node
    #    placed with the Add menu or by a script): a menu input added to the group, or a node
    #    made before the menu had items, has no value, and a Menu Switch then outputs nothing.
    #    Only empty values are set (a chosen item stays).
    built = {bt for bt in trees.values()}
    own = {bt.name for bt in built}
    for ng in bpy.data.node_groups:
        if ng.name in own:
            continue
        for bn in ng.nodes:
            if bn.bl_idname != "GeometryNodeGroup" or bn.node_tree not in built:
                continue
            fix_menu_inputs(bn)
    return trees, issues


def fix_menu_inputs(bn):
    """Give the unlinked, empty menu inputs of group node `bn` its group's defaults."""
    defaults = {it.identifier: it.default_value for it in bn.node_tree.interface.items_tree
                if it.item_type == "SOCKET" and it.in_out == "INPUT" and it.socket_type == "NodeSocketMenu"}
    for s in bn.inputs:
        if s.type != "MENU" or s.is_linked or s.default_value or not defaults.get(s.identifier):
            continue
        try:
            s.default_value = defaults[s.identifier]
        except Exception:
            pass


def _build_tree(t: ir.Tree, bt, trees) -> list[dict]:
    issues = []
    bnodes = {}
    for n in t.nodes:
        where = f"{t.name}/{n.id}"
        try:
            bn = bt.nodes.new(n.type)
        except RuntimeError as e:
            issues.append(_issue("error", where, f"cannot create {n.type}: {e}"))
            continue
        bn.name = n.id
        if n.label:
            bn.label = n.label
        for pid, val in n.props.items():
            try:
                if pid == "node_tree":
                    val = trees.get(val) or bpy.data.node_groups[val]
                setattr(bn, pid, set(val) if isinstance(val, list) and pid != "node_tree" else val)
            except Exception as e:
                issues.append(_issue("error", where, f"property {pid}={val!r}: {e}"))
        bnodes[n.id] = bn

    # zones: pair input/output, then (re)create item collections
    for n in t.nodes:
        if n.paired_output and n.id in bnodes and n.paired_output in bnodes:
            if not bnodes[n.id].pair_with_output(bnodes[n.paired_output]):
                issues.append(_issue("error", f"{t.name}/{n.id}", f"cannot pair with {n.paired_output}"))
    for n in t.nodes:
        bn = bnodes.get(n.id)
        if bn is None or not n.items:
            continue
        for coll_name, its in n.items.items():
            coll = getattr(bn, coll_name, None)
            if coll is None:
                issues.append(_issue("error", f"{t.name}/{n.id}", f"no item collection {coll_name!r}"))
                continue
            coll.clear()
            for it in its:
                try:
                    if coll_name == "enum_items":  # Menu Switch: items have a name only
                        item = coll.new(it["name"])
                    elif coll_name == "index_switch_items":  # sockets are named "0", "1", ... by Blender
                        coll.new()
                        continue
                    else:
                        item = coll.new(it["socket_type"], it["name"])
                except Exception as e:
                    issues.append(_issue("error", f"{t.name}/{n.id}", f"{coll_name}.new({it}): {e}"))
                    continue
                if item.name != it["name"]:
                    issues.append(_issue("warning", f"{t.name}/{n.id}",
                                         f"item {it['name']!r} was renamed to {item.name!r} by Blender"))

    for n in t.nodes:
        if n.data and n.id in bnodes:
            try:
                _apply_data(bnodes[n.id], n.data)
            except Exception as e:
                issues.append(_issue("error", f"{t.name}/{n.id}", f"data: {e}"))

    by_name = lambda n: n.type in GROUP_IO or n.type == "GeometryNodeGroup"

    for n in t.nodes:
        bn = bnodes.get(n.id)
        if bn is None:
            continue
        for key, val in n.inputs.items():
            where = f"{t.name}/{n.id}.{key}"
            s = _find_socket(bn, "inputs", key, by_name(n))
            if s is None:
                issues.append(_issue("error", where, "no such input"))
                continue
            if not hasattr(s, "default_value"):
                issues.append(_issue("error", where, f"{s.type} socket takes no constant"))
                continue
            try:
                _set_default(s, val)
            except Exception as e:
                issues.append(_issue("error", where, f"cannot set {val!r}: {e}"))
            if not s.enabled:
                issues.append(_issue("warning", where, "constant on a disabled input"))

    nodes_ir = {n.id: n for n in t.nodes}
    # a new link into a multi-input socket (Join Geometry, ...) goes on top: link each such
    # socket's inputs last to first, so they end up in the order the script gave them
    order = {}
    for i, l in enumerate(t.links):
        order.setdefault(l.to, []).append(i)
    rank = {i: (-pos if len(ids) > 1 else 0) for ids in order.values() for pos, i in enumerate(ids)}
    for _, l in sorted(enumerate(t.links), key=lambda il: (il[0] if rank[il[0]] == 0 else order[il[1].to][0],
                                                           rank[il[0]])):
        (fn, fk), (tn, tk) = l.from_, l.to
        where = f"{t.name}/link {fn}.{fk} -> {tn}.{tk}"
        a, b = bnodes.get(fn), bnodes.get(tn)
        if a is None or b is None:
            issues.append(_issue("error", where, "missing node"))
            continue
        so = _find_socket(a, "outputs", fk, by_name(nodes_ir[fn]))
        si = _find_socket(b, "inputs", tk, by_name(nodes_ir[tn]))
        if so is None or si is None:
            issues.append(_issue("error", where, "socket not found"))
            continue
        link = bt.links.new(so, si)
        if not so.enabled:
            issues.append(_issue("warning", where, "output socket is disabled"))
        if not si.enabled:
            issues.append(_issue("warning", where, "input socket is disabled"))
        if not link.is_valid:
            issues.append(_issue("error", where, f"invalid link {so.type} -> {si.type}"))

    _layout(t, bnodes)
    return issues


def _apply_data(bn, data: dict):
    """Color Ramp stops / curve points (see zones.check_data for the shape)."""
    if "color_ramp" in data:
        d, ramp = data["color_ramp"], bn.color_ramp
        for k in ("interpolation", "color_mode", "hue_interpolation"):
            if k in d:
                setattr(ramp, k, d[k])
        els = ramp.elements
        while len(els) > 1:
            els.remove(els[-1])
        (p0, c0), rest = d["elements"][0], d["elements"][1:]
        els[0].position, els[0].color = p0, c0
        for p, c in rest:
            els.new(p).color = c
    if "mapping" in data:
        d, m = data["mapping"], bn.mapping
        clip = d.get("clip")
        m.use_clip = clip is not None
        if clip is not None:
            m.clip_min_x, m.clip_min_y, m.clip_max_x, m.clip_max_y = clip
        for curve, want in zip(m.curves, d["curves"]):
            pts = curve.points
            while len(pts) > len(want):
                pts.remove(pts[-1])
            while len(pts) < len(want):
                pts.new(want[0][0], want[0][1])
            for pt, w in zip(pts, sorted(want, key=lambda w: w[0])):
                pt.location = (w[0], w[1])
                pt.handle_type = w[2] if len(w) > 2 else "AUTO"
        m.update()


def _layout(t: ir.Tree, bnodes):
    """Longest-path layering, left to right."""
    preds = defaultdict(set)
    succs = defaultdict(set)
    for l in t.links:
        preds[l.to[0]].add(l.from_[0])
        succs[l.from_[0]].add(l.to[0])

    rank = {}

    def r(u, seen=()):
        if u in rank:
            return rank[u]
        if u in seen:
            return 0
        rank[u] = 0 if not preds[u] else 1 + max(r(p, seen + (u,)) for p in preds[u])
        return rank[u]

    for n in t.nodes:
        r(n.id)
    maxr = max(rank.values(), default=0)
    for n in t.nodes:
        if n.type == "NodeGroupOutput":
            rank[n.id] = maxr + 1
        if n.type == "NodeGroupInput":
            rank[n.id] = 0

    cols = defaultdict(list)
    for n in t.nodes:
        cols[rank[n.id]].append(n.id)
    ypos = {}
    for c in sorted(cols):
        ids = cols[c]
        ids.sort(key=lambda u: (sum(ypos.get(p, 0) for p in preds[u]) / len(preds[u])) if preds[u] else 0,
                 reverse=True)
        y = 0.0
        for u in ids:
            bn = bnodes.get(u)
            if bn is None:
                continue
            bn.location = (c * 260.0, y)
            ypos[u] = y
            visible = sum(1 for s in bn.inputs if s.enabled) + sum(1 for s in bn.outputs if s.enabled)
            y -= 100 + 24 * visible
