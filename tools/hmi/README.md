# HMI Service (`tools/hmi/`)

Serves the OMTS HMI frontend and its HTTP/JSON API for running installed
Process Assets and controlling ICON.

## Frontend Tests

Run `bazel test //tests/unit:test_hmi_frontend` from the repository root.
The suite also runs with `bazel test //tests/...`. It uses Bazel's Node.js
toolchain and needs no browser, deployed HMI, or robot.

## Deploy

Build and install separately; the HMI is not included in `omts_solution`.
Use a confirmed simulation with the required Process Assets already published.

```bash
bazel build //tools/hmi:hmi_service
inctl asset install bazel-bin/tools/hmi/hmi_service.bundle.tar \
  --policy=update_compatible --address=localhost:17080
inctl service add ai.intrinsic.omts_hmi --name=hmi --address=localhost:17080
```

On updates, run only the first two commands. Alternatively, use the Bash wrapper:

```bash
./tools/hmi/deploy.sh --address=localhost:17080 --create
```

Omit `--create` when `hmi` already exists. Errors are not suppressed or retried.
Deploy when idle: updates may restart HMI, and Core compatibility does not
guarantee HTTP API compatibility.
Hosting requires Intrinsic's RuntimeContext for the HTTP port and ingress
prefix; there is no standalone hosting mode.

```bash
BASE=http://localhost:17080/ext/services/hmi
curl -H 'Content-Type: application/json' \
  -d '{"process_id":"ai.intrinsic.omts.open_gripper"}' \
  "$BASE/api/execute"
curl "$BASE/api/state"
```

| Route | Request / purpose |
|---|---|
| `GET /` | Panel page served from `index.html`; siblings are `app.js`, `style.css`, and optional `logo.svg`/`logo.png` — no separate `/index.html` route |
| `GET /api/state` | Operation, speed, ICON status, and observation errors |
| `GET /api/processes` | `{"process_ids": [...]}` sorted installed Process Asset IDs |
| `POST /api/execute` | `{"process_id":"ai.intrinsic.omts.open_gripper"}` |
| `POST /api/stop` | `{}` |
| `POST /api/speed` | `{"percent":12.5}`; finite numeric percentage, validated by ICON |
| `POST /api/clear-faults` | `{}` |

## Behavior

- Start/Stop are cell-wide, including runs started by other clients. Start
  replaces only a terminal run; multiple operations are a conflict.
- Acknowledgement is not completion: poll `/api/state` until terminal.
  Stop is cooperative cancellation, not an emergency stop or recovery.
- A rejected Stop returns 409 with `code: "STOP_NOT_REQUESTED"`; this request
  did not send cancellation. Inspect state before trying again.
- Unavailable readings are `null`, identified independently by
  `errors.executive`, `errors.speed`, and `errors.icon`.
- Errors contain `error` and optionally `code`. `SPEED_SET_FAILED` means the
  write RPC failed and the resulting speed may be unknown.
  `SPEED_READBACK_FAILED` means the write succeeded but readback failed.
  Do not automatically retry timed-out commands or failed readbacks.
- Clear Faults attempts recovery once; it does not enable ICON or resume a run.
- There is no execution allowlist: any installed Process Asset can be requested.
  The panel's fixed buttons are convenience, not authorization. The API is
  unauthenticated, for a trusted cell network only. Browser POSTs must use the
  same origin; CORS is not enabled.

Startup and shutdown do not execute or cancel processes or change ICON.

## Optional Solution Integration

In root `BUILD`, add `//tools/hmi:hmi_service` to `omts_solution.assets`
and `:hmi` to its `instances`, then define:

```starlark
intrinsic_asset_instance(
    name = "hmi",
    asset = "ai.intrinsic.omts_hmi",
    instance_name = "hmi",
)
```

Root `BUILD` already loads this rule and `imported_asset_bundle`. For a prebuilt
bundle, supply its tarball and matching manifest alongside the consuming `BUILD`
(example filenames below):

```starlark
imported_asset_bundle(
    name = "hmi_asset",
    bundle = ":hmi_service.bundle.tar",
    manifest = ":hmi_service_manifest.textproto",
)
```

Use `:hmi_asset` instead of `//tools/hmi:hmi_service` in `assets`; keep the
same `:hmi` instance. The native source target already provides asset metadata
and needs no import wrapper. These are opt-in instructions, not default wiring.
