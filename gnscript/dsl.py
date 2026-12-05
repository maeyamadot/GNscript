"""Python DSL that records geometry node trees into the IR.

Example:
    from gnscript import Tree

    g = Tree("Wavy")
    geo = g.input("Geometry", "GEOMETRY")
    amp = g.input("Amplitude", "FLOAT", default=0.3)
    noise = g.noise_texture(vector=g.position() * 2, scale=3)
    out = g.set_position(geo, offset=g.combine_xyz(z=noise.fac - 0.5) * amp)
    g.output("Geometry", out)

Rules:
  * g.<alias>(...) adds a node. The alias is the node label in snake_case
    (set_position, noise_texture, math, ...); g.node("BlIdname", ...) also works.
  * Keyword args address node properties (operation="SINE", data_type="FLOAT_VECTOR")
    or input sockets by name / identifier (case and spaces are ignored).
  * Leading positional strings that are enum values set properties:
    g.math("SINE", x), g.compare("LESS_THAN", a, b).
  * Other positional args fill the enabled input sockets in order.
  * A value is either a socket (link) or a constant. Multi-input sockets
    (Join Geometry) accept a list of sockets.
  * node.<output> / node.out("Name") gives an output socket; a node used directly
    as a value means its first enabled output.
  * Sockets support + - * / ** % unary-, < > <= >=, & | ^ ~ (boolean).
"""
from __future__ import annotations

import itertools

from . import ir, zones
from .schema import NodeSchema, Schema, alias_of, load_schema, norm


class GNScriptError(Exception):
    pass


# user-facing interface type -> (bl socket idname, schema socket type)
INTERFACE_TYPES = {
    "GEOMETRY": ("NodeSocketGeometry", "GEOMETRY"),
    "FLOAT": ("NodeSocketFloat", "VALUE"),
    "INT": ("NodeSocketInt", "INT"),
    "BOOLEAN": ("NodeSocketBool", "BOOLEAN"),
    "VECTOR": ("NodeSocketVector", "VECTOR"),
    "COLOR": ("NodeSocketColor", "RGBA"),
    "STRING": ("NodeSocketString", "STRING"),
    "ROTATION": ("NodeSocketRotation", "ROTATION"),
    "MATRIX": ("NodeSocketMatrix", "MATRIX"),
    "MATERIAL": ("NodeSocketMaterial", "MATERIAL"),
    "OBJECT": ("NodeSocketObject", "OBJECT"),
    "COLLECTION": ("NodeSocketCollection", "COLLECTION"),
    "IMAGE": ("NodeSocketImage", "IMAGE"),
    "MENU": ("NodeSocketMenu", "MENU"),
    "BUNDLE": ("NodeSocketBundle", "BUNDLE"),
    "CLOSURE": ("NodeSocketClosure", "CLOSURE"),
}
SCHEMA_TO_INTERFACE = {v[1]: k for k, v in INTERFACE_TYPES.items()}

_TREES: list["Tree"] = []
_USED: dict[str, "Used | None"] = {}   # file -> its Used (None while it runs: a cycle)
_USING: list[str] = []                 # files being run by use(), innermost last
_ORIGIN: dict[str, str] = {}           # tree name -> file that made it (trees from use() only)


def reset():
    _TREES.clear()
    _USED.clear()
    _USING.clear()
    _ORIGIN.clear()


def document() -> ir.Document:
    return ir.Document([t.ir for t in _TREES])


def dependencies() -> list[str]:
    """Files read with use() since reset(), in the order they were first used."""
    return [p for p, u in _USED.items() if u is not None]


def origins() -> dict[str, str]:
    """{tree name: file} for the trees made by files read with use()."""
    return dict(_ORIGIN)


class Used:
    """The nodes of a script read with use().

    .main / .nodes  its main tree and its public trees (as in a library: `nodes`, else
                    `main`, else its last tree)
    .trees          {name: Tree} of every tree it made;  used["RBD Pack"] is the same
    .<name>         any other global of the script
    """

    def __init__(self, path: str, ns: dict, trees: list["Tree"]):
        self.path = path
        self.trees = {t.name: t for t in trees}
        for k, v in ns.items():
            if not k.startswith("__"):
                setattr(self, k, v)
        main = ns.get("main")
        self.main = main if isinstance(main, Tree) else None
        pub = ns.get("nodes")
        if isinstance(pub, Tree):
            pub = [pub]
        if not (isinstance(pub, (list, tuple)) and all(isinstance(t, Tree) for t in pub)):
            pub = [self.main or trees[-1]] if (self.main or trees) else []
        self.nodes = list(pub)

    def __getitem__(self, name: str) -> "Tree":
        if name not in self.trees:
            raise GNScriptError(f"{self.path}: no tree {name!r}; it makes {list(self.trees)}")
        return self.trees[name]

    def __repr__(self):
        return f"<Used {self.path}: {list(self.trees)}>"


def use(path: str) -> Used:
    """Run another gnscript script and get its trees, to use them as group nodes:

        pack = gnscript.use("pack.py")          # next to this script ("../lib/pack" works too)
        geo = g.group(pack.main, geometry=geo)

    The path is relative to the calling script; ".py" may be left out. A script is run once
    per build, however many scripts use it, and its trees are built with yours.
    """
    import inspect
    import os
    import runpy
    import sys

    caller = inspect.currentframe().f_back.f_globals.get("__file__")
    base = os.path.dirname(os.path.abspath(caller)) if caller else os.getcwd()
    full = os.path.normpath(os.path.join(base, os.path.expanduser(path)))
    if not os.path.isfile(full) and os.path.isfile(full + ".py"):
        full += ".py"
    if not os.path.isfile(full):
        raise GNScriptError(f"use({path!r}): no such script: {full}")
    key = os.path.normcase(full)
    if key in _USED:
        if _USED[key] is None:
            chain = " -> ".join(os.path.basename(p) for p in _USING + [full])
            raise GNScriptError(f"use({path!r}): scripts use each other ({chain})")
        return _USED[key]
    _USED[key] = None
    _USING.append(full)
    first = len(_TREES)
    d = os.path.dirname(full)
    sys.path.insert(0, d)  # helper modules next to that script, as for the main one
    try:
        ns = runpy.run_path(full, run_name="__gnscript_use__")
    except BaseException:
        del _USED[key]
        raise
    finally:
        _USING.pop()
        try:
            sys.path.remove(d)
        except ValueError:
            pass
    trees = [t for t in _TREES[first:] if _ORIGIN.get(t.name) == full]
    u = _USED[key] = Used(full, ns, trees)
    return u


