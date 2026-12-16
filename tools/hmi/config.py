"""Python action catalogs for the standalone HMI service."""

import re
from typing import Any

SETUPS = ("omts", "lab_bb_01")
_ASSET_ID = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){2,}")

# Keep these targets aligned with the Process Assets published by tools/trees.
_ACTIONS = (
  ("open_door", "Open CNC Door", "ai.intrinsic.omts.open_cnc_door"),
  ("close_door", "Close CNC Door", "ai.intrinsic.omts.close_cnc_door"),
  ("open_vise", "Open Vise", "ai.intrinsic.omts.open_vise"),
  ("close_vise", "Clamp Vise", "ai.intrinsic.omts.close_vise"),
  ("open_gripper", "Open Gripper", "ai.intrinsic.omts.open_gripper"),
  ("close_gripper", "Close Gripper", "ai.intrinsic.omts.close_gripper"),
  ("tending", "Start Tending", "ai.intrinsic.omts.machine_tending"),
)
_LAB_ACTIONS = frozenset(("open_gripper", "close_gripper", "tending"))


def default_config(setup: str = "omts") -> dict[str, Any]:
  """Returns a fresh default configuration for a supported cell."""
  if setup not in SETUPS:
    raise ValueError(f"Unknown HMI setup {setup!r}; expected one of {SETUPS}.")
  config = {
    "icon_instance": "icon",
    "actions": [
      {"id": action_id, "label": label, "process_id": process_id}
      for action_id, label, process_id in _ACTIONS
      if setup == "omts" or action_id in _LAB_ACTIONS
    ],
  }
  validate_config(config)
  return config


def validate_config(config: dict[str, Any]) -> None:
  """Checks catalog entries before opening the HTTP listener."""
  icon_instance = config.get("icon_instance")
  if not isinstance(icon_instance, str) or not icon_instance.strip():
    raise ValueError("icon_instance must be a nonempty string.")
  actions = config.get("actions")
  if not isinstance(actions, list):
    raise ValueError("actions must be a list.")
  for action in actions:
    if not isinstance(action, dict):
      raise ValueError("Each action must be a mapping.")
    for field in ("id", "label", "process_id"):
      value = action.get(field)
      if not isinstance(value, str) or not value.strip():
        raise ValueError(f"actions.{field} must be a nonempty string.")
    process_id = action["process_id"]
    if (
      not _ASSET_ID.fullmatch(process_id)
      or "__" in process_id
      or any(part.endswith("_") for part in process_id.split("."))
    ):
      raise ValueError(
        f"Invalid process_id {process_id!r}; expected an asset ID "
        "such as 'ai.intrinsic.omts.open_gripper', without a version."
      )
  for field in ("id", "process_id"):
    values = [action[field] for action in actions]
    if len(values) != len(set(values)):
      raise ValueError(f"Actions must have unique {field} values.")
