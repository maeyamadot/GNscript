"""Static validation of IR documents against the schema (no Blender needed)."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from . import ir, zones
from .schema import Schema, load_schema, norm

GROUP_IO = {"NodeGroupInput", "NodeGroupOutput"}
NUMERIC = {"VALUE", "INT", "BOOLEAN", "VECTOR", "RGBA", "ROTATION", "MATRIX"}
# implicit conversions Blender refuses between numeric types
NUMERIC_BAD = {("MATRIX", "VALUE"), ("MATRIX", "INT"), ("MATRIX", "BOOLEAN"), ("MATRIX", "RGBA"),
               ("ROTATION", "VALUE"), ("ROTATION", "INT"), ("ROTATION", "BOOLEAN"), ("ROTATION", "RGBA"),
               ("VALUE", "ROTATION"), ("INT", "ROTATION"), ("BOOLEAN", "ROTATION"), ("RGBA", "ROTATION"),
               ("VALUE", "MATRIX"), ("INT", "MATRIX"), ("BOOLEAN", "MATRIX"), ("RGBA", "MATRIX"),
               ("VECTOR", "MATRIX")}
BL_TO_TYPE = {
    "NodeSocketGeometry": "GEOMETRY", "NodeSocketFloat": "VALUE", "NodeSocketInt": "INT",
    "NodeSocketBool": "BOOLEAN", "NodeSocketVector": "VECTOR", "NodeSocketColor": "RGBA",
    "NodeSocketString": "STRING", "NodeSocketRotation": "ROTATION", "NodeSocketMatrix": "MATRIX",
    "NodeSocketMaterial": "MATERIAL", "NodeSocketObject": "OBJECT", "NodeSocketCollection": "COLLECTION",
    "NodeSocketImage": "IMAGE", "NodeSocketMenu": "MENU", "NodeSocketBundle": "BUNDLE",
    "NodeSocketClosure": "CLOSURE",
}


@dataclass
class Issue:
    level: str   # "error" | "warning"
    where: str
    msg: str

    def __str__(self):
        return f"[{self.level}] {self.where}: {self.msg}"


_STR_OK = {"STRING", "MENU", "OBJECT", "COLLECTION", "MATERIAL", "IMAGE", "TEXTURE", "FONT", "SCENE", "TEXT",
           "MASK", "SOUND", "UNKNOWN", "CUSTOM"}
_NUM = {"VALUE", "INT", "BOOLEAN"}
_VEC = {"VECTOR", "RGBA", "ROTATION", "MATRIX", "INT_VECTOR"}


def _constant_mismatch(sock_type: str, value) -> str | None:
    """Why a constant can't go into a socket of this type (None if it can)."""
    if isinstance(value, str):
        if sock_type not in _STR_OK:
            return f"text {value!r} can't be a constant here (an enum value given positionally?)"
    elif isinstance(value, (bool, int, float)):
        if sock_type not in _NUM | _VEC | {"UNKNOWN", "CUSTOM"}:
            return f"number {value!r} can't be a constant here"
    elif isinstance(value, list):
        if sock_type not in _VEC | {"UNKNOWN", "CUSTOM"}:
            return f"vector {value!r} can't be a constant here"
    return None


def compatible(src: str, dst: str) -> bool:
    if "UNKNOWN" in (src, dst) or "CUSTOM" in (src, dst):
        return True
    if src == dst:
        return True
    if src in NUMERIC and dst in NUMERIC:
        return (src, dst) not in NUMERIC_BAD
    if dst == "MENU" or src == "MENU":
        return False
    return False


def validate(doc: ir.Document, schema: Schema | None = None) -> list[Issue]:
    schema = schema or load_schema()
    issues: list[Issue] = []
    trees = {t.name: t for t in doc.trees}
    if len(trees) != len(doc.trees):
        issues.append(Issue("error", "document", "duplicate tree names"))

    for t in doc.trees:
        issues += _validate_tree(t, trees, schema)
    return issues


