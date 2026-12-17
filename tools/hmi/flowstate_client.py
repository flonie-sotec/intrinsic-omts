"""Direct, bounded gRPC operations for the HTTP HMI; never publishes assets."""

import math
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import grpc
from google.longrunning import operations_pb2
from google.protobuf import field_mask_pb2, json_format
from intrinsic.assets.proto import (
  asset_type_pb2,
  id_pb2,
  installed_assets_pb2,
  installed_assets_pb2_grpc,
  view_pb2,
)
from intrinsic.executive.proto import (
  executive_execution_mode_pb2,
  executive_service_pb2,
  executive_service_pb2_grpc,
  run_metadata_pb2,
)
from intrinsic.icon.proto.v1 import service_pb2, service_pb2_grpc

RPC_TIMEOUT = 5
_RPC_STATUS = {
  grpc.StatusCode.INVALID_ARGUMENT: 400,
  grpc.StatusCode.NOT_FOUND: 404,
  grpc.StatusCode.FAILED_PRECONDITION: 409,
  grpc.StatusCode.ALREADY_EXISTS: 409,
  grpc.StatusCode.ABORTED: 409,
  grpc.StatusCode.UNAVAILABLE: 503,
  grpc.StatusCode.DEADLINE_EXCEEDED: 503,
}
_STATE = run_metadata_pb2.RunMetadata
_TERMINAL = {_STATE.SUCCEEDED, _STATE.FAILED, _STATE.CANCELED}
_KNOWN = _TERMINAL | {
  _STATE.ACCEPTED,
  _STATE.PREPARING,
  _STATE.RUNNING,
  _STATE.SUSPENDING,
  _STATE.SUSPENDED,
  _STATE.CANCELING,
}


class HmiError(Exception):
  """An operator-facing failure with its HTTP status."""

  def __init__(
    self, message: str, status: int = 409, code: str | None = None
  ) -> None:
    super().__init__(message)
    self.status = status
    self.code = code


def rpc_error_status(error: grpc.RpcError) -> int:
  """Maps a Core RPC failure to its HTTP status."""
  return _RPC_STATUS.get(cast(grpc.Call, error).code(), 502)


def error_message(error: Exception) -> str:
  if isinstance(error, grpc.RpcError):
    call = cast(grpc.Call, error)
    return f"{call.code().name}: {call.details()}"
  return str(error)