# ---------------------------------------------------------------------------
# sockets and arithmetic
# ---------------------------------------------------------------------------

VEC_TYPES = {"VECTOR", "RGBA"}


class Typed:
    """A value with an explicit socket type, for zone items / closure signatures.

    typed("INT", 0), typed("GEOMETRY"), typed("COLOR", (1, 0, 0, 1))
    """

    def __init__(self, type_: str, value=None):
        self.type = norm_item_type(type_)
        self.value = value

    def __repr__(self):
        return f"typed({self.type!r}, {self.value!r})"


def typed(type_: str, value=None) -> Typed:
    return Typed(type_, value)


def norm_item_type(t: str) -> str:
    u = t.upper()
    u = {"COLOR": "RGBA", "VALUE": "FLOAT", "BOOL": "BOOLEAN"}.get(u, u)
    if u not in zones.ITEM_TYPES:
        raise GNScriptError(f"unknown item type {t!r}; use one of {zones.ITEM_TYPES}")
    return u


def _item_type(v) -> str:
    if isinstance(v, Typed):
        return v.type
    t = _type_of(v)
    if t == "UNKNOWN":
        raise GNScriptError(f"cannot infer item type of {v!r}; wrap it with typed('TYPE', value)")
    return zones.SCHEMA_TO_ITEM.get(t, t)


def _item_name(key: str) -> str:
    """'geometry' -> 'Geometry', 'point_count' -> 'Point Count'; keys with capitals are kept."""
    return " ".join(w.capitalize() for w in key.split("_")) if key == key.lower() else key


def _type_of(v) -> str:
    if isinstance(v, Typed):
        return zones.item_schema_type(v.type)
    if isinstance(v, str):
        return "STRING"
    if isinstance(v, (Socket, NodeRef)):
        return v._sock().type
    if isinstance(v, bool):
        return "BOOLEAN"
    if isinstance(v, int):
        return "INT"
    if isinstance(v, float):
        return "VALUE"
    if isinstance(v, (tuple, list)) and len(v) == 3:
        return "VECTOR"
    return "UNKNOWN"


def _comparable(v) -> bool:
    """A value == / != on a socket compares in the tree: sockets, numbers, strings, 3-vectors."""
    return isinstance(v, (Socket, NodeRef, bool, int, float, str)) or (isinstance(v, (tuple, list)) and len(v) == 3)


# Compare data types for == / != by the operands' socket types (what Blender 5.2.2 accepts; the schema
# lists more). BOOLEAN == BOOLEAN is Boolean Math (XNOR / XOR).
_EQ_TYPES = {"VALUE": "FLOAT", "FLOAT": "FLOAT", "INT": "INT", "BOOLEAN": "BOOLEAN", "VECTOR": "VECTOR",
             "RGBA": "RGBA", "STRING": "STRING", "OBJECT": "OBJECT", "COLLECTION": "COLLECTION",
             "MATERIAL": "MATERIAL", "IMAGE": "IMAGE"}


class _Arith:
    """Operator overloading shared by Socket and NodeRef."""

    def _sock(self) -> "Socket":
        raise NotImplementedError

    def _tree(self) -> "Tree":
        return self._sock().tree

    def _bin(self, other, op, rev=False):
        a, b = (other, self) if rev else (self, other)
        return self._tree()._binop(a, b, op)

    __add__ = lambda s, o: s._bin(o, "ADD")
    __radd__ = lambda s, o: s._bin(o, "ADD", True)
    __sub__ = lambda s, o: s._bin(o, "SUBTRACT")
    __rsub__ = lambda s, o: s._bin(o, "SUBTRACT", True)
    __mul__ = lambda s, o: s._bin(o, "MULTIPLY")
    __rmul__ = lambda s, o: s._bin(o, "MULTIPLY", True)
    __truediv__ = lambda s, o: s._bin(o, "DIVIDE")
    __rtruediv__ = lambda s, o: s._bin(o, "DIVIDE", True)
    __pow__ = lambda s, o: s._bin(o, "POWER")
    __rpow__ = lambda s, o: s._bin(o, "POWER", True)
    __mod__ = lambda s, o: s._bin(o, "FLOORED_MODULO")
    __rmod__ = lambda s, o: s._bin(o, "FLOORED_MODULO", True)
    __lt__ = lambda s, o: s._bin(o, "LESS_THAN")
    __le__ = lambda s, o: s._bin(o, "LESS_EQUAL")
    __gt__ = lambda s, o: s._bin(o, "GREATER_THAN")
    __ge__ = lambda s, o: s._bin(o, "GREATER_EQUAL")
    __and__ = lambda s, o: s._bin(o, "AND")
    __rand__ = lambda s, o: s._bin(o, "AND", True)
    __or__ = lambda s, o: s._bin(o, "OR")
    __ror__ = lambda s, o: s._bin(o, "OR", True)
    __xor__ = lambda s, o: s._bin(o, "XOR")
    __rxor__ = lambda s, o: s._bin(o, "XOR", True)

    def __neg__(self):
        return self._bin(-1.0, "MULTIPLY")

    def __invert__(self):
        return self._tree().node("FunctionNodeBooleanMath", self, operation="NOT")

    # == / != build a Compare node too (a socket would otherwise compare as a Python object and give a
    # constant False / True). None and other objects keep Python's meaning.
    def __eq__(self, other):
        return self._bin(other, "EQUAL") if _comparable(other) else NotImplemented

    def __ne__(self, other):
        return self._bin(other, "NOT_EQUAL") if _comparable(other) else NotImplemented

    def __bool__(self):
        raise GNScriptError("a socket has no truth value while the script runs (it is a node's output): "
                            "use g.switch(...) for a choice in the tree, `is None` to test for a socket")

    __hash__ = object.__hash__  # identity: sockets stay usable as dict / set keys