def _socket_table(t: ir.Tree, trees, schema: Schema, node: ir.Node, side: str, issues, where):
    """Return {key: (type, enabled, multi)} for the node's sockets on `side`."""
    if zones.is_dynamic(node.type):
        owner = node
        if zones.SPEC[node.type]["owner"] == "pair":
            owner = t.node(node.paired_output) if node.paired_output else None
        table = zones.socket_table(node, owner.items if owner else {})[0 if side == "inputs" else 1]
        return {k: (typ, True, False) for k, typ in table}
    if node.type == "NodeGroupInput" and side == "outputs":
        return {s.name: (BL_TO_TYPE.get(s.socket_type, "UNKNOWN"), True, False)
                for s in t.interface if s.in_out == "INPUT"}
    if node.type == "NodeGroupOutput" and side == "inputs":
        return {s.name: (BL_TO_TYPE.get(s.socket_type, "UNKNOWN"), True, False)
                for s in t.interface if s.in_out == "OUTPUT"}
    if node.type in GROUP_IO:
        return {}
    if node.type == "GeometryNodeGroup":
        ref = trees.get(node.props.get("node_tree"))
        if ref is None:
            return None
        io = "INPUT" if side == "inputs" else "OUTPUT"
        return {s.name: (BL_TO_TYPE.get(s.socket_type, "UNKNOWN"), True, False)
                for s in ref.interface if s.in_out == io}
    ns = schema.nodes.get(node.type)
    if ns is None:
        return None
    table = {s.identifier: (s.type, s.enabled, s.multi_input) for s in ns.sockets(side, node.props)}
    # sockets that exist only in other variants: known but state unknown
    for ident in ns.all_socket_ids(side):
        table.setdefault(ident, ("UNKNOWN", True, False))
    return table


def _validate_zones(t: ir.Tree, nodes: dict, E, W):
    paired_by = defaultdict(list)
    for n in t.nodes:
        if n.type in zones.ZONE_PAIRS:
            want = zones.ZONE_PAIRS[n.type]
            out = nodes.get(n.paired_output)
            if out is None:
                E(n.id, f"zone input is not paired (paired_output={n.paired_output!r})")
            elif out.type != want:
                E(n.id, f"zone input paired with {out.type}, expected {want}")
            else:
                paired_by[out.id].append(n.id)
        elif n.paired_output:
            E(n.id, "paired_output is only valid on zone input nodes")
    for n in t.nodes:
        if n.type in zones.ZONE_PAIRS.values() and len(paired_by[n.id]) != 1:
            E(n.id, f"zone output must be paired with exactly one input (got {paired_by[n.id]})")
        if n.items:
            spec = zones.SPEC.get(n.type)
            if spec is None or spec["owner"] != "self":
                E(n.id, f"{n.type} cannot own items")
                continue
            allowed = set(spec["items_in"]) | set(spec["items_out"])
            # collections of the paired zone input node also live on the output node
            for in_type, out_type in zones.ZONE_PAIRS.items():
                if out_type == n.type:
                    allowed |= set(zones.SPEC[in_type]["items_in"]) | set(zones.SPEC[in_type]["items_out"])
            seen = set()
            for coll, its in n.items.items():
                if coll not in allowed:
                    E(n.id, f"unknown item collection {coll!r}; allowed: {sorted(allowed)}")
                for it in its:
                    if it.get("socket_type") not in zones.ITEM_TYPES:
                        E(n.id, f"item {it.get('name')!r}: bad socket_type {it.get('socket_type')!r}")
                    key = (coll if n.type == "NodeEvaluateClosure" else "", norm(it.get("name", "")))
                    if key in seen:
                        E(n.id, f"duplicate item name {it.get('name')!r}")
                    seen.add(key)

    # Evaluate Closure directly fed by a Closure Output: signatures should match
    for l in t.links:
        src, dst = nodes.get(l.from_[0]), nodes.get(l.to[0])
        if src is None or dst is None:
            continue
        if src.type == "NodeClosureOutput" and dst.type == "NodeEvaluateClosure":
            sig = lambda node, c: [(i["name"], i["socket_type"]) for i in node.items.get(c, [])]
            for c in ("input_items", "output_items"):
                if sig(src, c) != sig(dst, c):
                    W(dst.id, f"closure {c} {sig(dst, c)} differ from {src.id}: {sig(src, c)}")
        if src.type == "NodeCombineBundle" and dst.type == "NodeSeparateBundle":
            have = {i["name"]: i["socket_type"] for i in src.items.get("bundle_items", [])}
            for i in dst.items.get("bundle_items", []):
                if i["name"] not in have:
                    W(dst.id, f"bundle item {i['name']!r} is not in {src.id} (gives the default value); "
                              f"items there: {sorted(have)}")
                elif have[i["name"]] != i["socket_type"]:
                    W(dst.id, f"bundle item {i['name']!r} is {have[i['name']]} in {src.id}, read as {i['socket_type']}")


