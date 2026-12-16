"""API-only HTTP entrypoint for the trusted-local-network OMTS HMI."""

import argparse
import json
import logging
import os
import signal
import threading
from collections.abc import Callable, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import grpc
from google.protobuf.message import DecodeError
from intrinsic.resources.proto import runtime_context_pb2

from tools.hmi.client import HmiClient, HmiError, error_message
from tools.hmi.config import SETUPS, default_config

_RPC_STATUS = {
  grpc.StatusCode.INVALID_ARGUMENT: 400,
  grpc.StatusCode.NOT_FOUND: 404,
  grpc.StatusCode.FAILED_PRECONDITION: 409,
  grpc.StatusCode.ALREADY_EXISTS: 409,
  grpc.StatusCode.ABORTED: 409,
  grpc.StatusCode.UNAVAILABLE: 503,
  grpc.StatusCode.DEADLINE_EXCEEDED: 503,
}


def make_handler(
  client: HmiClient, path_prefix: str = ""
) -> type[BaseHTTPRequestHandler]:
  """Binds the API to a shared client, without frontend files or templates."""

  class Handler(BaseHTTPRequestHandler):
    def setup(self) -> None:
      super().setup()
      self.connection.settimeout(10)

    def _send(self, data: dict[str, Any], status: int = 200) -> None:
      body = json.dumps(data, allow_nan=False).encode()
      self.send_response(status)
      self.send_header("Content-Type", "application/json; charset=utf-8")
      self.send_header("Content-Length", str(len(body)))
      self.send_header("Cache-Control", "no-store")
      self.send_header("X-Content-Type-Options", "nosniff")
      self.end_headers()
      if self.command != "HEAD":
        self.wfile.write(body)

    def _dispatch(self, route: Callable[[], None]) -> None:
      try:
        route()
      except HmiError as error:
        self._send({"error": str(error)}, error.status)
      except grpc.RpcError as error:
        code = cast(grpc.Call, error).code()
        self._send(
          {"error": error_message(error)},
          _RPC_STATUS.get(code, 502),
        )
      except (BrokenPipeError, ConnectionResetError, TimeoutError):
        logging.info("HTTP client disconnected or timed out.")
      except Exception:
        logging.exception("Unexpected HMI error")
        self._send(
          {"error": "Internal service error; see service log."},
          500,
        )

    def do_GET(self) -> None:
      self._dispatch(self._get)

    def _get(self) -> None:
      path = urlsplit(self.path).path
      if path == "/":
        self._send(
          {"service": "OMTS HMI API", "api": path_prefix.rstrip("/") + "/api"}
        )
      elif path == "/api/config":
        self._send(client.get_config())
      elif path == "/api/state":
        self._send(client.get_state())
      else:
        raise HmiError("Not found.", 404)

    def _body(self, fields: tuple[str, ...] = ()) -> dict[str, Any]:
      origin = self.headers.get("Origin")
      if origin:
        try:
          parsed = urlsplit(origin)
        except ValueError as error:
          raise HmiError("Invalid browser origin.", 403) from error
        if parsed.scheme not in ("http", "https") or (
          parsed.netloc != self.headers.get("Host")
        ):
          raise HmiError("Foreign origin is not allowed.", 403)
      if self.headers.get_content_type() != "application/json":
        raise HmiError("Use an application/json request body.", 400)
      lengths = self.headers.get_all("Content-Length", [])
      if len(lengths) != 1 or self.headers.get("Transfer-Encoding"):
        raise HmiError("Expected a single Content-Length.", 400)
      try:
        length = int(lengths[0])
        if not 0 < length <= 4096:
          raise ValueError
        body = json.loads(self.rfile.read(length))
        if not isinstance(body, dict) or set(body) - set(fields):
          raise ValueError
      except (ValueError, UnicodeError) as error:
        raise HmiError(
          "Expected a small JSON object matching the API.", 400
        ) from error
      return body

    def do_POST(self) -> None:
      self._dispatch(self._post)

    def _post(self) -> None:
      path = urlsplit(self.path).path
      if path == "/api/execute":
        action = self._body(("action",)).get("action")
        if not isinstance(action, str) or not action:
          raise HmiError("A nonempty action is required.", 400)
        self._send(client.execute(action))
      elif path == "/api/speed":
        percent = self._body(("percent",)).get("percent")
        if type(percent) is not int:
          raise HmiError("An integer speed percent is required.", 400)
        self._send(client.set_speed(percent))
      elif path in ("/api/stop", "/api/clear-faults"):
        self._body()
        if path == "/api/stop":
          client.stop()
        else:
          client.clear_faults()
        self._send({})
      else:
        raise HmiError("Not found.", 404)

    def _unsupported(self) -> None:
      self._dispatch(lambda: self._send({"error": "Method not allowed."}, 405))

    do_DELETE = _unsupported
    do_HEAD = _unsupported
    do_OPTIONS = _unsupported
    do_PATCH = _unsupported
    do_PUT = _unsupported

  return Handler


class HmiHTTPServer(ThreadingHTTPServer):
  """Waits for bounded in-flight requests before closing the shared channel."""

  daemon_threads = False


def serve(httpd: HmiHTTPServer) -> None:
  """Handles container termination without touching an Executive operation."""
  stopping = threading.Event()

  def request_shutdown(signum: int, frame: object) -> None:
    del signum, frame
    if not stopping.is_set():
      stopping.set()
      threading.Thread(target=httpd.shutdown, daemon=True).start()

  previous = {}
  try:
    for signum in (signal.SIGINT, signal.SIGTERM):
      previous[signum] = signal.signal(signum, request_shutdown)
    httpd.serve_forever()
  finally:
    for signum, handler in previous.items():
      signal.signal(signum, handler)


def main(argv: Sequence[str] | None = None) -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument(
    "--setup",
    choices=SETUPS,
    default="omts",
    help="Action catalog (default: omts).",
  )
  parser.add_argument("--address", default="localhost:17080")
  parser.add_argument("--host", default="127.0.0.1")
  parser.add_argument("--port", type=int, default=8080)
  args = parser.parse_args(argv)
  path_prefix = ""
  runtime_path = Path(
    os.environ.get(
      "INTRINSIC_RUNTIME_CONFIG", "/etc/intrinsic/runtime_config.pb"
    )
  )
  try:
    config = default_config(args.setup)
    if "INTRINSIC_RUNTIME_CONFIG" in os.environ or runtime_path.is_file():
      runtime = runtime_context_pb2.RuntimeContext.FromString(
        runtime_path.read_bytes()
      )
      args.host, args.port = "0.0.0.0", runtime.http_port
      path_prefix = runtime.http_path_prefix
    if not args.host.strip() or not args.address.strip():
      raise ValueError("Host and Core address must be nonempty.")
    if not 0 < args.port <= 65535:
      raise ValueError("HTTP port must be in 1..65535.")
    if path_prefix and not path_prefix.startswith("/"):
      raise ValueError("Platform HTTP prefix must start with '/'.")
  except (OSError, ValueError, DecodeError) as error:
    parser.error(str(error))
  logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
  if args.host not in ("127.0.0.1", "localhost"):
    logging.warning("Unauthenticated HMI API: trusted cell LAN only.")
  client = HmiClient(config, args.address)
  try:
    with HmiHTTPServer(
      (args.host, args.port), make_handler(client, path_prefix)
    ) as httpd:
      logging.info(
        "HMI API listening on %s:%s%s/. Stop is not an emergency stop.",
        args.host,
        args.port,
        path_prefix.rstrip("/"),
      )
      serve(httpd)
  finally:
    client.close()


if __name__ == "__main__":
  main()
