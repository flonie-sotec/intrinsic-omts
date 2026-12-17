"""Hermetic tests for HMI commands and partial Core observations."""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import grpc
from absl.testing import absltest
from google.longrunning import operations_pb2
from intrinsic.assets.proto import (
  asset_type_pb2,
  installed_assets_pb2,
  view_pb2,
)
from intrinsic.executive.proto import run_metadata_pb2
from intrinsic.icon.proto.v1 import service_pb2

from tools.hmi import flowstate_client


class RpcFailure(grpc.RpcError):
  def __init__(self, code=grpc.StatusCode.UNAVAILABLE):
    self._code = code

  def code(self):
    return self._code

  def details(self):
    return "Synthetic Core failure"


def operation(state=run_metadata_pb2.RunMetadata.SUCCEEDED, done=True):
  result = operations_pb2.Operation(name="run", done=done)
  metadata = run_metadata_pb2.RunMetadata(operation_state=state)
  metadata.behavior_tree.description.id = "example.cell.custom_process"
  metadata.behavior_tree.name = "Custom process"
  result.metadata.Pack(metadata)
  return result


def installed_asset(name, asset_type=asset_type_pb2.ASSET_TYPE_PROCESS):
  asset = installed_assets_pb2.InstalledAsset()
  asset.name = name
  asset.metadata.asset_type = asset_type
  return asset


