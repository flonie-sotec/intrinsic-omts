# Copyright 2026 Intrinsic Innovation LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for tools/trees/save_trees.py."""

import contextlib
import io
from collections.abc import Generator
from unittest import mock

from absl.testing import absltest
from intrinsic.solutions import behavior_tree as bt

from src.core.config import load_app_config
from src.core.types import GraspPlannerType
from tools.trees import save_trees
from tools.trees.save_trees import TREES

_OMTS_CONFIG = "configs/omts/app_config.yaml"
_LAB_CONFIG = "configs/lab_bb_01/app_config.yaml"


class _FakeProcesses:
  """Minimal dict-backed stand-in for `solution.processes` recording order."""

  def __init__(self, initial_ids: tuple[str, ...] = ()) -> None:
    self.events: list[tuple[str, str]] = []
    self.stored: dict[str, bt.BehaviorTree] = {
      pid: bt.BehaviorTree(name=pid, root=bt.Fail(name=f"old_{pid}"))
      for pid in initial_ids
    }

  def __contains__(self, identifier: str) -> bool:
    return identifier in self.stored

  def __delitem__(self, identifier: str) -> None:
    self.events.append(("delete", identifier))
    del self.stored[identifier]

  def save(self, tree: bt.BehaviorTree) -> None:
    meta = tree.asset_metadata_proto
    assert meta is not None
    pid = f"{meta.id_version.id.package}.{meta.id_version.id.name}"
    self.events.append(("save", pid))
    self.stored[pid] = tree


@contextlib.contextmanager
def _patched_builders() -> Generator[tuple[mock.MagicMock, ...], None, None]:
  with (
    mock.patch.object(
      save_trees, "build_tending_tree", autospec=True
    ) as tending_fn,
    mock.patch.object(
      save_trees, "DioCncMachine", autospec=True
    ) as machine_cls,
    mock.patch.object(save_trees, "DioGripper", autospec=True) as dio_cls,
    mock.patch.object(
      save_trees, "RobotiqGripper", autospec=True
    ) as robotiq_cls,
  ):
    yield tending_fn, machine_cls, dio_cls, robotiq_cls


def _stub_builders(
  tending_fn: mock.MagicMock,
  machine_cls: mock.MagicMock,
  robotiq_cls: mock.MagicMock,
) -> None:
  tending_fn.return_value = bt.BehaviorTree(
    name=TREES.machine_tending.name, root=bt.Fail(name="tending")
  )
  machine = machine_cls.return_value
  machine.build_open_door_task.return_value = bt.Fail(name="open_door")
  machine.build_close_door_task.return_value = bt.Fail(name="close_door")
  machine.build_open_vise_task.return_value = bt.Fail(name="open_vise")
  machine.build_close_vise_task.return_value = bt.Fail(name="close_vise")
  gripper = robotiq_cls.return_value
  gripper.build_open_task.return_value = bt.Fail(name="open_gripper")
  gripper.build_close_task.return_value = bt.Fail(name="close_gripper")


