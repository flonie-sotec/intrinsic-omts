"""HTTP entrypoint for the trusted-local-network OMTS HMI panel and API."""

import argparse
import json
import logging
import os
import signal
import threading
from collections.abc import Callable, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import grpc
from google.protobuf.message import DecodeError
from intrinsic.resources.proto import runtime_context_pb2

from tools.hmi.flowstate_client import (
  FlowstateClient,
  HmiError,
  error_message,
  rpc_error_status,
)

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_STATIC_TYPES = {
  "/": ("index.html", "text/html; charset=utf-8"),
  "/app.js": ("app.js", "text/javascript; charset=utf-8"),
  "/style.css": ("style.css", "text/css; charset=utf-8"),
  "/logo.svg": ("logo.svg", "image/svg+xml"),
  "/logo.png": ("logo.png", "image/png"),
}
_SEGMENT_CHARS = frozenset(
  "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._~-"
)


def _valid_path_prefix(value: str) -> bool:
  """Accepts empty or a normal slash-separated HTTP path prefix."""
  if not value or value == "/":
    return True
  if not value.startswith("/") or value.startswith("//"):
    return False
  segments = value[1:].split("/")
  if segments[-1] == "":
    segments.pop()
  return bool(segments) and all(
    segment
    and segment not in (".", "..")
    and all(char in _SEGMENT_CHARS for char in segment)
    for segment in segments
  )


def make_handler(
  client: FlowstateClient, path_prefix: str = ""
) -> type[BaseHTTPRequestHandler]:
  """Binds the panel and API to a shared client and Core channel."""
  prefix = path_prefix.rstrip("/")

  class Handler(BaseHTTPRequestHandler):
    def setup(self) -> None:
      super().setup()
      self.connection.settimeout(10)

    def _send_bytes(
      self, body: bytes, content_type: str, status: int = 200
    ) -> None:
      self.send_response(status)
      self.send_header("Content-Type", content_type)
      self.send_header("Content-Length", str(len(body)))
      self.send_header("Cache-Control", "no-store")
      self.send_header("X-Content-Type-Options", "nosniff")
      self.end_headers()
      if self.command != "HEAD":
        self.wfile.write(body)

    def _send(self, data: dict[str, Any], status: int = 200) -> None:
      self._send_bytes(
        json.dumps(data, allow_nan=False).encode(),
        "application/json; charset=utf-8",
        status,
      )

    def _route_path(self) -> str:
      path = urlsplit(self.path).path
      if prefix and path.startswith(prefix + "/"):
        return path[len(prefix) :]
      return path

    def _send_static(self, filename: str, content_type: str) -> None:
      try:
        body = (_STATIC_DIR / filename).read_bytes()
      except FileNotFoundError:
        raise HmiError("Not found.", 404) from None
      if filename == "index.html" and prefix:
        # Ingress rewrites both public panel URLs to "/", so use its mount path.
        body = body.replace(
          b'<base href="./">', f'<base href="{prefix}/">'.encode(), 1
        )
      self._send_bytes(body, content_type)

    def _dispatch(self, route: Callable[[], None]) -> None:
      try:
        route()
      except HmiError as error:
        body = {"error": str(error)}
        if error.code is not None:
          body["code"] = error.code
        self._send(body, error.status)
      except grpc.RpcError as error:
        self._send(
          {"error": error_message(error)},
          rpc_error_status(error),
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
      if prefix and path == prefix:
        self.send_response(308)
        self.send_header("Location", prefix + "/")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return
      route = self._route_path()
      if route in _STATIC_TYPES:
        filename, content_type = _STATIC_TYPES[route]
        self._send_static(filename, content_type)
      elif route == "/api/state":
        self._send(client.get_state())
      elif route == "/api/processes":
        self._send({"process_ids": client.list_process_ids()})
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
      path = self._route_path()
      if path == "/api/execute":
        process_id = self._body(("process_id",)).get("process_id")
        if not isinstance(process_id, str) or not process_id.strip():
          raise HmiError("A nonempty process_id is required.", 400)
        self._send(client.execute(process_id))
      elif path == "/api/speed":
        percent = self._body(("percent",)).get("percent")
        if not isinstance(percent, (int, float)) or isinstance(percent, bool):
          raise HmiError("A finite numeric speed percent is required.", 400)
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
  parser.add_argument("--address", required=True)
  args = parser.parse_args(argv)
  runtime_path = Path(
    os.environ.get(
      "INTRINSIC_RUNTIME_CONFIG", "/etc/intrinsic/runtime_config.pb"
    )
  )
  try:
    runtime = runtime_context_pb2.RuntimeContext.FromString(
      runtime_path.read_bytes()
    )
    path_prefix = runtime.http_path_prefix
    if not args.address.strip():
      raise ValueError("Core address must be nonempty.")
    if not 0 < runtime.http_port <= 65535:
      raise ValueError("HTTP port must be in 1..65535.")
    if path_prefix and not _valid_path_prefix(path_prefix):
      raise ValueError(
        "Platform HTTP prefix must be a normal slash-separated path."
      )
  except (OSError, ValueError, DecodeError) as error:
    parser.error(str(error))
  logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
  logging.warning("Unauthenticated OMTS HMI: trusted cell LAN only.")
  client = FlowstateClient(args.address)
  try:
    with HmiHTTPServer(
      ("0.0.0.0", runtime.http_port), make_handler(client, path_prefix)
    ) as httpd:
      logging.info(
        "OMTS HMI listening on 0.0.0.0:%s%s/. Stop is not an emergency stop.",
        runtime.http_port,
        path_prefix.rstrip("/"),
      )
      serve(httpd)
  finally:
    client.close()


if __name__ == "__main__":
  main()
