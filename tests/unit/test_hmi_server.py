"""HTTP contract and startup tests without Core or hardware."""

import http.client
import json
import os
import tempfile
import threading
from pathlib import Path
from unittest import mock

from absl.testing import absltest
from intrinsic.resources.proto import runtime_context_pb2

from tools.hmi import flowstate_client, server


class HmiServerTest(absltest.TestCase):
  def setUp(self):
    super().setUp()
    self.client = mock.Mock(spec=flowstate_client.FlowstateClient)
    self.client.execute.return_value = {"name": "run"}
    self.client.set_speed.return_value = {"speed_percent": 12.5}
    self.client.get_state.return_value = {"operation": None}
    self.client.list_process_ids.return_value = [
      "ai.intrinsic.omts.open_gripper"
    ]
    self.httpd = server.HmiHTTPServer(
      ("127.0.0.1", 0),
      server.make_handler(self.client, "/ext/services/hmi/"),
    )
    self.thread = threading.Thread(target=self.httpd.serve_forever)
    self.thread.start()
    self.addCleanup(self.close_server)

  def close_server(self):
    self.httpd.shutdown()
    self.httpd.server_close()
    self.thread.join(timeout=5)
    self.assertFalse(self.thread.is_alive())

  def request_raw(self, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection(
      *self.httpd.server_address, timeout=5
    )
    try:
      connection.request(
        method,
        path,
        body=None if body is None else json.dumps(body),
        headers={"Content-Type": "application/json"} | (headers or {}),
      )
      response = connection.getresponse()
      payload = response.read()
      return response.status, dict(response.getheaders()), payload
    finally:
      connection.close()

  def request(self, method, path, body=None, headers=None):
    status, _, payload = self.request_raw(method, path, body, headers)
    return status, json.loads(payload)

  def test_panel_assets_served_at_root_and_prefix(self):
    status, headers, body = self.request_raw("GET", "/ext/services/hmi/")
    self.assertEqual(status, 200)
    self.assertTrue(headers["Content-Type"].startswith("text/html"), headers)
    self.assertIn(b"OMTS HMI", body)
    self.assertIn(b"data-process-id", body)
    self.assertIn(b'id="process-state"', body)

    status, headers, body = self.request_raw("GET", "/")
    self.assertEqual(status, 200)
    self.assertTrue(headers["Content-Type"].startswith("text/html"))
    # Ingress forwards the slashless URL as "/", not the bare prefix below.
    self.assertIn(b'<base href="/ext/services/hmi/">', body)

    for route, filename, mime in (
      ("/ext/services/hmi/style.css", "style.css", "text/css"),
      ("/style.css", "style.css", "text/css"),
      ("/ext/services/hmi/app.js", "app.js", "text/javascript"),
      ("/app.js", "app.js", "text/javascript"),
    ):
      with self.subTest(route=route):
        status, headers, body = self.request_raw("GET", route)
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith(mime))
        self.assertEqual(body, (server._STATIC_DIR / filename).read_bytes())

  def test_bare_prefix_redirects_to_slash(self):
    status, headers, body = self.request_raw("GET", "/ext/services/hmi")
    self.assertEqual(status, 308)
    self.assertEqual(headers["Location"], "/ext/services/hmi/")
    self.assertEqual(body, b"")

  def test_missing_static_files_return_json_404(self):
    with tempfile.TemporaryDirectory() as directory:
      with mock.patch.object(server, "_STATIC_DIR", Path(directory)):
        for route in (
          "/",
          "/app.js",
          "/style.css",
          "/logo.svg",
          "/logo.png",
        ):
          with self.subTest(route=route):
            status, _, payload = self.request_raw("GET", route)
            self.assertEqual(status, 404)
            self.assertEqual(json.loads(payload), {"error": "Not found."})

  def test_unlisted_paths_and_config_route_are_404(self):
    for route in (
      "/missing.txt",
      "/ext/services/hmi/missing.txt",
      "/api/config",
      "/ext/services/hmi/api/config",
    ):
      with self.subTest(route=route):
        self.assertEqual(self.request("GET", route)[0], 404)

  def test_prefixed_api_routes_delegate(self):
    self.assertEqual(
      self.request("GET", "/ext/services/hmi/api/state"),
      (200, {"operation": None}),
    )
    self.assertEqual(
      self.request("GET", "/ext/services/hmi/api/processes"),
      (
        200,
        {"process_ids": ["ai.intrinsic.omts.open_gripper"]},
      ),
    )
    self.client.get_state.assert_called_once_with()
    self.client.list_process_ids.assert_called_once_with()
    self.assertEqual(
      self.request("GET", "/api/processes"),
      (
        200,
        {"process_ids": ["ai.intrinsic.omts.open_gripper"]},
      ),
    )
    self.assertEqual(
      self.request(
        "POST",
        "/ext/services/hmi/api/execute",
        {"process_id": "example.cell.process"},
      ),
      (200, {"name": "run"}),
    )
    self.client.execute.assert_called_once_with("example.cell.process")

  def test_execute_accepts_process_id_not_legacy_action(self):
    status, response = self.request(
      "POST", "/api/execute", {"process_id": "example.cell.process"}
    )
    self.assertEqual((status, response), (200, {"name": "run"}))
    self.client.execute.assert_called_once_with("example.cell.process")
    for body in ({}, {"action": "open_gripper"}, {"process_id": " "}):
      with self.subTest(body=body):
        self.assertEqual(self.request("POST", "/api/execute", body)[0], 400)
    self.assertEqual(self.client.execute.call_count, 1)

  def test_fractional_speed_and_invalid_types(self):
    self.assertEqual(
      self.request("POST", "/api/speed", {"percent": 12.5}),
      (200, {"speed_percent": 12.5}),
    )
    self.client.set_speed.assert_called_once_with(12.5)
    for body in ({}, {"percent": True}, {"percent": "12.5"}):
      with self.subTest(body=body):
        self.assertEqual(self.request("POST", "/api/speed", body)[0], 400)
    self.assertEqual(self.client.set_speed.call_count, 1)

  def test_stop_conflict_and_speed_failure_codes(self):
    self.client.stop.side_effect = flowstate_client.HmiError(
      "Stop not requested", 409, "STOP_NOT_REQUESTED"
    )
    self.assertEqual(
      self.request("POST", "/api/stop", {}),
      (409, {"error": "Stop not requested", "code": "STOP_NOT_REQUESTED"}),
    )
    for code in ("SPEED_SET_FAILED", "SPEED_READBACK_FAILED"):
      with self.subTest(code=code):
        self.client.set_speed.side_effect = flowstate_client.HmiError(
          "Synthetic RPC failure", 503, code
        )
        self.assertEqual(
          self.request("POST", "/api/speed", {"percent": 12.5}),
          (503, {"error": "Synthetic RPC failure", "code": code}),
        )

  def test_same_origin_foreign_origin_and_preflight(self):
    host, port = self.httpd.server_address
    self.assertEqual(
      self.request(
        "POST", "/api/stop", {}, {"Origin": f"http://{host}:{port}"}
      )[0],
      200,
    )
    self.assertEqual(
      self.request("POST", "/api/stop", {}, {"Origin": "http://other.example"})[
        0
      ],
      403,
    )
    self.client.stop.assert_called_once()
    self.assertEqual(self.request("OPTIONS", "/api/stop")[0], 405)


