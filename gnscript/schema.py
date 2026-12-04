"""Load and query the node schema dumped by tools/dump_schema.py.

Pure Python (no bpy). Used by the DSL and the validator.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCHEMA = ROOT / "schema" / "gn_schema_5.2.json"


def norm(s: str) -> str:
    """Normalize a key for loose matching: 'Mesh 2' == 'mesh_2' == 'Mesh2'."""
    return re.sub(r"[^0-9a-z]", "", s.lower())


def alias_of(label: str) -> str:
    return re.sub(r"[^0-9a-zA-Z]+", "_", label).strip("_").lower()


@dataclass
class SocketState:
    identifier: str
    name: str
    type: str          # GEOMETRY, VALUE, INT, VECTOR, RGBA, BOOLEAN, STRING, ROTATION, MATRIX, MENU, ...
    enabled: bool
    multi_input: bool = False
    default: object = None


class NodeSchema:
    def __init__(self, raw: dict):
        self.raw = raw
        self.bl_idname: str = raw["bl_idname"]
        self.label: str = raw["label"]
        self.alias: str = alias_of(self.label)
        self.description: str = raw.get("description", "")
        self.props: dict[str, dict] = {p["identifier"]: p for p in raw["properties"]}
        self.variants: dict = raw.get("variants", {})

    # -- sockets -----------------------------------------------------------
    @staticmethod
    def _mk(lst):
        return [SocketState(s["identifier"], s["name"], s["type"], s["enabled"],
                            s.get("multi_input", False), s.get("default")) for s in lst]

    def sockets(self, side: str, props: dict | None = None) -> list[SocketState]:
        """Best-effort socket list for the given property values.

        The schema records, per enum property, the socket set for each value
        (varying one property at a time). We start from the defaults and apply
        the per-property differences on top of each other.
        """
        base = self._mk(self.raw[side])
        if not props:
            return base
        by_id = {s.identifier: s for s in base}
        order = [s.identifier for s in base]
        for pid, val in props.items():
            var = self.variants.get(pid, {}).get(val) if isinstance(val, str) else None
            if not var:
                continue
            for vs in self._mk(var[side]):
                default = next((d for d in self._mk(self.raw[side]) if d.identifier == vs.identifier), None)
                if default is None:
                    by_id[vs.identifier] = vs
                    order.append(vs.identifier)
                elif (default.type, default.enabled) != (vs.type, vs.enabled):
                    by_id[vs.identifier] = vs
        return [by_id[i] for i in order]

    def inputs(self, props=None):
        return self.sockets("inputs", props)

    def outputs(self, props=None):
        return self.sockets("outputs", props)

    def all_socket_ids(self, side: str) -> set[str]:
        ids = {s["identifier"] for s in self.raw[side]}
        for per_prop in self.variants.values():
            for v in per_prop.values():
                ids |= {s["identifier"] for s in v[side]}
        return ids

    def resolve_socket(self, side: str, key: str, props=None) -> SocketState | None:
        """Resolve a user key (identifier or name, loose) to a socket.

        Preference: exact identifier > enabled socket by name > any socket by name.
        """
        socks = [s for s in self.sockets(side, props) if s.type != "CUSTOM"]
        for s in socks:
            if s.identifier == key:
                return s
        nk = norm(key)
        for pool in ([s for s in socks if s.enabled], socks):
            for s in pool:
                if norm(s.identifier) == nk:
                    return s
            for s in pool:
                if norm(s.name) == nk:
                    return s
        return None

    def is_prop(self, key: str, value) -> str | None:
        """Return the property identifier if key/value addresses a node property."""
        nk = norm(key)
        for pid, p in self.props.items():
            if norm(pid) != nk:
                continue
            if p["type"] == "ENUM":
                if isinstance(value, str) and value in p.get("items", []):
                    return pid
                if isinstance(value, (set, list, tuple)) and p.get("is_flag"):
                    return pid
                continue  # e.g. AxesToRotation: socket 'Primary Axis' vs enum prop
            return pid
        return None

    def summary(self, props=None) -> str:
        """Human/AI readable signature."""
        def fmt(s: SocketState):
            flag = "" if s.enabled else " (disabled)"
            multi = "[]" if s.multi_input else ""
            return f"{s.name}{multi}: {s.type}" + (f" = {s.default!r}" if s.default is not None else "") + flag
        lines = [f"{self.alias}  ({self.bl_idname})"]
        for p in self.props.values():
            if p["type"] == "ENUM":
                lines.append(f"  prop {p['identifier']}: {' | '.join(p['items'])}  [default {p.get('default')}]")
            elif p["type"] != "POINTER":
                lines.append(f"  prop {p['identifier']}: {p['type']}  [default {p.get('default')}]")
        for s in self.inputs(props):
            if s.type != "CUSTOM":
                lines.append(f"  in  {fmt(s)}")
        for s in self.outputs(props):
            if s.type != "CUSTOM":
                lines.append(f"  out {fmt(s)}")
        return "\n".join(lines)


class Schema:
    def __init__(self, path: str | os.PathLike):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.blender_version: str = data["blender_version"]
        self.nodes: dict[str, NodeSchema] = {k: NodeSchema(v) for k, v in data["nodes"].items()}
        self.by_alias: dict[str, NodeSchema] = {n.alias: n for n in self.nodes.values()}

    def get(self, key: str) -> NodeSchema:
        if key in self.nodes:
            return self.nodes[key]
        a = alias_of(key)
        if a in self.by_alias:
            return self.by_alias[a]
        raise KeyError(f"Unknown node type: {key!r}")

    def search(self, text: str) -> list[NodeSchema]:
        t = text.lower()
        return [n for n in self.nodes.values()
                if t in n.alias or t in n.bl_idname.lower() or t in n.description.lower()]


def schema_path_for(major: int, minor: int) -> Path:
    return ROOT / "schema" / f"gn_schema_{major}.{minor}.json"


def _running_blender_schema() -> Path | None:
    try:
        import bpy  # noqa: F401
    except ImportError:
        return None
    p = schema_path_for(*bpy.app.version[:2])
    return p if p.exists() else None


@lru_cache(maxsize=None)
def load_schema(path: str | None = None) -> Schema:
    """Schema to use: explicit path > $GN_SCHEMA > the running Blender's version > default (5.2)."""
    path = path or os.environ.get("GN_SCHEMA") or _running_blender_schema() or DEFAULT_SCHEMA
    return Schema(str(path))
