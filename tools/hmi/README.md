# HMI Service (`tools/hmi/`)

`//tools/hmi:server` exposes an HTTP/JSON API for running published OMTS Process
Assets and controlling ICON. It does not publish trees or provide a frontend.
Use a running simulation with the matching processes already saved, for example
using `//tools/trees:omts_save_trees` from the tree-publication contribution.

Action IDs, labels, and Process Asset targets are defined in
[`config.py`](config.py). The OMTS catalog contains door, vise, and gripper
open/close actions plus `tending`. The lab catalog contains only gripper
open/close and `tending`. Keep these targets aligned with the publisher's IDs.

## Usage

The default Core address is `localhost:17080`; pass `--address` to override it.
The local HTTP listener defaults to `127.0.0.1:8080`.

```bash
# Run the API for the default OMTS cell:
bazel run //tools/hmi:server

# Run the API for Lab BB-01:
bazel run //tools/hmi:server -- --setup=lab_bb_01
```

Send requests against a confirmed simulator:

```bash
BASE=http://127.0.0.1:8080
curl "$BASE/api/config"
curl -H 'Content-Type: application/json' -d '{"action":"open_gripper"}' \
  "$BASE/api/execute"
curl "$BASE/api/state"
```

| Route | Request / purpose |
|---|---|
| `GET /api/config` | Action IDs, labels, targets, and speed presets |
| `GET /api/state` | Operation, speed, ICON status, and observation errors |
| `POST /api/execute` | `{"action":"open_gripper"}` |
| `POST /api/stop` | `{}` |
| `POST /api/speed` | `{"percent":10}`; allowed presets: 5, 10, 30, 50, 100 |
| `POST /api/clear-faults` | `{}` |

## Service Bundle

Build separately; the HMI is not included in `omts_solution`:

```bash
bazel build //tools/hmi:hmi_service
bazel build //tools/hmi:hmi_service --//:setup=lab_bb_01
```

Install asset `ai.intrinsic.omts_hmi` and instantiate it separately using Core's
asset/service tooling. With instance name `hmi`, the API is reachable at
`http://localhost:17080/ext/services/hmi/`. The packaged profile is selected at
build time; Core's RuntimeContext supplies the HTTP port and ingress prefix.

Start acknowledgement is not completion: poll `/api/state` until terminal.
Unavailable observations are `null`, with details in `errors`; do not assume
idle or automatically retry a timed-out command. Errors use `{"error":"..."}`.
Stop requests cooperative cancellation, not an emergency stop or recovery.

The API is unauthenticated: use only on a trusted cell network and keep the local
listener on loopback. Startup does not execute trees or change ICON state.
