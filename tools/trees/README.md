# Behavior Tree Deployment (`tools/trees/`)

Builds OMTS Behavior Trees (the main tending cycle plus standalone gripper and
CNC actuation trees) and saves them onto a running solution as Process Assets
via `solution.processes.save()`.

Tree IDs and display names are defined in `save_trees.TREES`
(`tools/trees/save_trees.py`).

## Usage

```bash
# Deploy all trees supported by the default OMTS CNC cell
# (machine_tending, open_cnc_door, close_cnc_door, open_vise, close_vise,
# open_gripper, close_gripper):
bazel run //tools/trees:omts_save_trees

# Deploy for Lab BB-01 (no CNC machine: machine_tending + open/close_gripper):
bazel run //tools/trees:omts_save_trees -- --config=configs/lab_bb_01/app_config.yaml

# Override tending-tree parameters:
bazel run //tools/trees:omts_save_trees -- --grasp_planner=moveit --num_cycles=0 --workpiece=banana
```

Existing processes with the same ID are deleted before saving so re-running
`//tools/trees:omts_save_trees` updates modified trees cleanly.