class FlowstateClient:
  """Uses Core state as truth, with a local non-queuing start/stop lock."""

  def __init__(self, address: str) -> None:
    self._channel = grpc.insecure_channel(
      address,
      options=[("grpc.enable_retries", 0)],
    )
    self._assets = installed_assets_pb2_grpc.InstalledAssetsStub(self._channel)
    self._executive = executive_service_pb2_grpc.ExecutiveServiceStub(
      self._channel
    )
    self._icon = service_pb2_grpc.IconApiStub(self._channel)
    self._icon_metadata = (("x-resource-instance-name", "icon"),)
    self._executive_lock = threading.Lock()

  def close(self) -> None:
    """Closes transport resources without changing Executive state."""
    self._channel.close()

  @contextmanager
  def _mutation(self, command: str) -> Iterator[None]:
    if not self._executive_lock.acquire(blocking=False):
      raise HmiError(
        f"{command} not requested: another start/stop request is pending. "
        "Inspect Core state before trying again.",
        code="STOP_NOT_REQUESTED" if command == "Stop" else None,
      )
    try:
      yield
    finally:
      self._executive_lock.release()

  def _operation(self, name: str) -> dict[str, Any]:
    operation = self._executive.GetOperationView(
      executive_service_pb2.GetOperationViewRequest(
        name=name,
        metadata_fieldmask=field_mask_pb2.FieldMask(
          paths=[
            "operation_state",
            "behavior_tree.name",
            "behavior_tree.description.id",
            "diagnostics",
          ]
        ),
      ),
      timeout=RPC_TIMEOUT,
    )
    metadata = run_metadata_pb2.RunMetadata()
    if not operation.name or not operation.metadata.Unpack(metadata):
      raise HmiError("Executive returned unreadable operation metadata.", 502)
    process_id = metadata.behavior_tree.description.id
    return {
      "name": operation.name,
      "tree_name": metadata.behavior_tree.name,
      "state": metadata.operation_state,
      "done": operation.done,
      "diagnostics": metadata.diagnostics.user_report.message
      or metadata.diagnostics.title,
      "process_id": process_id or None,
      "error": operation.error.message if operation.HasField("error") else None,
    }

  def _current_operation(self) -> dict[str, Any] | None:
    response = self._executive.ListOperations(
      operations_pb2.ListOperationsRequest(), timeout=RPC_TIMEOUT
    )
    if len(response.operations) > 1 or response.next_page_token:
      raise HmiError("Multiple operations loaded; select a run in Core.")
    if not response.operations:
      return None
    name = response.operations[0].name
    if not name:
      raise HmiError("Executive returned an operation without a name.", 502)
    try:
      return self._operation(name)
    except grpc.RpcError as error:
      if cast(grpc.Call, error).code() == grpc.StatusCode.NOT_FOUND:
        return None
      raise

  @staticmethod
  def _check_state(operation: dict[str, Any]) -> None:
    if operation["state"] not in _KNOWN or operation["done"] != (
      operation["state"] in _TERMINAL
    ):
      raise HmiError("Unknown or inconsistent Executive state; inspect Core.")

  def get_state(self) -> dict[str, Any]:
    """Observes Executive and ICON independently, without cached readings."""
    result: dict[str, Any] = {
      "operation": None,
      "speed_percent": None,
      "icon_status": None,
      "errors": {},
    }
    try:
      current = self._current_operation()
      if current is not None:
        try:
          current["state"] = _STATE.State.Name(current["state"])
        except ValueError:
          pass  # Preserve unknown future enum values as numbers.
        result["operation"] = current
    except (grpc.RpcError, HmiError) as error:
      result["errors"]["executive"] = error_message(error)
    try:
      speed = self._icon.GetSpeedOverride(
        service_pb2.GetSpeedOverrideRequest(),
        metadata=self._icon_metadata,
        timeout=RPC_TIMEOUT,
      )
      result["speed_percent"] = speed.override_factor * 100
    except grpc.RpcError as error:
      result["errors"]["speed"] = error_message(error)
    try:
      status = self._icon.GetOperationalStatus(
        service_pb2.GetOperationalStatusRequest(),
        metadata=self._icon_metadata,
        timeout=RPC_TIMEOUT,
      )
      result["icon_status"] = json_format.MessageToDict(
        status.operational_status,
        preserving_proto_field_name=True,
        always_print_fields_with_no_presence=True,
      )
    except grpc.RpcError as error:
      result["errors"]["icon"] = error_message(error)
    return result

  def list_process_ids(self) -> list[str]:
    """Lists installed Process Asset IDs for panel enablement."""
    request = installed_assets_pb2.ListInstalledAssetsRequest(
      strict_filter=installed_assets_pb2.ListInstalledAssetsRequest.Filter(
        asset_types=[asset_type_pb2.ASSET_TYPE_PROCESS]
      ),
      view=view_pb2.ASSET_VIEW_TYPE_BASIC,
    )
    deadline = time.monotonic() + RPC_TIMEOUT
    process_ids: set[str] = set()
    seen_tokens: set[str] = set()
    while True:
      remaining = deadline - time.monotonic()
      if remaining <= 0:
        raise HmiError("Timed out listing installed processes.", 503)
      page = self._assets.ListInstalledAssets(request, timeout=remaining)
      for asset in page.installed_assets:
        if (
          asset.metadata.asset_type == asset_type_pb2.ASSET_TYPE_PROCESS
          and asset.name
        ):
          process_ids.add(asset.name)
      token = page.next_page_token
      if not token:
        return sorted(process_ids)
      if token in seen_tokens:
        raise HmiError("Core repeated an installed asset page token.", 502)
      seen_tokens.add(token)
      request.page_token = token

  def execute(self, process_id: str) -> dict[str, str]:
    """Starts an installed Process Asset, replacing only a terminal run."""
    if not isinstance(process_id, str):
      raise HmiError("A nonempty process_id is required.", 400)
    package, _, name = process_id.rpartition(".")
    if not package.strip() or not name.strip():
      raise HmiError("process_id requires a package and name.", 400)
    asset_id = id_pb2.Id(package=package, name=name)
    with self._mutation("Start"):
      # Missing/wrong-type targets must not unload a previous execution.
      asset = self._assets.GetInstalledAsset(
        installed_assets_pb2.GetInstalledAssetRequest(
          id=asset_id, view=view_pb2.ASSET_VIEW_TYPE_BASIC
        ),
        timeout=RPC_TIMEOUT,
      )
      if asset.metadata.asset_type != asset_type_pb2.ASSET_TYPE_PROCESS:
        raise HmiError("Requested target is not a Process Asset.")
      current = self._current_operation()
      if current is not None:
        self._check_state(current)
        if not current["done"]:
          raise HmiError("An operation is loaded or active. Stop it first.")
        self._executive.DeleteOperation(
          operations_pb2.DeleteOperationRequest(name=current["name"]),
          timeout=RPC_TIMEOUT,
        )
      operation = self._executive.CreateOperation(
        executive_service_pb2.CreateOperationRequest(process_id=asset_id),
        timeout=RPC_TIMEOUT,
      )
      if not operation.name:
        raise HmiError("Executive created an operation without a name.", 502)
      self._executive.StartOperation(
        executive_service_pb2.StartOperationRequest(
          name=operation.name,
          execution_mode=executive_execution_mode_pb2.EXECUTION_MODE_NORMAL,
        ),
        timeout=RPC_TIMEOUT,
      )
      return {"name": operation.name}

  def stop(self) -> None:
    """Requests cancellation; acknowledgment is not a completed stop."""
    with self._mutation("Stop"):
      current = self._current_operation()
      if current is None:
        return
      self._check_state(current)
      if current["done"] or current["state"] == _STATE.CANCELING:
        return
      name = current["name"]
      if current["state"] == _STATE.ACCEPTED:
        try:
          self._executive.DeleteOperation(
            operations_pb2.DeleteOperationRequest(name=name),
            timeout=RPC_TIMEOUT,
          )
          return
        except grpc.RpcError as error:
          code = cast(grpc.Call, error).code()
          if code == grpc.StatusCode.NOT_FOUND:
            return
          if code != grpc.StatusCode.FAILED_PRECONDITION:
            raise
      try:
        self._executive.CancelOperation(
          operations_pb2.CancelOperationRequest(name=name),
          timeout=RPC_TIMEOUT,
        )
      except grpc.RpcError as error:
        code = cast(grpc.Call, error).code()
        if code == grpc.StatusCode.NOT_FOUND:
          return
        if code != grpc.StatusCode.FAILED_PRECONDITION:
          raise
        try:
          observed = self._operation(name)
        except grpc.RpcError as lookup_error:
          if cast(grpc.Call, lookup_error).code() == grpc.StatusCode.NOT_FOUND:
            return
          raise
        self._check_state(observed)
        if not observed["done"] and observed["state"] != _STATE.CANCELING:
          raise

  def set_speed(self, percent: int | float) -> dict[str, float]:
    """Writes a numeric percentage once, then reads ICON's actual setting."""
    if type(percent) not in (int, float):
      raise HmiError("A finite numeric speed percent is required.", 400)
    try:
      value = float(percent)
    except OverflowError as error:
      raise HmiError("Speed percent must be finite.", 400) from error
    if not math.isfinite(value):
      raise HmiError("Speed percent must be finite.", 400)
    try:
      self._icon.SetSpeedOverride(
        service_pb2.SetSpeedOverrideRequest(override_factor=value / 100),
        metadata=self._icon_metadata,
        timeout=RPC_TIMEOUT,
      )
    except grpc.RpcError as error:
      raise HmiError(
        f"SetSpeedOverride failed; the resulting speed may be unknown: "
        f"{error_message(error)}",
        rpc_error_status(error),
        "SPEED_SET_FAILED",
      ) from error
    try:
      speed = self._icon.GetSpeedOverride(
        service_pb2.GetSpeedOverrideRequest(),
        metadata=self._icon_metadata,
        timeout=RPC_TIMEOUT,
      )
    except grpc.RpcError as error:
      raise HmiError(
        f"Speed write succeeded, but GetSpeedOverride readback failed; "
        f"the speed may already have changed: {error_message(error)}",
        rpc_error_status(error),
        "SPEED_READBACK_FAILED",
      ) from error
    return {"speed_percent": speed.override_factor * 100}

  def clear_faults(self) -> None:
    """Requests fault clearing once; does not start or resume an operation."""
    self._icon.ClearFaults(
      service_pb2.ClearFaultsRequest(),
      metadata=self._icon_metadata,
      timeout=RPC_TIMEOUT,
    )
