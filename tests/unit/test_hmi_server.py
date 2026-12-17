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

  def request(self, method, path, body=None, headers=None):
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
      return response.status, json.loads(response.read())
    finally:
      connection.close()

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

  def test_removed_config_route_and_ingress_api_location(self):
    self.assertEqual(self.request("GET", "/api/config")[0], 404)
    self.assertEqual(
      self.request("GET", "/")[1]["api"], "/ext/services/hmi/api"
    )
    self.assertEqual(
      self.request("GET", "/api/state"), (200, {"operation": None})
    )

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
