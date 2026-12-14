#!/usr/bin/env bash
set -euo pipefail

workspace="$(cd "$(dirname "$0")/.." && pwd)"
context=rancher-desktop
modules=(gateway-service inventory-service payment-service)

if [[ $# -ne 0 ]]; then
  echo 'Usage: scripts/import-images.sh (run build-all.sh first; only Rancher Desktop with Moby/Docker is supported)' >&2
  exit 2
fi
for module in "${modules[@]}"; do
  [[ -f "$workspace/$module/target/$module-0.1.0-SNAPSHOT.jar" && -f "$workspace/$module/Dockerfile" ]] || {
    echo "Missing JAR or Dockerfile for $module; run scripts/build-all.sh first." >&2
    exit 1
  }
done

# Explicit Docker context, and no DOCKER_HOST/DOCKER_CONTEXT fallback to another daemon.
unset DOCKER_HOST DOCKER_CONTEXT
engine=(docker --context "$context")
[[ "$("${engine[@]}" info --format '{{.OSType}}/{{.Architecture}}')" =~ ^linux/(aarch64|arm64)$ ]] || {
  echo 'A running Rancher Desktop ARM64 Moby/Docker engine is required. This script does not switch runtimes or Docker contexts.' >&2
  exit 1
}
for module in "${modules[@]}"; do
  image="greptimedb-demo/$module:local"
  "${engine[@]}" build --platform linux/arm64 --pull=false \
    -t "$image" -f "$workspace/$module/Dockerfile" \
    --build-arg "JAR_FILE=target/$module-0.1.0-SNAPSHOT.jar" "$workspace/$module"
  [[ "$("${engine[@]}" image inspect --format '{{.Os}}/{{.Architecture}}' "$image")" == linux/arm64 ]]
done
