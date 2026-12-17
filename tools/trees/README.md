# Behavior Tree Deployment (`tools/trees/`)

`//tools/trees:omts_save_trees` builds OMTS Behavior Trees and saves them onto
a running solution as Process Assets via `solution.processes.save()`. It does
not execute the trees.

Use the fully qualified Process Asset IDs when looking up saved trees:

- Tending cycle: `ai.intrinsic.omts.machine_tending`
- Gripper: `ai.intrinsic.omts.open_gripper`, `ai.intrinsic.omts.close_gripper`
- CNC door: `ai.intrinsic.omts.open_cnc_door`, `ai.intrinsic.omts.close_cnc_door`
- Vise: `ai.intrinsic.omts.open_vise`, `ai.intrinsic.omts.close_vise`

The tool always saves the tending and gripper trees. It saves the CNC door and
vise trees only if the cell config includes a `machine` section. IDs and
display names are defined in `TREES` in [`save_trees.py`](save_trees.py).

## Save Trees

Use the config that matches the running solution. The default address is
`localhost:17080`; pass `--address` to override it.

```bash
# Save all trees for the default OMTS CNC cell:
bazel run //tools/trees:omts_save_trees

# Save the tending and gripper trees for Lab BB-01:
bazel run //tools/trees:omts_save_trees -- --config=configs/lab_bb_01/app_config.yaml

# Save a three-cycle tending tree for the default cell:
bazel run //tools/trees:omts_save_trees -- --num_cycles=3
```

For `--workpiece=banana`, first follow the
[Lab BB-01 demo workpiece setup](../../src/grasping/README.md#demo-workpieces-lab-bb-01)
to deploy the banana in simulation and register its pose estimator. Then pass
both `--config=configs/lab_bb_01/app_config.yaml` and `--workpiece=banana`.

Replacement is not atomic: the tool deletes any existing Process Asset with
the same ID before saving the new tree. If the save fails after deletion, the
previous asset is not restored. The tool does not remove assets for trees
omitted by the selected config.

## Run a Saved Tree

List the saved Process Assets to confirm that the tree is available:

```bash
inctl asset list --address=localhost:17080 --asset_types=process
```

In a Python environment or Jupyter notebook with the Intrinsic Solution
Building Library (SBL) available, connect to the same address and pass the
fully qualified Process Asset ID to the Executive:

```python
from intrinsic.solutions import deployments

solution = deployments.connect(address="localhost:17080")
solution.executive.run("ai.intrinsic.omts.open_gripper")
```

`executive.run()` loads the installed tree and waits for it to finish.
Replace `ai.intrinsic.omts.open_gripper` with any fully qualified Process
Asset ID installed on the connected solution. The saved tending tree uses
the cycle count selected when it was saved. `inctl process set` only stages
a tree in the Executive; it does not start execution.
