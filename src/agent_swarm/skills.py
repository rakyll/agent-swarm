"""Skills: reusable playbooks the orchestrator writes for itself.

Session skills live in sessions/<id>/skills/<name>/SKILL.md and are generated
by the orchestrator mid-session. Shared skills live in ./skills/<name>/SKILL.md
and are promoted from sessions by a human (`swarm promote-skill`). Both use the
same format: YAML-ish frontmatter with name and description, then a markdown body.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

SHARED_ROOT = Path(os.environ.get("SWARM_SKILLS_DIR", "skills"))
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


@dataclass
class Skill:
    name: str
    description: str
    body: str
    path: Path
    scope: str  # "session" | "shared"


def _parse(path: Path, scope: str) -> Skill | None:
    try:
        text = path.read_text()
    except OSError:
        return None
    meta, body = {}, text
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if m:
        body = m.group(2)
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip().strip('"')
    return Skill(meta.get("name", path.parent.name), meta.get("description", ""), body.strip(), path, scope)


class SkillStore:
    def __init__(self, session_root: Path):
        self.session_dir = session_root / "skills"

    def all(self) -> list[Skill]:
        found: dict[str, Skill] = {}
        for scope, root in (("shared", SHARED_ROOT), ("session", self.session_dir)):
            if root.is_dir():
                for p in sorted(root.glob("*/SKILL.md")):
                    s = _parse(p, scope)
                    if s:
                        found[s.name] = s  # session skills shadow shared ones
        return list(found.values())

    def get(self, name: str) -> Skill | None:
        return next((s for s in self.all() if s.name == name), None)

    def write(self, name: str, description: str, body: str) -> Skill:
        if not NAME_RE.match(name):
            raise ValueError("skill name must be lowercase letters, digits and dashes (max 63)")
        description = " ".join(description.split())
        path = self.session_dir / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n{body.strip()}\n")
        return _parse(path, "session")

    def catalog(self) -> str:
        skills = self.all()
        if not skills:
            return "(none yet)"
        return "\n".join(f"- {s.name} [{s.scope}]: {s.description}" for s in skills)


def promote(session_root: Path, name: str) -> Path:
    src = session_root / "skills" / name
    if not (src / "SKILL.md").exists():
        raise FileNotFoundError(f"no session skill {name!r} in {session_root}")
    dst = SHARED_ROOT / name
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    return dst
