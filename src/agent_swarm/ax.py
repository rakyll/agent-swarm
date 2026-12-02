"""Thin wrapper over the `ax` CLI."""

from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass

AX_BIN = os.environ.get("AX_BIN", "ax")
AX_HOME = os.path.expanduser(os.environ.get("AX_HOME", "~/ax"))

API_VERSION = "ax.io/v1alpha1"
KINDS = ("task", "workspace", "gateway", "model", "agent")
PLURAL = {k: k + "s" for k in KINDS}


@dataclass
class Result:
    cmd: list[str]
    code: int
    out: str

    @property
    def ok(self) -> bool:
        return self.code == 0

    def render(self) -> str:
        head = f"$ {shlex.join(self.cmd)}\n(exit {self.code})\n"
        return head + (self.out.strip() or "(no output)")


class AX:
    def __init__(self, atespace: str = "default", dry_run: bool = False, extra_args: list[str] | None = None):
        self.atespace = atespace
        self.dry_run = dry_run
        self.extra = extra_args or []

    def run(self, *args: str, timeout: float = 600, mutating: bool = False) -> Result:
        cmd = [AX_BIN, *self.extra, *args]
        if self.dry_run and mutating:
            return Result(cmd, 0, "[dry-run] not executed")
        try:
            p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
            return Result(cmd, p.returncode, (p.stdout + ("\n" + p.stderr if p.stderr else "")).strip())
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            return Result(cmd, 124, f"{out}\n[timed out after {timeout:.0f}s; the operation may still be in progress server-side]")
        except FileNotFoundError:
            return Result(cmd, 127, f"ax binary not found ({AX_BIN}); set AX_BIN")

    def _a(self, atespace: str | None) -> list[str]:
        return ["-a", atespace or self.atespace]

    def list(self, kind: str, atespace: str | None = None) -> Result:
        return self.run("get", PLURAL[kind], *self._a(atespace), timeout=60)

    def get(self, kind: str, name: str, atespace: str | None = None) -> Result:
        return self.run("get", kind, name, *self._a(atespace), timeout=60)

    def describe(self, kind: str, name: str, atespace: str | None = None) -> Result:
        return self.run("describe", kind, name, *self._a(atespace), timeout=60)

    def apply(self, path: str) -> Result:
        return self.run("apply", "-f", path, timeout=900, mutating=True)

    def resume(self, name: str, atespace: str | None = None, timeout: float = 600) -> Result:
        return self.run("resume", "task", name, *self._a(atespace), timeout=timeout, mutating=True)

    def suspend(self, name: str, atespace: str | None = None) -> Result:
        return self.run("suspend", "task", name, *self._a(atespace), timeout=300, mutating=True)

    def delete(self, kind: str, name: str, atespace: str | None = None) -> Result:
        return self.run("delete", kind, name, *self._a(atespace), timeout=300, mutating=True)

    def ssh(self, name: str, command: str, atespace: str | None = None, timeout: float = 120) -> Result:
        return self.run("ssh", name, *self._a(atespace), "--", "sh", "-c", command, timeout=timeout, mutating=True)