def _validate_tree(t: ir.Tree, trees, schema: Schema) -> list[Issue]:
    issues: list[Issue] = []
    W = lambda where, msg: issues.append(Issue("warning", f"{t.name}/{where}", msg))
    E = lambda where, msg: issues.append(Issue("error", f"{t.name}/{where}", msg))

    nodes: dict[str, ir.Node] = {}
    for n in t.nodes:
        if n.id in nodes:
            E(n.id, "duplicate node id")
        nodes[n.id] = n

    _validate_zones(t, nodes, E, W)

    ins: dict[str, dict] = {}
    outs: dict[str, dict] = {}
    for n in t.nodes:
        if n.type == "GeometryNodeGroup":
            if n.props.get("node_tree") not in trees:
                E(n.id, f"group references unknown tree {n.props.get('node_tree')!r}")
        elif n.type not in GROUP_IO:
            ns = schema.nodes.get(n.type)
            if ns is None:
                E(n.id, f"unknown node type {n.type!r}")
                continue
            for pid, v in n.props.items():
                p = ns.props.get(pid)
                if p is None:
                    E(n.id, f"unknown property {pid!r}")
                elif p["type"] == "ENUM" and not p.get("is_flag") and v not in p["items"]:
                    E(n.id, f"property {pid}={v!r} not in {p['items']}")
        for msg in zones.check_data(n.type, n.data or {}):
            E(n.id, msg)
        ins[n.id] = _socket_table(t, trees, schema, n, "inputs", issues, n.id) or {}
        outs[n.id] = _socket_table(t, trees, schema, n, "outputs", issues, n.id) or {}
        for k in n.inputs:
            if k not in ins[n.id]:
                E(n.id, f"constant for unknown input {k!r}; inputs: {sorted(ins[n.id])}")
            else:
                if not ins[n.id][k][1]:
                    W(n.id, f"constant given for disabled input {k!r}")
                bad = _constant_mismatch(ins[n.id][k][0], n.inputs[k])
                if bad:
                    E(n.id, f"input {k!r} ({ins[n.id][k][0]}): {bad}")

    incoming = defaultdict(list)
    edges = defaultdict(set)
    for l in t.links:
        (fn, fk), (tn, tk) = l.from_, l.to
        where = f"link {fn}.{fk} -> {tn}.{tk}"
        if fn not in nodes or tn not in nodes:
            E(where, "unknown node")
            continue
        src = outs[fn].get(fk)
        dst = ins[tn].get(tk)
        if src is None:
            E(where, f"{fn} has no output {fk!r}; outputs: {sorted(outs[fn])}")
            continue
        if dst is None:
            E(where, f"{tn} has no input {tk!r}; inputs: {sorted(ins[tn])}")
            continue
        if not src[1]:
            W(where, f"output {fk!r} is disabled with the current properties")
        if not dst[1]:
            W(where, f"input {tk!r} is disabled with the current properties")
        if not compatible(src[0], dst[0]):
            E(where, f"type mismatch {src[0]} -> {dst[0]} (set the node's data_type/input_type?)")
        incoming[(tn, tk)].append(l)
        edges[fn].add(tn)
        if tk in nodes[tn].inputs:
            W(where, f"input {tk!r} has both a link and a constant; the constant is ignored")

    for (tn, tk), ls in incoming.items():
        if len(ls) > 1 and not ins[tn][tk][2]:
            E(f"{tn}.{tk}", f"{len(ls)} links into a non multi-input socket")

    # cycle detection
    state = {}

    def visit(u, stack):
        state[u] = 1
        for v in edges[u]:
            if state.get(v) == 1:
                E(u, f"cycle: {' -> '.join(stack + [u, v])}")
            elif v not in state:
                visit(v, stack + [u])
        state[u] = 2

    for u in list(nodes):
        if u not in state:
            visit(u, [])

    if not any(s.in_out == "OUTPUT" for s in t.interface):
        W("interface", "tree has no outputs")
    return issues