class Socket(_Arith):
    def __init__(self, tree: "Tree", node_id: str, key: str, type: str, name: str | None = None):
        self.tree, self.node_id, self.key, self.type = tree, node_id, key, type
        self.name = name or key

    def _sock(self):
        return self

    def __repr__(self):
        return f"<Socket {self.node_id}.{self.key}: {self.type}>"


class NodeRef(_Arith):
    def __init__(self, tree: "Tree", node: ir.Node, schema: NodeSchema | None,
                 outputs: list[tuple[str, str, str, bool]]):
        # outputs: (key, name, type, enabled)
        object.__setattr__(self, "_t", tree)
        object.__setattr__(self, "_node", node)
        object.__setattr__(self, "_schema", schema)
        object.__setattr__(self, "_outs", outputs)

    @property
    def id(self):
        return self._node.id

    def _sock(self) -> Socket:
        for key, name, typ, enabled in self._outs:
            if enabled:
                return Socket(self._t, self._node.id, key, typ, name)
        raise GNScriptError(f"node {self._node.id} ({self._node.type}) has no enabled output")

    def out(self, key: str) -> Socket:
        nk = norm(key)
        cands = [o for o in self._outs if o[0] == key]
        cands = cands or [o for o in self._outs if o[3] and (norm(o[0]) == nk or norm(o[1]) == nk)]
        cands = cands or [o for o in self._outs if norm(o[0]) == nk or norm(o[1]) == nk]
        if not cands:
            avail = ", ".join(f"{n}({'' if e else 'disabled '}{t})" for _, n, t, e in self._outs)
            raise GNScriptError(f"{self._node.id} ({self._node.type}) has no output {key!r}. Outputs: {avail}")
        k, n, t, _ = cands[0]
        return Socket(self._t, self._node.id, k, t, n)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self.out(name)

    def __getitem__(self, key):
        return self.out(key)

    def __iter__(self):
        """Unpack enabled outputs: x, y, z = g.separate_xyz(v)."""
        return iter([Socket(self._t, self._node.id, k, t, n) for k, n, t, e in self._outs if e])

    def __repr__(self):
        return f"<Node {self._node.id} {self._node.type}>"


# ---------------------------------------------------------------------------
# zones
# ---------------------------------------------------------------------------

class Zone:
    """A zone being built. Use as a context manager:

        with g.repeat(5, geometry=mesh) as loop:
            loop.set(geometry=g.subdivide_mesh(loop.geometry))
        out = loop.result.geometry

    Inside the block, zone.<name> reads the zone input node's outputs
    (items and fixed sockets such as iteration / delta_time / index / element).
    zone.set(...) feeds the zone output node. zone.result is the output node.
    Repeat / simulation items that are never set are passed through unchanged.
    """

    def __init__(self, tree: "Tree", kind: str, zin: ir.Node, zout: ir.Node):
        object.__setattr__(self, "_t", tree)
        object.__setattr__(self, "_kind", kind)
        object.__setattr__(self, "_in", zin)
        object.__setattr__(self, "_out", zout)
        object.__setattr__(self, "_set_keys", set())
        object.__setattr__(self, "_closed", False)

    # -- items -------------------------------------------------------------------
    def _add_item(self, coll: str, key: str, value) -> str:
        name = _item_name(key)
        taken = {norm(it["name"]) for c in self._out.items.values() for it in c}
        fixed = {norm(n) for n in zones.fixed_names(self._in.type) | zones.fixed_names(self._out.type)}
        if norm(name) in taken:
            raise GNScriptError(f"{self._kind}: duplicate item {name!r}")
        if norm(name) in fixed:
            raise GNScriptError(f"{self._kind}: item name {name!r} clashes with a built-in socket "
                                f"({', '.join(sorted(zones.fixed_names(self._in.type) | zones.fixed_names(self._out.type)))}); "
                                f"pick another name")
        self._out.items.setdefault(coll, []).append({"name": name, "socket_type": _item_type(value)})
        return name

    def _table(self, node: ir.Node, side: int):
        return zones.socket_table(node, self._out.items)[side]

    @staticmethod
    def _lookup(table, key):
        nk = norm(key)
        return next(((k, t) for k, t in table if k == key), None) or \
            next(((k, t) for k, t in table if norm(k) == nk), None)

    # -- reading inside the zone ---------------------------------------------------
    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]

    def __getitem__(self, key) -> Socket:
        hit = self._lookup(self._table(self._in, 1), key)
        if hit is None:
            avail = [k for k, _ in self._table(self._in, 1)]
            raise GNScriptError(f"{self._kind} zone has no {key!r} inside; available: {avail}")
        return Socket(self._t, self._in.id, hit[0], hit[1])

    # -- writing the zone output ---------------------------------------------------
    def set(self, **values):
        """Feed the zone output node: items and fixed inputs (e.g. skip= for simulations)."""
        for k, v in values.items():
            hit = self._lookup(self._table(self._out, 0), k)
            if hit is None and self._kind == "closure":
                self._add_item("output_items", k, v)
                hit = self._lookup(self._table(self._out, 0), k)
            if hit is None:
                avail = [k for k, _ in self._table(self._out, 0)]
                raise GNScriptError(f"{self._kind}: cannot set {k!r}; zone outputs: {avail}")
            self._t._set_input(self._out, hit[0], v, multi=False)
            self._set_keys.add(hit[0])
        return self

    def main(self, **values):
        """For Each: per-element values stored on the iterated domain (main_items)."""
        return self._add_and_set("main_items", values)

    def generate(self, **values):
        """For Each: geometry (and attributes) generated per element, joined (generation_items)."""
        return self._add_and_set("generation_items", values)

    def _add_and_set(self, coll, values):
        if self._kind != "for_each_element":
            raise GNScriptError(f"{coll} only exists on for_each_element zones")
        for k, v in values.items():
            name = self._add_item(coll, k, v)
            self._t._set_input(self._out, name, v, multi=False)
            self._set_keys.add(name)
        return self

    # -- result ----------------------------------------------------------------------
    @property
    def result(self) -> NodeRef:
        outs = [(k, k, t, True) for k, t in self._table(self._out, 1)]
        return NodeRef(self._t, self._out, None, outs)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            return False
        if self._kind in ("repeat", "simulation"):
            coll = "repeat_items" if self._kind == "repeat" else "state_items"
            for it in self._out.items.get(coll, []):
                if it["name"] not in self._set_keys:
                    self._t.ir.links.append(ir.Link((self._in.id, it["name"]), (self._out.id, it["name"])))
        object.__setattr__(self, "_closed", True)
        return False