class SaveTreesTest(absltest.TestCase):
  def test_parse_args_defaults_and_overrides(self):
    defaults = save_trees.parse_args([])
    self.assertEqual(defaults.address, "localhost:17080")
    self.assertEqual(defaults.config, _OMTS_CONFIG)
    self.assertIsNone(defaults.num_cycles)
    self.assertIsNone(defaults.grasp_planner)
    self.assertIsNone(defaults.workpiece)

    custom = save_trees.parse_args(
      [
        "--address",
        "10.0.0.5:17080",
        "--config",
        _LAB_CONFIG,
        "--num_cycles",
        "3",
        "--grasp_planner",
        "moveit",
        "--workpiece",
        "banana",
      ]
    )
    self.assertEqual(custom.address, "10.0.0.5:17080")
    self.assertEqual(custom.config, _LAB_CONFIG)
    self.assertEqual(custom.num_cycles, 3)
    self.assertEqual(custom.grasp_planner, "moveit")
    self.assertEqual(custom.workpiece, "banana")

  def test_build_trees_cnc_cell(self):
    config = load_app_config(_OMTS_CONFIG)
    solution = mock.MagicMock()
    with _patched_builders() as (tending_fn, machine_cls, dio_cls, robotiq_cls):
      _stub_builders(tending_fn, machine_cls, robotiq_cls)
      trees = save_trees.build_trees(
        solution=solution,
        config=config,
        num_cycles_override=2,
        grasp_planner_override=GraspPlannerType.MOVEIT,
      )

    ids = []
    for tree in trees:
      meta = tree.asset_metadata_proto
      assert meta is not None
      ids.append(f"{meta.id_version.id.package}.{meta.id_version.id.name}")
      self.assertEqual(meta.vendor.display_name, TREES.vendor)

    self.assertEqual(
      ids,
      [
        TREES.full_id(TREES.machine_tending),
        TREES.full_id(TREES.open_cnc_door),
        TREES.full_id(TREES.close_cnc_door),
        TREES.full_id(TREES.open_vise),
        TREES.full_id(TREES.close_vise),
        TREES.full_id(TREES.open_gripper),
        TREES.full_id(TREES.close_gripper),
      ],
    )
    tending_fn.assert_called_once_with(
      solution=solution,
      config=config,
      num_cycles_override=2,
      grasp_planner_override=GraspPlannerType.MOVEIT,
    )
    dio_cls.assert_not_called()

  def test_build_trees_lab_cell_skips_machine(self):
    config = load_app_config(_LAB_CONFIG)
    solution = mock.MagicMock()
    with _patched_builders() as (tending_fn, machine_cls, _, robotiq_cls):
      _stub_builders(tending_fn, machine_cls, robotiq_cls)
      trees = save_trees.build_trees(solution=solution, config=config)

    ids = [
      f"{t.asset_metadata_proto.id_version.id.package}."
      f"{t.asset_metadata_proto.id_version.id.name}"
      for t in trees
      if t.asset_metadata_proto is not None
    ]
    self.assertEqual(
      ids,
      [
        TREES.full_id(TREES.machine_tending),
        TREES.full_id(TREES.open_gripper),
        TREES.full_id(TREES.close_gripper),
      ],
    )
    machine_cls.assert_not_called()

  def test_deploy_trees_deletes_existing_before_saving(self):
    existing_id = TREES.full_id(TREES.open_cnc_door)
    new_id = TREES.full_id(TREES.open_gripper)
    fake_processes = _FakeProcesses(initial_ids=(existing_id,))
    solution = mock.MagicMock()
    solution.processes = fake_processes

    existing_tree = bt.BehaviorTree(
      name=TREES.open_cnc_door.name, root=bt.Fail(name="door")
    )
    existing_tree.set_asset_metadata(
      id=existing_id, vendor=TREES.vendor, subprocess=False
    )
    new_tree = bt.BehaviorTree(
      name=TREES.open_gripper.name, root=bt.Fail(name="gripper")
    )
    new_tree.set_asset_metadata(
      id=new_id, vendor=TREES.vendor, subprocess=False
    )

    deployed = save_trees.deploy_trees(
      solution=solution, trees=[existing_tree, new_tree]
    )

    self.assertEqual(deployed, [existing_id, new_id])
    self.assertEqual(
      fake_processes.events,
      [("delete", existing_id), ("save", existing_id), ("save", new_id)],
    )

  def test_deploy_trees_rejects_missing_metadata(self):
    tree = bt.BehaviorTree(name="NoMeta", root=bt.Fail(name="anon"))
    with self.assertRaises(ValueError):
      save_trees.deploy_trees(solution=mock.MagicMock(), trees=[tree])

  @mock.patch("tools.trees.save_trees.build_trees")
  @mock.patch("tools.trees.save_trees.deployments.connect")
  def test_main_connects_builds_and_deploys(self, mock_connect, mock_build):
    tending_id = TREES.full_id(TREES.machine_tending)
    fake_processes = _FakeProcesses(initial_ids=(tending_id,))
    mock_connect.return_value.processes = fake_processes

    tree = bt.BehaviorTree(
      name=TREES.machine_tending.name, root=bt.Fail(name="root")
    )
    tree.set_asset_metadata(
      id=tending_id, vendor=TREES.vendor, subprocess=False
    )
    mock_build.return_value = [tree]

    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
      save_trees.main(["--config", _LAB_CONFIG, "--workpiece", "banana"])

    mock_connect.assert_called_once_with(address="localhost:17080")
    self.assertEqual(
      mock_build.call_args.kwargs["config"].cycle.workpiece_id, "banana"
    )
    self.assertEqual(
      fake_processes.events, [("delete", tending_id), ("save", tending_id)]
    )
    self.assertIn(tending_id, stdout.getvalue())


if __name__ == "__main__":
  absltest.main()
