"""Serializing and validating AX manifests before they are applied."""

from __future__ import annotations

import json
import re

from .ax import API_VERSION, KINDS

try:
    import yaml
except ImportError:  # manifests are written as JSON (valid YAML) without PyYAML
    yaml = None

NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
SESSION_LABEL = "swarm.session"


if yaml:
    class _Dumper(yaml.SafeDumper):
        pass

    # Multi-line strings (scripts, goals) as readable `|` blocks.
    _Dumper.add_representer(str, lambda d, s: d.represent_scalar(
        "tag:yaml.org,2002:str", s, style="|" if "\n" in s else None))


def dump(obj: dict) -> str:
    # JSON is valid YAML, so manifests still apply without PyYAML.
    return yaml.dump(obj, Dumper=_Dumper, sort_keys=False) if yaml else json.dumps(obj, indent=1)


def prepare(obj: dict, *, atespace: str, session_id: str, debug_tasks: bool) -> dict:
    """Validate a manifest and stamp it with this session's defaults, in place.

    Returns the resource it describes as {kind, name, atespace}.
    """
    kind = str(obj.get("kind", "")).lower()
    if kind not in KINDS:
        raise ValueError(f"unsupported kind {obj.get('kind')!r}; expected one of {KINDS}")
    md = obj.setdefault("metadata", {})
    name = md.get("name", "")
    if not NAME_RE.match(name):
        raise ValueError(f"{kind} name {name!r} must be a lowercase RFC 1123 label (<=63 chars)")
    md.setdefault("atespace", atespace)
    md.setdefault("labels", {})[SESSION_LABEL] = session_id
    obj.setdefault("apiVersion", API_VERSION)
    if kind == "task":
        spec = obj.setdefault("spec", {})
        spec["sessionId"] = session_id
        if debug_tasks:
            spec.setdefault("debug", True)
        img = (spec.get("profile") or {}).get("image")
        if img and "@sha256:" not in img:
            raise ValueError(f"task {name}: image {img!r} must be pinned by digest (…@sha256:…)")
    return {"kind": kind, "name": name, "atespace": md["atespace"]}
