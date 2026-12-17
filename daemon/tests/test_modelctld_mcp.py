from __future__ import annotations

import http.client
import importlib.util
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import mcp_mount
import modelctld as d

HAS_S2 = importlib.util.find_spec("modelctl_mcp") is not None
PROTOCOL = "2026-07-28"


def _rpc(method: str, params: dict | None = None) -> tuple[bytes, dict]:
    """A stateless MCP request and the headers S2 checks against its body."""
    params = dict(params or {})
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": PROTOCOL,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    headers = {"Content-Type": "application/json", "Mcp-Method": method,
               "MCP-Protocol-Version": PROTOCOL}
    return body, headers


class MountTest(unittest.TestCase):
    @unittest.skipUnless(HAS_S2, "modelctl_mcp is not installed in this venv")
    def test_mcp_tools_list_in_process(self) -> None:
        status, headers, body = mcp_mount.handle(*_rpc("tools/list"))
        self.assertEqual(status, 200, body)
        self.assertIn(("Content-Type", "application/json"), headers)
        self.assertEqual(len(json.loads(body)["result"]["tools"]), 7)

    @unittest.skipUnless(HAS_S2, "modelctl_mcp is not installed in this venv")
    def test_in_process_routes_maps_api_error(self) -> None:
        from modelctl_mcp.types import RouteCall

        with tempfile.TemporaryDirectory() as tmp:
            cfg = types.SimpleNamespace(roots={"internal": Path(tmp)}, default="internal")
            with mock.patch.object(d, "_cfg", return_value=cfg):
                res = mcp_mount.InProcessRoutes()(
                    RouteCall("GET", "/v1/catalog/path", {"repo": "no/such"}))
        self.assertEqual(res.status, 404)
        self.assertIn("not downloaded", res.body["error"])
        self.assertIn("hint", res.body)

    @unittest.skipUnless(HAS_S2, "modelctl_mcp is not installed in this venv")
    def test_in_process_routes_body_is_what_http_would_send(self) -> None:
        # Over HTTP the daemon serialises with default=str, so a Path arrives as a string.
        from modelctl_mcp.types import RouteCall

        with mock.patch.object(d, "h_health", return_value={"ok": True, "p": Path("/x")}):
            res = mcp_mount.InProcessRoutes()(RouteCall("GET", "/v1/health"))
        self.assertEqual(res, type(res)(200, {"ok": True, "p": "/x"}))

    def test_mcp_unavailable_is_503_and_v1_still_works(self) -> None:
        hidden = {name: None for name in list(sys.modules) if name.startswith("modelctl_mcp")}
        hidden["modelctl_mcp"] = None   # a None entry makes `import` raise ImportError
        with mock.patch.dict(sys.modules, hidden), mock.patch.object(mcp_mount, "_STATE", None):
            status, headers, body = mcp_mount.handle(*_rpc("tools/list"))
        self.assertEqual(status, 503)
        payload = json.loads(body)
        self.assertEqual(payload["error"], "S2 not installed")
        self.assertIn("uv pip install -e", payload["hint"])
        self.assertTrue(d.route("GET", ["v1", "health"], {}, {})["ok"])


class HttpMountTest(unittest.TestCase):
    """POST /mcp through a real Handler: the daemon's guard first, then S2's answer as-is."""

    def setUp(self) -> None:
        self._orig_quiet = os.environ.get("MODELCTLD_QUIET")
        os.environ["MODELCTLD_QUIET"] = "1"
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), d.Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=lambda: self.httpd.serve_forever(poll_interval=0.05),
                                       daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        if self._orig_quiet is None:
            os.environ.pop("MODELCTLD_QUIET", None)
        else:
            os.environ["MODELCTLD_QUIET"] = self._orig_quiet

    def _post(self, body: bytes, headers: dict) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/mcp", body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def test_guard_runs_before_mcp(self) -> None:
        body, headers = _rpc("tools/list")
        status, out = self._post(body, {**headers, "Origin": "https://example.com"})
        self.assertEqual(status, 403)
        self.assertIn("Origin/Referer", json.loads(out)["error"])

    def _get_health(self) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/v1/health")
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def _same_as_http(self, exc: BaseException) -> None:
        """A failing route answers in-process exactly as it does over HTTP."""
        from modelctl_mcp.types import RouteCall

        with mock.patch.object(d, "h_health", side_effect=exc):
            over_http = self._get_health()
            res = mcp_mount.InProcessRoutes()(RouteCall("GET", "/v1/health"))
        self.assertEqual((res.status, res.body), over_http)

    @unittest.skipUnless(HAS_S2, "modelctl_mcp is not installed in this venv")
    def test_api_error_same_as_http(self) -> None:
        self._same_as_http(d.ApiError("nope", status=409, hint="try later"))

    @unittest.skipUnless(HAS_S2, "modelctl_mcp is not installed in this venv")
    def test_system_exit_same_as_http(self) -> None:
        self._same_as_http(SystemExit("modelctl: no such drive"))

    @unittest.skipUnless(HAS_S2, "modelctl_mcp is not installed in this venv")
    def test_unexpected_exception_same_as_http(self) -> None:
        self._same_as_http(KeyError("boom"))

    @unittest.skipUnless(HAS_S2, "modelctl_mcp is not installed in this venv")
    def test_post_mcp_answers_tools_list(self) -> None:
        status, out = self._post(*_rpc("tools/list"))
        self.assertEqual(status, 200, out)
        self.assertEqual(len(json.loads(out)["result"]["tools"]), 7)

    @unittest.skipUnless(HAS_S2, "modelctl_mcp is not installed in this venv")
    def test_s2_status_is_passed_through(self) -> None:
        body, headers = _rpc("tools/list")
        status, out = self._post(body, {**headers, "Mcp-Method": "tools/call"})
        self.assertEqual(status, 400)
        self.assertIn("Mcp-Method", json.loads(out)["error"]["message"])


if __name__ == "__main__":
    unittest.main()