class HmiFlowstateClientTest(absltest.TestCase):
  def setUp(self):
    super().setUp()
    with (
      mock.patch.object(flowstate_client.grpc, "insecure_channel"),
      mock.patch.object(
        flowstate_client.installed_assets_pb2_grpc, "InstalledAssetsStub"
      ) as assets,
      mock.patch.object(
        flowstate_client.executive_service_pb2_grpc, "ExecutiveServiceStub"
      ) as executive,
      mock.patch.object(
        flowstate_client.service_pb2_grpc, "IconApiStub"
      ) as icon,
    ):
      self.client = flowstate_client.FlowstateClient("core.example:80")
    self.addCleanup(self.client.close)
    self.assets = assets.return_value
    self.executive = executive.return_value
    self.icon = icon.return_value
    asset = installed_assets_pb2.InstalledAsset()
    asset.metadata.asset_type = asset_type_pb2.ASSET_TYPE_PROCESS
    self.assets.GetInstalledAsset.return_value = asset
    self.executive.ListOperations.return_value = (
      operations_pb2.ListOperationsResponse()
    )
    self.executive.CreateOperation.return_value = operations_pb2.Operation(
      name="new-run"
    )
    self.icon.GetSpeedOverride.return_value = (
      service_pb2.GetSpeedOverrideResponse(override_factor=0.125)
    )
    self.icon.GetOperationalStatus.return_value = (
      service_pb2.GetOperationalStatusResponse()
    )

  def load_operation(self, value):
    self.executive.ListOperations.return_value = (
      operations_pb2.ListOperationsResponse(operations=[value])
    )
    self.executive.GetOperationView.return_value = value

  def test_direct_id_replaces_terminal_run_after_asset_check(self):
    self.load_operation(operation())
    calls = mock.Mock()
    calls.attach_mock(self.assets.GetInstalledAsset, "lookup")
    calls.attach_mock(self.executive.DeleteOperation, "delete")
    calls.attach_mock(self.executive.CreateOperation, "create")
    calls.attach_mock(self.executive.StartOperation, "start")
    self.assertEqual(
      self.client.execute("example.cell.custom_process"), {"name": "new-run"}
    )
    self.assertEqual(
      [call[0] for call in calls.mock_calls],
      ["lookup", "delete", "create", "start"],
    )
    requested = self.executive.CreateOperation.call_args.args[0].process_id
    self.assertEqual(requested.package, "example.cell")
    self.assertEqual(requested.name, "custom_process")
    self.assertNotIn("action", self.client.get_state()["operation"])

  def test_id_syntax_is_left_to_core_after_splitting(self):
    self.assets.GetInstalledAsset.side_effect = RpcFailure(
      grpc.StatusCode.INVALID_ARGUMENT
    )
    with self.assertRaises(grpc.RpcError):
      self.client.execute("example.package.Invalid-Name")
    self.assets.GetInstalledAsset.assert_called_once()
    self.executive.DeleteOperation.assert_not_called()

  def test_missing_components_are_rejected_without_core_calls(self):
    for value in ("", "   ", "name", ".name", "package.", " .name", None):
      with self.subTest(value=value):
        with self.assertRaises(flowstate_client.HmiError) as caught:
          self.client.execute(value)
        self.assertEqual(caught.exception.status, 400)
    self.assets.GetInstalledAsset.assert_not_called()

  def test_missing_or_wrong_type_asset_does_not_unload(self):
    self.load_operation(operation())
    for missing in (True, False):
      with self.subTest(missing=missing):
        self.assets.GetInstalledAsset.side_effect = (
          RpcFailure(grpc.StatusCode.NOT_FOUND) if missing else None
        )
        self.assets.GetInstalledAsset.return_value.metadata.asset_type = (
          asset_type_pb2.ASSET_TYPE_UNSPECIFIED
        )
        with self.assertRaises((grpc.RpcError, flowstate_client.HmiError)):
          self.client.execute("example.cell.custom_process")
        self.executive.DeleteOperation.assert_not_called()
        self.executive.CreateOperation.assert_not_called()

  def test_active_multiple_and_inconsistent_operations_are_rejected(self):
    active = operation(run_metadata_pb2.RunMetadata.RUNNING, False)
    for values in (
      [active],
      [operation(), operation()],
      [operation(done=False)],
    ):
      with self.subTest(count=len(values)):
        self.executive.ListOperations.return_value = (
          operations_pb2.ListOperationsResponse(operations=values)
        )
        self.executive.GetOperationView.return_value = values[0]
        with self.assertRaises(flowstate_client.HmiError):
          self.client.execute("example.cell.custom_process")
        self.executive.DeleteOperation.assert_not_called()
        self.executive.CreateOperation.assert_not_called()

  def test_stop_during_start_is_not_dispatched(self):
    entered, release = threading.Event(), threading.Event()
    asset = self.assets.GetInstalledAsset.return_value

    def lookup(*args, **kwargs):
      entered.set()
      if not release.wait(5):
        raise TimeoutError("Test did not release Start")
      return asset

    self.assets.GetInstalledAsset.side_effect = lookup
    with ThreadPoolExecutor(max_workers=1) as executor:
      future = executor.submit(
        self.client.execute, "example.cell.custom_process"
      )
      try:
        self.assertTrue(entered.wait(5))
        with self.assertRaises(flowstate_client.HmiError) as caught:
          self.client.stop()
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "STOP_NOT_REQUESTED")
        self.assertIn("Stop not requested", str(caught.exception))
        self.executive.CancelOperation.assert_not_called()
        self.executive.DeleteOperation.assert_not_called()
      finally:
        release.set()
      self.assertEqual(future.result(timeout=5), {"name": "new-run"})

  def test_stop_requests_cancellation_for_cell_wide_run(self):
    self.load_operation(operation(run_metadata_pb2.RunMetadata.RUNNING, False))
    self.client.stop()
    self.assertEqual(
      self.executive.CancelOperation.call_args.args[0].name, "run"
    )

  def test_failed_status_preserves_speed(self):
    self.icon.GetOperationalStatus.side_effect = RpcFailure()
    state = self.client.get_state()
    self.assertEqual(state["speed_percent"], 12.5)
    self.assertIsNone(state["icon_status"])
    self.assertEqual(set(state["errors"]), {"icon"})

  def test_failed_speed_still_reads_status(self):
    self.icon.GetSpeedOverride.side_effect = RpcFailure()
    state = self.client.get_state()
    self.assertIsNone(state["speed_percent"])
    self.assertIsNotNone(state["icon_status"])
    self.assertEqual(set(state["errors"]), {"speed"})

  def test_failed_executive_preserves_icon_readings(self):
    self.executive.ListOperations.side_effect = RpcFailure()
    state = self.client.get_state()
    self.assertEqual(state["speed_percent"], 12.5)
    self.assertIsNotNone(state["icon_status"])
    self.assertEqual(set(state["errors"]), {"executive"})

  def test_list_process_ids_pages_filters_and_sorts(self):
    pages = [
      installed_assets_pb2.ListInstalledAssetsResponse(
        installed_assets=[
          installed_asset("ai.intrinsic.omts.open_gripper"),
          installed_asset("ai.intrinsic.omts.machine_tending"),
          installed_asset("ai.intrinsic.omts.open_gripper"),
          installed_asset(
            "ai.intrinsic.omts_hmi",
            asset_type_pb2.ASSET_TYPE_SERVICE,
          ),
          installed_asset(""),
        ],
        next_page_token="page-2",
      ),
      installed_assets_pb2.ListInstalledAssetsResponse(
        installed_assets=[
          installed_asset("ai.intrinsic.omts.close_gripper"),
          installed_asset("ai.intrinsic.omts.machine_tending"),
        ]
      ),
    ]
    # Snapshot request fields at call time; the client reuses one mutable
    # request proto across pages.
    seen = []

    def list_assets(request, timeout):
      seen.append(
        {
          "page_token": request.page_token,
          "asset_types": list(request.strict_filter.asset_types),
          "view": request.view,
          "timeout": timeout,
        }
      )
      return pages[len(seen) - 1]

    self.assets.ListInstalledAssets.side_effect = list_assets
    self.assertEqual(
      self.client.list_process_ids(),
      [
        "ai.intrinsic.omts.close_gripper",
        "ai.intrinsic.omts.machine_tending",
        "ai.intrinsic.omts.open_gripper",
      ],
    )
    self.assertEqual(len(seen), 2)
    for entry in seen:
      self.assertEqual(
        entry["asset_types"], [asset_type_pb2.ASSET_TYPE_PROCESS]
      )
      self.assertEqual(entry["view"], view_pb2.ASSET_VIEW_TYPE_BASIC)
      self.assertIsInstance(entry["timeout"], float)
    self.assertEqual(seen[0]["page_token"], "")
    self.assertEqual(seen[1]["page_token"], "page-2")

  def test_list_process_ids_rejects_repeated_page_token(self):
    page = installed_assets_pb2.ListInstalledAssetsResponse(
      next_page_token="same-token"
    )
    self.assets.ListInstalledAssets.return_value = page
    with self.assertRaises(flowstate_client.HmiError) as caught:
      self.client.list_process_ids()
    self.assertEqual(caught.exception.status, 502)
    self.assertEqual(
      str(caught.exception), "Core repeated an installed asset page token."
    )
    self.assertEqual(self.assets.ListInstalledAssets.call_count, 2)

  def test_list_process_ids_rpc_failure_and_timeout_propagate(self):
    self.assets.ListInstalledAssets.side_effect = RpcFailure()
    with self.assertRaises(grpc.RpcError):
      self.client.list_process_ids()
    self.assets.ListInstalledAssets.side_effect = None
    self.assets.ListInstalledAssets.return_value = (
      installed_assets_pb2.ListInstalledAssetsResponse(next_page_token="more")
    )
    with mock.patch.object(flowstate_client, "time") as clock:
      clock.monotonic.side_effect = [0.0, 0.0, 10.0]
      with self.assertRaises(flowstate_client.HmiError) as caught:
        self.client.list_process_ids()
    self.assertEqual(caught.exception.status, 503)
    self.assertEqual(
      str(caught.exception), "Timed out listing installed processes."
    )

  def test_fractional_speed_and_nonpreset_values_reach_icon(self):
    for percent in (12.5, 7, 0, 100, -1, 101):
      with self.subTest(percent=percent):
        self.assertEqual(
          self.client.set_speed(percent), {"speed_percent": 12.5}
        )
        self.assertEqual(
          self.icon.SetSpeedOverride.call_args.args[0].override_factor,
          percent / 100,
        )
        self.assertEqual(
          self.icon.SetSpeedOverride.call_args.kwargs["metadata"],
          (("x-resource-instance-name", "icon"),),
        )

  def test_invalid_speed_does_not_write(self):
    for value in (True, None, "5", float("nan"), float("inf"), 10**400):
      with self.subTest(value=value):
        with self.assertRaises(flowstate_client.HmiError) as caught:
          self.client.set_speed(value)
        self.assertEqual(caught.exception.status, 400)
    self.icon.SetSpeedOverride.assert_not_called()

  def test_speed_write_failure_is_identified_without_readback_or_retry(self):
    self.icon.SetSpeedOverride.side_effect = RpcFailure(
      grpc.StatusCode.DEADLINE_EXCEEDED
    )
    with self.assertRaises(flowstate_client.HmiError) as caught:
      self.client.set_speed(12.5)
    self.assertEqual(caught.exception.code, "SPEED_SET_FAILED")
    self.assertEqual(caught.exception.status, 503)
    self.assertIn("may be unknown", str(caught.exception))
    self.icon.SetSpeedOverride.assert_called_once()
    self.icon.GetSpeedOverride.assert_not_called()

  def test_speed_readback_failure_does_not_repeat_write(self):
    self.icon.GetSpeedOverride.side_effect = RpcFailure()
    with self.assertRaises(flowstate_client.HmiError) as caught:
      self.client.set_speed(12.5)
    self.assertEqual(caught.exception.code, "SPEED_READBACK_FAILED")
    self.assertEqual(caught.exception.status, 503)
    self.assertIn("write succeeded", str(caught.exception))
    self.icon.SetSpeedOverride.assert_called_once()
    self.icon.GetSpeedOverride.assert_called_once()


if __name__ == "__main__":
  absltest.main()
