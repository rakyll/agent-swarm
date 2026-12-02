"""Finding ax-server, the way the ax CLI does (see ~/ax/internal/tunnel).

In order: $AX_SERVER; else the port-forward tunnel the ax CLI records for the
current kube context in ~/.ax/tunnels (or $AX_HOME/tunnels), if it is healthy.
With no healthy tunnel, a cheap ax command is run so the CLI starts one.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path

DEFAULT_NAMESPACE = "ax-system"
HEALTH_TIMEOUT_S = 0.4
START_TIMEOUT_S = 60


class ServerNotFound(RuntimeError):
    pass


def resolve(ax_bin: str, atespace: str = "default") -> str:
    """The ax-server gRPC target, host:port."""
    if env := os.environ.get("AX_SERVER"):
        return _strip_scheme(env)
    ctx = current_context()
    if not ctx:
        raise ServerNotFound("no ax-server: set AX_SERVER, or select a kube context where AX is installed")
    ns = os.environ.get("AX_SYSTEM_NAMESPACE") or DEFAULT_NAMESPACE
    if addr := _healthy_tunnel(ctx, ns):
        return addr
    # The ax CLI starts (and records) a shared background port-forward on any server call.
    try:
        subprocess.run([ax_bin, "get", "tasks", "-a", atespace], stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=START_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ServerNotFound(f"no tunnel to ax-server for context {ctx!r}, and starting one with {ax_bin} "
                             f"failed: {e}") from None
    if addr := _healthy_tunnel(ctx, ns):
        return addr
    raise ServerNotFound(f"no healthy tunnel to ax-server for context {ctx!r} (namespace {ns}); "
                         f"check `{ax_bin} tunnel list`, or set AX_SERVER")


def current_context() -> str:
    """$KUBECONTEXT, else the first current-context in $KUBECONFIG (or ~/.kube/config)."""
    if env := os.environ.get("KUBECONTEXT"):
        return env
    paths = [p for p in os.environ.get("KUBECONFIG", "").split(os.pathsep) if p] or [str(Path.home() / ".kube/config")]
    for p in paths:
        try:
            text = Path(p).read_text()
        except OSError:
            continue
        if m := re.search(r"^current-context:[ \t]*[\"']?([^\"'\n#]*?)[\"']?[ \t]*$", text, re.M):
            if m.group(1):
                return m.group(1)
    return ""


def _healthy_tunnel(ctx: str, namespace: str) -> str | None:
    key = _sanitize(ctx) + ("" if namespace == DEFAULT_NAMESPACE else "." + _sanitize(namespace))
    try:
        info = json.loads((_tunnel_dir() / f"{key}.json").read_text())
    except (OSError, ValueError):
        return None
    if info.get("namespace") not in ("", None, namespace) or info.get("service") not in ("", None, "ax-server"):
        return None
    port = int(info.get("port") or 0)
    return f"127.0.0.1:{port}" if port > 0 and _healthy(port) else None


def _healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=HEALTH_TIMEOUT_S) as r:
            return r.status == 200
    except OSError:
        return False


def _tunnel_dir() -> Path:
    if home := os.environ.get("AX_HOME"):
        return Path(home) / "tunnels"
    return Path.home() / ".ax" / "tunnels"


def _sanitize(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", name) or "default"


def _strip_scheme(url: str) -> str:
    return url.removeprefix("http://").removeprefix("https://").rstrip("/")
