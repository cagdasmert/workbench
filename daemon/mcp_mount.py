"""
mcp_mount - S2 (`modelctl_mcp`) served in-process at `POST /mcp`.

The daemon imports S2; S2 never imports the daemon. S2 reaches the `/v1`
routes through `InProcessRoutes`, which calls the daemon's router directly
instead of going back out over HTTP.

`modelctl_mcp` is imported inside functions only, so importing this module is
free and a missing or broken S2 costs `/mcp` a 503, never a `/v1` route.
"""

from __future__ import annotations

import dataclasses
import json
import threading
from urllib.parse import urlparse

INSTALL_HINT = ("uv pip install -e ~/work/WS/modelctl-mcp "
                "--python ~/work/tools/huggingface/.venv/bin/python, then restart the daemon: "
                "launchctl kickstart -k gui/$(id -u)/org.cagdasmert.modelctld")

_JSON = [("Content-Type", "application/json")]
_STATE: dict | None = None      # handle_http and its keyword arguments, built on the first call
_LOCK = threading.Lock()


class InProcessRoutes:
    """S2's `RouteCaller`: a `RouteCall` in, the `RouteResult` HTTP would have given out."""

    def __call__(self, call):
        import modelctld as d  # the running daemon: modelctld aliases itself when run as a script
        from modelctl_mcp.types import RouteResult

        parts = [p for p in urlparse(call.path).path.strip("/").split("/") if p]
        try:
            payload = d.route(call.method, parts, dict(call.query), call.body or {})
        except d.ApiError as e:
            return RouteResult(e.status, {"error": str(e), **({"hint": e.hint} if e.hint else {})})
        except SystemExit as e:     # modelctl's die(); _dispatch answers it the same way
            return RouteResult(500, {"error": str(e) or "modelctl exited"})
        except Exception as e:  # noqa: BLE001
            return RouteResult(500, {"error": f"{type(e).__name__}: {e}"})
        # Round-trip as _send would, so S2 sees exactly what it would over HTTP (Paths as str).
        return RouteResult(200, json.loads(json.dumps(payload, default=str)))


def _state() -> dict:
    global _STATE
    with _LOCK:
        if _STATE is None:
            from modelctl_mcp.config import McpConfig
            from modelctl_mcp.io.audio_files import audio_inputs, writable_dir
            from modelctl_mcp.io.batch import BatchQueue
            from modelctl_mcp.pipeline import handle_http

            routes = InProcessRoutes()
            _STATE = {
                "handle_http": handle_http,
                "kwargs": {
                    "routes": routes,
                    # The daemon's own guard has already authenticated the call.
                    "config": dataclasses.replace(McpConfig.from_env(), token=None),
                    "batches": BatchQueue(routes),
                    "audio_files": audio_inputs,
                    "writable_dir": writable_dir,
                },
            }
        return _STATE


def handle(body: bytes, headers: dict) -> tuple[int, list[tuple[str, str]], bytes]:
    """Answer one `POST /mcp`: (status, headers, body), ready to write as-is."""
    try:
        state = _state()
    except ImportError:
        payload = {"error": "S2 not installed", "hint": INSTALL_HINT}
        return 503, list(_JSON), json.dumps(payload).encode()
    resp = state["handle_http"](body, headers, **state["kwargs"])
    return resp.status, list(resp.headers), resp.body