# ---------------------------------------------------------------------------
# tree builder
# ---------------------------------------------------------------------------

class Tree:
    def __init__(self, name: str, schema: Schema | None = None):
        self.schema = schema or load_schema()
        self.ir = ir.Tree(name)
        self._ids = itertools.count(1)
        self._gin: ir.Node | None = None
        self._gout: ir.Node | None = None
        _TREES.append(self)
        if _USING:
            _ORIGIN[name] = _USING[-1]

    @property
    def name(self):
        return self.ir.name

    # -- interface -------------------------------------------------------------
    def _iface_type(self, type_: str) -> tuple[str, str]:
        t = type_.upper()
        if t not in INTERFACE_TYPES:
            raise GNScriptError(f"unknown interface socket type {type_!r}; use one of {list(INTERFACE_TYPES)}")
        return INTERFACE_TYPES[t]

    def input(self, name: str, type: str = "GEOMETRY", default=None, min=None, max=None,
              description: str = "") -> Socket:
        bl, st = self._iface_type(type)
        if any(s.in_out == "INPUT" and s.name == name for s in self.ir.interface):
            raise GNScriptError(f"duplicate group input {name!r}")
        if isinstance(default, tuple):
            default = list(default)
        self.ir.interface.append(ir.InterfaceSocket("INPUT", name, bl, default, min, max, description))
        if self._gin is None:
            self._gin = ir.Node("group_input", "NodeGroupInput")
            self.ir.nodes.insert(0, self._gin)
        return Socket(self, "group_input", name, st, name)

    def output(self, name: str, value, type: str | None = None, description: str = "") -> None:
        if type is None:
            vt = _type_of(value)
            type = SCHEMA_TO_INTERFACE.get(vt)
            if type is None:
                raise GNScriptError(f"cannot infer interface type of output {name!r} from {value!r}; pass type=")
        bl, _ = self._iface_type(type)
        self.ir.interface.append(ir.InterfaceSocket("OUTPUT", name, bl, description=description))
        if self._gout is None:
            self._gout = ir.Node("group_output", "NodeGroupOutput")
            self.ir.nodes.append(self._gout)
        self._connect(value, "group_output", name, multi=False)

    # -- nodes -----------------------------------------------------------------
    def __getattr__(self, alias):
        if alias.startswith("_"):
            raise AttributeError(alias)
        try:
            ns = self.schema.get(alias)
        except KeyError:
            import difflib
            hits = difflib.get_close_matches(alias, list(self.schema.by_alias), n=5, cutoff=0.6)
            hits += [n.alias for n in self.schema.search(alias.replace("_", " ")) if n.alias not in hits][:5]
            raise GNScriptError(f"unknown node {alias!r}" + (f"; did you mean: {', '.join(hits)}" if hits else ""))
        return lambda *a, **kw: self.node(ns.bl_idname, *a, **kw)

    def node(self, type_: str, *args, **kwargs) -> NodeRef:
        ns = self.schema.get(type_)
        if zones.is_dynamic(ns.bl_idname):
            raise GNScriptError(f"{ns.alias} is a zone/dynamic node: use g.repeat(), g.simulation(), "
                                f"g.for_each_element(), g.closure(), g.evaluate_closure(), g.capture_attribute(), "
                                f"g.menu_switch(), g.index_switch(), g.combine_bundle() or g.separate_bundle()")
        return self._add(ns, args, kwargs)

    # -- zones ------------------------------------------------------------------------
    def _zone(self, kind: str, in_type: str, out_type: str) -> Zone:
        n = next(self._ids)
        zout = ir.Node(f"{kind}_output_{n}", out_type)
        zin = ir.Node(f"{kind}_input_{n}", in_type, paired_output=zout.id)
        self.ir.nodes += [zin, zout]
        return Zone(self, kind, zin, zout)

    def repeat(self, iterations=1, **items) -> Zone:
        """Repeat zone. Items (kwargs) are loop state with initial values.

            with g.repeat(4, geometry=mesh, offset=0.0) as loop:
                loop.set(geometry=..., offset=loop.offset + 1)   # loop.iteration is available
            loop.result.geometry
        """
        z = self._zone("repeat", "GeometryNodeRepeatInput", "GeometryNodeRepeatOutput")
        self._set_input(z._in, "Iterations", iterations, multi=False)
        for k, v in items.items():
            name = z._add_item("repeat_items", k, v)
            self._set_input(z._in, name, v, multi=False)
        return z

    def simulation(self, **items) -> Zone:
        """Simulation zone. Items are the simulation state with initial values.

            with g.simulation(geometry=points) as sim:
                sim.set(geometry=g.set_position(sim.geometry, offset=v * sim.delta_time))
        """
        z = self._zone("simulation", "GeometryNodeSimulationInput", "GeometryNodeSimulationOutput")
        for k, v in items.items():
            name = z._add_item("state_items", k, v)
            self._set_input(z._in, name, v, multi=False)
        return z

    def for_each_element(self, geometry, domain: str = "POINT", selection=None, **inputs) -> Zone:
        """For Each Geometry Element zone.

            with g.for_each_element(points, domain="POINT", size=radius_field) as fe:
                # fe.index, fe.element, fe.size
                fe.generate(instances=g.cube(size=fe.size))   # joined generated geometry
                fe.main(offset=...)                           # stored on the iterated domain
            fe.result.geometry, fe.result.instances
        """
        z = self._zone("for_each_element", "GeometryNodeForeachGeometryElementInput",
                       "GeometryNodeForeachGeometryElementOutput")
        domains = self.schema.nodes["GeometryNodeForeachGeometryElementOutput"].props["domain"]["items"]
        if domain not in domains:
            raise GNScriptError(f"for_each_element domain {domain!r} not in {domains}")
        z._out.props["domain"] = domain
        self._set_input(z._in, "Geometry", geometry, multi=False)
        if selection is not None:
            self._set_input(z._in, "Selection", selection, multi=False)
        for k, v in inputs.items():
            name = z._add_item("input_items", k, v)
            self._set_input(z._in, name, v, multi=False)
        return z

    def closure(self, inputs: dict | None = None, outputs: dict | None = None) -> Zone:
        """Closure zone. inputs/outputs map name -> type ("FLOAT", "GEOMETRY", ...).

            with g.closure(inputs={"x": "FLOAT"}, outputs={"y": "FLOAT"}) as c:
                c.set(y=c.x * 2)
            fn = c.result.closure
            r = g.evaluate_closure(fn, outputs={"y": "FLOAT"}, x=3.0)   # r.y
        Outputs not declared are added on c.set() with inferred types.
        """
        z = self._zone("closure", "NodeClosureInput", "NodeClosureOutput")
        for k, t in (inputs or {}).items():
            z._add_item("input_items", k, t if isinstance(t, Typed) else Typed(t))
        for k, t in (outputs or {}).items():
            z._add_item("output_items", k, t if isinstance(t, Typed) else Typed(t))
        return z

    def capture_attribute(self, geometry, domain: str = "POINT", selection=None, **values) -> NodeRef:
        """Capture Attribute: evaluate fields on `geometry` now, keep them as anonymous attributes.

            cap = g.capture_attribute(geo, next_position=p, next_velocity=v)
            moved = g.set_position(cap.geometry, position=cap.next_position)
        No named attribute (and no clean-up) needed; the results follow the geometry.
        """
        ns = self.schema.nodes["GeometryNodeCaptureAttribute"]
        domains = ns.props["domain"]["items"]
        if domain not in domains:
            raise GNScriptError(f"capture_attribute domain {domain!r} not in {domains}")
        if not values:
            raise GNScriptError("capture_attribute: give at least one field, e.g. value=g.position()")
        node = ir.Node(self._new_id("capture_attribute"), "GeometryNodeCaptureAttribute", props={"domain": domain})
        self.ir.nodes.append(node)
        fixed = {norm(k) for k in zones.fixed_names(node.type)}
        items = []
        for k, v in values.items():
            name = _item_name(k)
            if norm(name) in fixed or any(norm(i["name"]) == norm(name) for i in items):
                raise GNScriptError(f"capture_attribute: bad or duplicate item name {name!r}")
            items.append({"name": name, "socket_type": _item_type(v)})
        node.items["capture_items"] = items
        self._set_input(node, "Geometry", geometry, multi=False)
        if selection is not None:
            self._set_input(node, "Selection", selection, multi=False)
        for k, v in values.items():
            self._set_input(node, _item_name(k), v, multi=False)
        outs = [(k, k, t, True) for k, t in zones.socket_table(node, node.items)[1]]
        return NodeRef(self, node, None, outs)

    def menu_switch(self, menu, data_type: str | None = None, **cases) -> NodeRef:
        """Menu Switch. Each keyword is a menu item (name as written) with its value.

            kind = g.menu_switch(g.input("Type", "MENU", default="Emit"), Emit=a, Volume=b)
            kind.output        # value of the selected item
            kind.emit          # True when "Emit" is selected
        A MENU group input linked to `menu` gets these items in the modifier panel.
        data_type is inferred from the values (FLOAT, INT, VECTOR, GEOMETRY, ...).
        """
        if not cases:
            raise GNScriptError("menu_switch: give at least one item, e.g. Emit=a, Volume=b")
        if data_type is None:
            linked = [v for v in cases.values() if isinstance(v, (Socket, NodeRef, Typed))]
            data_type = _item_type((linked or list(cases.values()))[0])
        data_type = norm_item_type(data_type)
        allowed = self.schema.nodes["GeometryNodeMenuSwitch"].props["data_type"]["items"]
        if data_type not in allowed:
            raise GNScriptError(f"menu_switch: data_type {data_type!r} not in {allowed}")
        node = ir.Node(self._new_id("menu_switch"), "GeometryNodeMenuSwitch", props={"data_type": data_type})
        self.ir.nodes.append(node)
        names = []
        for k in cases:
            if norm(k) in ("menu", "output") or any(norm(k) == norm(n) for n in names):
                raise GNScriptError(f"menu_switch: bad or duplicate item name {k!r}")
            names.append(k)
        node.items["enum_items"] = [{"name": n, "socket_type": data_type} for n in names]
        self._set_input(node, "Menu", menu, multi=False)
        for k, v in cases.items():
            self._set_input(node, k, v, multi=False)
        outs = [(k, k, t, True) for k, t in zones.socket_table(node, node.items)[1]]
        return NodeRef(self, node, None, outs)

    def index_switch(self, index, *values, data_type: str | None = None) -> NodeRef:
        """Index Switch: output = values[index].

            col = g.index_switch(i, (1, 0, 0, 1), (0, 1, 0, 1), (0, 0, 1, 1))   # col.output
        data_type is inferred from the values (FLOAT, INT, VECTOR, RGBA, GEOMETRY, ...).
        """
        if not values:
            raise GNScriptError("index_switch: give at least one value, e.g. g.index_switch(i, a, b)")
        if data_type is None:
            linked = [v for v in values if isinstance(v, (Socket, NodeRef, Typed))]
            data_type = _item_type((linked or list(values))[0])
        data_type = norm_item_type(data_type)
        allowed = self.schema.nodes["GeometryNodeIndexSwitch"].props["data_type"]["items"]
        if data_type not in allowed:
            raise GNScriptError(f"index_switch: data_type {data_type!r} not in {allowed}")
        node = ir.Node(self._new_id("index_switch"), "GeometryNodeIndexSwitch", props={"data_type": data_type})
        self.ir.nodes.append(node)
        node.items["index_switch_items"] = [{"name": str(i), "socket_type": data_type} for i in range(len(values))]
        self._set_input(node, "Index", index, multi=False)
        for i, v in enumerate(values):
            self._set_input(node, str(i), v, multi=False)
        outs = [(k, k, t, True) for k, t in zones.socket_table(node, node.items)[1]]
        return NodeRef(self, node, None, outs)

    def combine_bundle(self, items: dict | None = None, **values) -> NodeRef:
        """Combine Bundle: named values packed into one BUNDLE socket.

            b = g.combine_bundle(mass=1.0, geometry=geo, velocity=typed("VECTOR"))   # b.bundle
            b = g.combine_bundle({"Point Count": 3})                                 # any name
        Item names are kept exactly as written: they are the keys that Separate Bundle and
        Get Bundle Item (path=) look up. Types are inferred from the values (typed() to force).
        """
        values = {**(items or {}), **values}
        node = ir.Node(self._new_id("combine_bundle"), "NodeCombineBundle")
        self.ir.nodes.append(node)
        node.items["bundle_items"] = self._bundle_items("combine_bundle", {k: _item_type(v) for k, v in values.items()})
        for k, v in values.items():
            self._set_input(node, k, v, multi=False)
        outs = [(k, k, t, True) for k, t in zones.socket_table(node, node.items)[1]]
        return NodeRef(self, node, None, outs)

    def separate_bundle(self, bundle, items: dict | None = None, **types) -> NodeRef:
        """Separate Bundle: pick named values out of a bundle. Keywords map item name -> type.

            s = g.separate_bundle(b, mass="FLOAT", geometry="GEOMETRY")   # s.mass, s.geometry
            s = g.separate_bundle(b)    # b straight from g.combine_bundle(): same items
        Items missing from the bundle give the type's default value.
        """
        types = {**(items or {}), **types}
        if not types:
            src = bundle._sock() if isinstance(bundle, (Socket, NodeRef)) else None
            node = self.ir.node(src.node_id) if src is not None and src.tree is self else None
            if node is None or node.type != "NodeCombineBundle":
                raise GNScriptError("separate_bundle: give the items, e.g. g.separate_bundle(b, mass='FLOAT') "
                                    "(they are inferred only from a combine_bundle in the same tree)")
            sig = {it["name"]: it["socket_type"] for it in node.items.get("bundle_items", [])}
        else:
            sig = {k: norm_item_type(t.type if isinstance(t, Typed) else t) for k, t in types.items()}
        node = ir.Node(self._new_id("separate_bundle"), "NodeSeparateBundle")
        self.ir.nodes.append(node)
        node.items["bundle_items"] = self._bundle_items("separate_bundle", sig)
        self._set_input(node, "Bundle", bundle, multi=False)
        outs = [(k, k, t, True) for k, t in zones.socket_table(node, node.items)[1]]
        return NodeRef(self, node, None, outs)

    @staticmethod
    def _bundle_items(what: str, sig: dict[str, str]) -> list[dict]:
        if not sig:
            raise GNScriptError(f"{what}: give at least one item, e.g. mass=1.0")
        seen = {}
        for name in sig:
            if not name or "/" in name:
                raise GNScriptError(f"{what}: bad item name {name!r} (nested paths are for get/store_bundle_item)")
            if norm(name) in seen:
                raise GNScriptError(f"{what}: item names {seen[norm(name)]!r} and {name!r} are too alike")
            seen[norm(name)] = name
        return [{"name": n, "socket_type": t} for n, t in sig.items()]

    def evaluate_closure(self, closure, outputs: dict, **inputs) -> NodeRef:
        """Evaluate Closure. The signature (item names and types) must match the closure."""
        node = ir.Node(self._new_id("evaluate_closure"), "NodeEvaluateClosure")
        self.ir.nodes.append(node)
        node.items["input_items"] = [{"name": _item_name(k), "socket_type": _item_type(v)} for k, v in inputs.items()]
        node.items["output_items"] = [{"name": _item_name(k), "socket_type": norm_item_type(t.type if isinstance(t, Typed) else t)}
                                      for k, t in outputs.items()]
        self._set_input(node, "Closure", closure, multi=False)
        for k, v in inputs.items():
            self._set_input(node, _item_name(k), v, multi=False)
        outs = [(k, k, t, True) for k, t in zones.socket_table(node, node.items)[1]]
        return NodeRef(self, node, None, outs)

    def group(self, other: "Tree", *args, label: str = "", **kwargs) -> NodeRef:
        """Instance another Tree as a node group."""
        node = ir.Node(self._new_id(alias_of(other.name)), "GeometryNodeGroup",
                       props={"node_tree": other.name}, label=label)
        self.ir.nodes.append(node)
        ins = [s for s in other.ir.interface if s.in_out == "INPUT"]
        given = {}
        for i, v in enumerate(args):
            if i >= len(ins):
                raise GNScriptError(f"too many positional args for group {other.name!r}")
            given[ins[i].name] = v
        for k, v in kwargs.items():
            s = next((s for s in ins if s.name == k or norm(s.name) == norm(k)), None)
            if s is None:
                raise GNScriptError(f"group {other.name!r} has no input {k!r}; inputs: {[s.name for s in ins]}")
            given[s.name] = v
        for k, v in given.items():
            self._set_input(node, k, v, multi=False)
        bl_to_type = {bl: st for bl, st in INTERFACE_TYPES.values()}
        outs = [(s.name, s.name, bl_to_type.get(s.socket_type, "UNKNOWN"), True)
                for s in other.ir.interface if s.in_out == "OUTPUT"]
        return NodeRef(self, node, None, outs)

    def _new_id(self, base: str) -> str:
        return f"{base}_{next(self._ids)}"

    def _add(self, ns: NodeSchema, args, kwargs) -> NodeRef:
        label = kwargs.pop("label", "")
        props = dict(kwargs.pop("props", {}) or {})
        args = list(args)
        data = self._node_data(ns, kwargs)

        # positional enum values (anywhere, e.g. store_named_attribute(geo, "INT", ...)) -> properties
        enum_props = [p for p in ns.props.values() if p["type"] == "ENUM"]
        rest = []
        for a in args:
            hit = isinstance(a, str) and next(
                (p for p in enum_props if a in p["items"] and p["identifier"] not in props), None)
            if hit:
                props[hit["identifier"]] = a
            else:
                rest.append(a)
        args = rest

        sock_kw = {}
        for k, v in kwargs.items():
            pid = ns.is_prop(k, v)
            if pid:
                props[pid] = v
            else:
                sock_kw[k] = v

        for pid, v in props.items():
            p = ns.props.get(pid)
            if p is None:
                raise GNScriptError(f"{ns.alias}: unknown property {pid!r}\n{ns.summary()}")
            if p["type"] == "ENUM" and not p.get("is_flag") and v not in p["items"]:
                raise GNScriptError(f"{ns.alias}.{pid}: {v!r} is not one of {p['items']}")

        given = self._map_inputs(ns, props, sock_kw, args)
        if self._infer_types(ns, props, given):
            given = self._map_inputs(ns, props, sock_kw, args)

        node = ir.Node(self._new_id(ns.alias), ns.bl_idname, props=props, label=label, data=data)
        self.ir.nodes.append(node)

        for ident, (s, v) in given.items():
            self._set_input(node, ident, v, multi=s.multi_input)

        outs = [(s.identifier, s.name, s.type, s.enabled) for s in ns.outputs(props) if s.type != "CUSTOM"]
        return NodeRef(self, node, ns, outs)

    @staticmethod
    def _node_data(ns: NodeSchema, kwargs: dict) -> dict:
        """Pop Color Ramp / curve keywords from kwargs into IR node data.

            g.color_ramp(fac, stops=[(0, (0, 0, 1)), (1, (1, 0, 0))], interpolation="EASE")
            g.float_curve(value, points=[(0, 0), (0.5, 0.8), (1, 1)])       # (x, y[, "VECTOR"])
            g.rgb_curves(color, c=[...], r=[...], g=[...], b=[...])          # channels left out: identity
            g.vector_curves(vec, x=[...], y=[...], z=[...])
        clip: [min_x, min_y, max_x, max_y], False for none; default covers the points.
        """
        t = ns.bl_idname
        if t == "ShaderNodeValToRGB":
            d = {k: kwargs.pop(k) for k in list(kwargs) if k in zones.RAMP_ENUMS}
            stops = kwargs.pop("stops", None)
            if stops is None and not d:
                return {}
            if stops is None:
                stops = [(0.0, (0, 0, 0, 1)), (1.0, (1, 1, 1, 1))]
            try:
                d["elements"] = [[float(p), [float(x) for x in c] + [1.0] * (4 - len(c))]
                                 for p, c in sorted(stops, key=lambda e: e[0])]
            except (TypeError, ValueError):
                raise GNScriptError(f"color_ramp stops {stops!r}: want [(position, (r, g, b[, a])), ...]")
            data = {"color_ramp": d}
        elif t in zones.CURVES:
            names, default_clip = zones.CURVES[t]
            keys = {"value": "points"} if t == "ShaderNodeFloatCurve" else {n: n for n in names}
            given = {n: kwargs.pop(k) for n, k in keys.items() if k in kwargs}
            clip = kwargs.pop("clip", None)
            if not given and clip is None:
                return {}
            x0, y0, x1, y1 = default_clip
            try:
                curves = [sorted([[float(p[0]), float(p[1])] + list(p[2:]) for p in given[n]], key=lambda p: p[0])
                          if n in given else [[x0, y0], [x1, y1]] for n in names]
            except (TypeError, ValueError, IndexError):
                raise GNScriptError(f"{ns.alias}: curve points want [(x, y), ...] or (x, y, handle)")
            if clip is None:  # default clip, grown to the points
                xs = [p[0] for c in curves for p in c] + [x0, x1]
                ys = [p[1] for c in curves for p in c] + [y0, y1]
                clip = [min(xs), min(ys), max(xs), max(ys)]
            data = {"mapping": {"curves": curves, "clip": None if clip is False else list(clip)}}
        else:
            return {}
        errs = zones.check_data(t, data)
        if errs:
            raise GNScriptError(f"{ns.alias}: " + "; ".join(errs))
        return data

    @staticmethod
    def _map_inputs(ns: NodeSchema, props, sock_kw, args) -> dict[str, tuple]:
        given: dict[str, tuple] = {}
        for k, v in sock_kw.items():
            s = ns.resolve_socket("inputs", k, props)
            if s is None:
                raise GNScriptError(f"{ns.alias}: no input socket {k!r}\n{ns.summary(props)}")
            if s.identifier in given:
                raise GNScriptError(f"{ns.alias}: input {s.name!r} given twice")
            given[s.identifier] = (s, v)
        free = [s for s in ns.inputs(props) if s.enabled and s.type != "CUSTOM" and s.identifier not in given]
        if len(args) > len(free):
            raise GNScriptError(f"{ns.alias}: too many positional args ({len(args)}); "
                                f"free inputs: {[s.name for s in free]}\n{ns.summary(props)}")
        for s, v in zip(free, args):
            given[s.identifier] = (s, v)
        return given

    TYPE_PROPS = ("input_type", "data_type", "socket_type")   # socket_type: Store Bundle Item, list nodes

    @classmethod
    def _infer_types(cls, ns: NodeSchema, props: dict, given: dict) -> bool:
        """Pick input_type / data_type from the linked socket types when not given.

        Uses the schema variants: choose the first enum value under which the
        linked input socket has exactly the source socket's type.
        """
        changed = False
        for pid in cls.TYPE_PROPS:
            p = ns.props.get(pid)
            if p is None or p["type"] != "ENUM" or pid in props or pid not in ns.variants:
                continue
            # sockets whose type depends on this property
            poly = {x["identifier"] for var in ns.variants[pid].values() for x in var["inputs"]
                    if x["type"] != next((d.type for d in ns.inputs() if d.identifier == x["identifier"]), None)}
            for ident, (s, v) in given.items():
                if ident not in poly or not isinstance(v, (Socket, NodeRef)):
                    continue
                src = _type_of(v)
                if src == s.type:
                    break  # already matches the default
                for item in p["items"]:
                    st = next((x for x in ns.inputs({pid: item}) if x.identifier == ident), None)
                    if st is not None and st.type == src and st.enabled:
                        props[pid] = item
                        changed = True
                        break
                if pid in props:
                    break
        return changed

    # -- linking ---------------------------------------------------------------
    def _set_input(self, node: ir.Node, key: str, value, multi: bool):
        if isinstance(value, Typed):
            value = value.value
            if value is None:
                return
        if isinstance(value, (Socket, NodeRef)) or (
                multi and isinstance(value, (list, tuple)) and any(isinstance(x, (Socket, NodeRef)) for x in value)):
            self._connect(value, node.id, key, multi)
        else:
            if isinstance(value, tuple):
                value = list(value)
            node.inputs[key] = value

    def _connect(self, value, node_id: str, key: str, multi: bool):
        values = value if (multi and isinstance(value, (list, tuple))) else [value]
        for v in values:
            if not isinstance(v, (Socket, NodeRef)):
                raise GNScriptError(f"{node_id}.{key}: expected a socket, got {v!r}")
            s = v._sock()
            if s.tree is not self:
                raise GNScriptError(f"{node_id}.{key}: socket {s!r} belongs to another tree ({s.tree.name})")
            self.ir.links.append(ir.Link((s.node_id, s.key), (node_id, key)))

    # -- arithmetic -------------------------------------------------------------
    def _compare_eq(self, a, b, ta, tb, op):
        """a == b / a != b -> Compare. Mixed numbers compare as FLOAT (with Compare's Epsilon, default
        0.001); a vector and a number compare element-wise."""
        ka, kb = _EQ_TYPES.get(ta), _EQ_TYPES.get(tb)
        lit_a, lit_b = not isinstance(a, (Socket, NodeRef)), not isinstance(b, (Socket, NodeRef))
        num = {"FLOAT", "INT", "BOOLEAN"}
        if ka == kb == "BOOLEAN" or (ka == "BOOLEAN" and isinstance(b, bool)) or (kb == "BOOLEAN" and isinstance(a, bool)):
            return self.node("FunctionNodeBooleanMath", a, b, operation="XNOR" if op == "EQUAL" else "XOR")
        if ka == kb and ka is not None:
            dt = ka
        elif ka in VEC_TYPES and kb in num or kb in VEC_TYPES and ka in num:
            dt = ka if ka in VEC_TYPES else kb
            a = [float(a)] * 3 if lit_a and not isinstance(a, (tuple, list)) else a
            b = [float(b)] * 3 if lit_b and not isinstance(b, (tuple, list)) else b
        elif ka in num and kb in num:
            dt = "FLOAT"
        elif lit_b and ka is not None:      # a literal next to a socket takes the socket's type
            dt = ka
        elif lit_a and kb is not None:
            dt = kb
        else:
            raise GNScriptError(f"cannot compare {ta} with {tb} by ==: use g.compare(..., data_type=...)")
        if dt == "BOOLEAN":
            dt = "FLOAT"
        kw = {"mode": "ELEMENT"} if dt in ("VECTOR", "RGBA") else {}
        return self.node("FunctionNodeCompare", a, b, operation=op, data_type=dt, **kw)

    def _binop(self, a, b, op):
        ta, tb = _type_of(a), _type_of(b)
        if op in ("AND", "OR", "XOR"):
            return self.node("FunctionNodeBooleanMath", a, b, operation=op)
        if op in ("EQUAL", "NOT_EQUAL"):
            return self._compare_eq(a, b, ta, tb, op)
        if op in ("LESS_THAN", "LESS_EQUAL", "GREATER_THAN", "GREATER_EQUAL"):
            if ta in VEC_TYPES or tb in VEC_TYPES:
                raise GNScriptError("vector comparison: use g.compare(..., data_type='VECTOR', mode=...)")
            if ta == tb == "INT":
                return self.node("FunctionNodeCompare", a, b, operation=op, data_type="INT")
            return self.node("FunctionNodeCompare", a, b, operation=op, data_type="FLOAT")

        if ta in VEC_TYPES or tb in VEC_TYPES:
            if op == "MULTIPLY" and (ta not in VEC_TYPES or tb not in VEC_TYPES):
                vec, sc = (a, b) if ta in VEC_TYPES else (b, a)
                return self.node("ShaderNodeVectorMath", operation="SCALE", vector=vec, scale=sc)
            vop = {"FLOORED_MODULO": "MODULO", "POWER": "POWER"}.get(op, op)
            a = [float(a)] * 3 if isinstance(a, (int, float)) else a
            b = [float(b)] * 3 if isinstance(b, (int, float)) else b
            return self.node("ShaderNodeVectorMath", a, b, operation=vop)

        if ta == tb == "INT" and op in ("ADD", "SUBTRACT", "MULTIPLY"):
            return self.node("FunctionNodeIntegerMath", a, b, operation=op)
        return self.node("ShaderNodeMath", a, b, operation=op)
