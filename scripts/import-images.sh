#!/usr/bin/env bash
set -euo pipefail

workspace="$(cd "$(dirname "$0")/.." && pwd)"
context=rancher-desktop
modules=(gateway-service inventory-service payment-service)

if [[ $# -ne 0 ]]; then
  echo '用法：scripts/import-images.sh（先执行 build-all.sh；仅支持 Rancher Desktop 的 Moby/Docker）' >&2
  exit 2
fi
for module in "${modules[@]}"; do
  [[ -f "$workspace/$module/target/$module-0.1.0-SNAPSHOT.jar" && -f "$workspace/$module/Dockerfile" ]] || {
    echo "缺少 $module 的 JAR 或 Dockerfile；请先执行 scripts/build-all.sh。" >&2
    exit 1
  }
done

# Explicit Docker context, and no DOCKER_HOST/DOCKER_CONTEXT fallback to another daemon.
unset DOCKER_HOST DOCKER_CONTEXT
engine=(docker --context "$context")
[[ "$("${engine[@]}" info --format '{{.OSType}}/{{.Architecture}}')" =~ ^linux/(aarch64|arm64)$ ]] || {
  echo '需要运行中的 Rancher Desktop Moby/Docker arm64 引擎。不自动切换 runtime 或 Docker context。' >&2
  exit 1
}
for module in "${modules[@]}"; do
  image="greptimedb-demo/$module:local"
  "${engine[@]}" build --platform linux/arm64 --pull=false \
    -t "$image" -f "$workspace/$module/Dockerfile" \
    --build-arg "JAR_FILE=target/$module-0.1.0-SNAPSHOT.jar" "$workspace/$module"
  [[ "$("${engine[@]}" image inspect --format '{{.Os}}/{{.Architecture}}' "$image")" == linux/arm64 ]]
done