class HmiStartupTest(absltest.TestCase):
  def test_runtime_context_selects_listener_and_prefix_without_mutations(self):
    runtime = runtime_context_pb2.RuntimeContext(
      http_port=9091, http_path_prefix="/ext/services/review/"
    )
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / "runtime.pb"
      path.write_bytes(runtime.SerializeToString())
      with (
        mock.patch.dict(os.environ, {"INTRINSIC_RUNTIME_CONFIG": str(path)}),
        mock.patch.object(server, "FlowstateClient") as constructor,
        mock.patch.object(server, "HmiHTTPServer") as httpd,
        mock.patch.object(
          server, "make_handler", wraps=server.make_handler
        ) as handler,
        mock.patch.object(server, "serve"),
      ):
        server.main(["--address=core.example:80"])
        constructor.assert_called_once_with("core.example:80")
        self.assertEqual(httpd.call_args.args[0], ("0.0.0.0", 9091))
        handler.assert_called_once_with(
          constructor.return_value, "/ext/services/review/"
        )
        constructor.return_value.execute.assert_not_called()
        constructor.return_value.stop.assert_not_called()
        constructor.return_value.set_speed.assert_not_called()
        constructor.return_value.clear_faults.assert_not_called()
        constructor.return_value.close.assert_called_once()

  def test_invalid_runtime_fails_before_client_or_listener(self):
    cases = {
      "missing": None,
      "malformed": b"\x00",
      "invalid_port": runtime_context_pb2.RuntimeContext(
        http_port=0
      ).SerializeToString(),
      "invalid_prefix": runtime_context_pb2.RuntimeContext(
        http_port=9091, http_path_prefix="relative"
      ).SerializeToString(),
      "protocol_relative_prefix": runtime_context_pb2.RuntimeContext(
        http_port=9091, http_path_prefix="//evil.example"
      ).SerializeToString(),
      "spaced_prefix": runtime_context_pb2.RuntimeContext(
        http_port=9091, http_path_prefix="/ext services/hmi"
      ).SerializeToString(),
      "backslash_prefix": runtime_context_pb2.RuntimeContext(
        http_port=9091, http_path_prefix="/ext\\services/hmi"
      ).SerializeToString(),
      "query_prefix": runtime_context_pb2.RuntimeContext(
        http_port=9091, http_path_prefix="/ext?services/hmi"
      ).SerializeToString(),
      "fragment_prefix": runtime_context_pb2.RuntimeContext(
        http_port=9091, http_path_prefix="/ext#services/hmi"
      ).SerializeToString(),
      "dot_segment_prefix": runtime_context_pb2.RuntimeContext(
        http_port=9091, http_path_prefix="/ext/../hmi"
      ).SerializeToString(),
      "double_slash_prefix": runtime_context_pb2.RuntimeContext(
        http_port=9091, http_path_prefix="/ext//hmi"
      ).SerializeToString(),
    }
    with tempfile.TemporaryDirectory() as directory:
      for name, content in cases.items():
        with self.subTest(case=name):
          path = Path(directory) / name
          if content is not None:
            path.write_bytes(content)
          with (
            mock.patch.dict(
              os.environ, {"INTRINSIC_RUNTIME_CONFIG": str(path)}
            ),
            mock.patch.object(server, "FlowstateClient") as constructor,
            mock.patch.object(server, "HmiHTTPServer") as httpd,
            self.assertRaises(SystemExit) as caught,
          ):
            server.main(["--address=core.example:80"])
          self.assertEqual(caught.exception.code, 2)
          constructor.assert_not_called()
          httpd.assert_not_called()

  def test_only_core_address_is_accepted(self):
    for flag in ("--setup=omts", "--host=127.0.0.1", "--port=8080"):
      with self.subTest(flag=flag):
        with self.assertRaises(SystemExit) as caught:
          server.main(["--address=core.example:80", flag])
        self.assertEqual(caught.exception.code, 2)
    with self.assertRaises(SystemExit) as caught:
      server.main([])
    self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
  absltest.main()
