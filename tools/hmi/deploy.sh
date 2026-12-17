#!/usr/bin/env bash
set -euo pipefail

address=localhost:17080
create=false
while (($#)); do
  case "$1" in
    -h|--help)
      printf 'Usage: %s [--address HOST:PORT] [--create]\nBuild and install/update HMI (default: localhost:17080).\nUse --create to add the service instance on first installation.\n' "$0"
      exit 0
      ;;
    --address)
      if (($# < 2)); then
        echo "Missing --address value." >&2
        exit 2
      fi
      address=$2
      shift 2
      ;;
    --address=*)
      address=${1#*=}
      shift
      ;;
    --create)
      create=true
      shift
      ;;
    *)
      printf 'Unknown argument: %s\n' "$1" >&2
      exit 2
      ;;
  esac
done
if [[ -z "${address//[[:space:]]/}" || "$address" == -* ]]; then
  echo "A nonempty --address HOST:PORT is required." >&2
  exit 2
fi
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"
bazel build //tools/hmi:hmi_service
inctl asset install "$REPO_ROOT/bazel-bin/tools/hmi/hmi_service.bundle.tar" \
  --policy=update_compatible --address="$address"
if "$create"; then
  inctl service add ai.intrinsic.omts_hmi --name=hmi --address="$address"
fi
printf 'Deployment commands completed. Check readiness: http://%s/ext/services/hmi/api/state\n' "$address"
