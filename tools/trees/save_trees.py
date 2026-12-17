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

"""Builds OMTS Behavior Trees and saves them onto a running solution."""

import argparse
import dataclasses
from collections.abc import Sequence

from intrinsic.solutions import behavior_tree as bt
from intrinsic.solutions import deployments

from src.core.config import AppConfig, load_app_config, with_workpiece
from src.core.types import GraspPlannerType
from src.hardware.gripper import DioGripper, GripperInterface, RobotiqGripper
from src.hardware.machine import DioCncMachine
from src.main import build_tending_tree
from src.utils.world_utils import find_file

_PACKAGE = "ai.intrinsic.omts"


@dataclasses.dataclass(frozen=True)
class TreeSpec:
  """Process Asset identifier and display name for a saved Behavior Tree."""

  id: str
  name: str


def _spec(name_suffix: str, display_name: str) -> TreeSpec:
  return TreeSpec(id=f"{_PACKAGE}.{name_suffix}", name=display_name)


@dataclasses.dataclass(frozen=True)
class TreesConfig:
  """Process Asset metadata and tree specs for saved OMTS Behavior Trees."""

  package: str = _PACKAGE
  vendor: str = "Intrinsic"
  machine_tending: TreeSpec = _spec(
    "machine_tending", "OMTS Machine Tending Master Cycle"
  )
  open_cnc_door: TreeSpec = _spec("open_cnc_door", "Open CNC Door")
  close_cnc_door: TreeSpec = _spec("close_cnc_door", "Close CNC Door")
  open_vise: TreeSpec = _spec("open_vise", "Open Vise")
  close_vise: TreeSpec = _spec("close_vise", "Close Vise")
  open_gripper: TreeSpec = _spec("open_gripper", "Open Gripper")
  close_gripper: TreeSpec = _spec("close_gripper", "Close Gripper")

  def specs(self) -> tuple[TreeSpec, ...]:
    """Returns all configured tree specs."""
    return tuple(
      value
      for field in dataclasses.fields(self)
      if isinstance((value := getattr(self, field.name)), TreeSpec)
    )

  def all_ids(self) -> tuple[str, ...]:
    """Returns the full Process Asset IDs for all configured trees."""
    return tuple(spec.id for spec in self.specs())


# Shared single source of truth for Process Asset IDs and display names.
TREES = TreesConfig()


def _make_tree(
  trees_config: TreesConfig, spec: TreeSpec, root: bt.Node
) -> bt.BehaviorTree:
  tree = bt.BehaviorTree(name=spec.name, root=root)
  tree.set_asset_metadata(
    id=spec.id,
    vendor=trees_config.vendor,
    subprocess=False,
  )
  return tree


def build_trees(
  solution: deployments.Solution,
  config: AppConfig,
  num_cycles_override: int | None = None,
  grasp_planner_override: GraspPlannerType | None = None,
) -> list[bt.BehaviorTree]:
  """Builds OMTS Behavior Trees with Process Asset metadata attached."""
  trees_cfg = TREES
  tending = build_tending_tree(
    solution=solution,
    config=config,
    num_cycles_override=num_cycles_override,
    grasp_planner_override=grasp_planner_override,
  )
  tending.set_asset_metadata(
    id=trees_cfg.machine_tending.id,
    vendor=trees_cfg.vendor,
    subprocess=False,
  )
  trees: list[bt.BehaviorTree] = [tending]

  if config.machine is not None:
    machine = DioCncMachine(solution=solution, config=config.machine)
    trees.extend(
      [
        _make_tree(
          trees_cfg, trees_cfg.open_cnc_door, machine.build_open_door_task()
        ),
        _make_tree(
          trees_cfg, trees_cfg.close_cnc_door, machine.build_close_door_task()
        ),
        _make_tree(
          trees_cfg, trees_cfg.open_vise, machine.build_open_vise_task()
        ),
        _make_tree(
          trees_cfg, trees_cfg.close_vise, machine.build_close_vise_task()
        ),
      ]
    )

  gripper: GripperInterface = (
    DioGripper(solution=solution, config=config.gripper)
    if config.gripper.type == "dio"
    else RobotiqGripper(solution=solution, config=config.gripper)
  )
  trees.extend(
    [
      _make_tree(trees_cfg, trees_cfg.open_gripper, gripper.build_open_task()),
      _make_tree(
        trees_cfg, trees_cfg.close_gripper, gripper.build_close_task()
      ),
    ]
  )

  return trees


def deploy_trees(
  solution: deployments.Solution,
  trees: Sequence[bt.BehaviorTree],
) -> list[str]:
  """Saves each Behavior Tree to the solution, deleting any existing copy."""
  deployed_ids: list[str] = []
  for tree in trees:
    meta = tree.asset_metadata_proto
    if meta is None:
      raise ValueError(f"BehaviorTree '{tree.name}' is missing asset metadata.")
    process_id = f"{meta.id_version.id.package}.{meta.id_version.id.name}"
    if process_id in solution.processes:
      del solution.processes[process_id]
    solution.processes.save(tree)
    deployed_ids.append(process_id)
  return deployed_ids


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
  """Parses command-line arguments."""
  parser = argparse.ArgumentParser(
    description=(
      "Builds OMTS Behavior Trees (main machine tending cycle plus standalone "
      "gripper and CNC machine actuation) and saves them onto a running "
      "solution via solution.processes.save."
    )
  )
  parser.add_argument(
    "--address",
    type=str,
    default="localhost:17080",
    help="Solution gRPC address (default: localhost:17080).",
  )
  parser.add_argument(
    "--config",
    type=str,
    default="configs/omts/app_config.yaml",
    help="Path to the cell YAML configuration file.",
  )
  parser.add_argument(
    "--num_cycles",
    type=int,
    default=None,
    help=(
      "Optional cycle count override for the machine tending tree "
      "(1 = single, >1 = finite Loop, <=0 = continuous Loop)."
    ),
  )
  parser.add_argument(
    "--grasp_planner",
    type=str,
    choices=[planner.value for planner in GraspPlannerType],
    default=None,
    help=(
      "Optional grasp planner backend override for the machine tending tree."
    ),
  )
  parser.add_argument(
    "--workpiece",
    type=str,
    default=None,
    help=(
      "Optional workpiece override (such as 'banana') for the machine tending "
      "tree."
    ),
  )
  return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
  """Builds OMTS Behavior Trees and saves them onto a running solution."""
  args = parse_args(argv)
  config = load_app_config(find_file(args.config))
  if args.workpiece:
    config = with_workpiece(config, args.workpiece)
  grasp_planner_override = (
    GraspPlannerType(args.grasp_planner)
    if args.grasp_planner is not None
    else None
  )

  solution = deployments.connect(address=args.address)
  trees = build_trees(
    solution=solution,
    config=config,
    num_cycles_override=args.num_cycles,
    grasp_planner_override=grasp_planner_override,
  )
  deployed_ids = deploy_trees(solution=solution, trees=trees)
  for process_id, tree in zip(deployed_ids, trees, strict=True):
    print(f"Deployed tree: {process_id} ({tree.name})")


if __name__ == "__main__":
  main()
