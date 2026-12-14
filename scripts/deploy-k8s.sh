#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

workspace="$(cd "$(dirname "$0")/.." && pwd)"
namespace=greptime-allinone-demo
context=rancher-desktop
release=greptime
operator_ns=greptime-allinone-operator
operator_release=greptime-demo-operator
operator_deployment=$operator_release-greptimedb-operator
adapter="$workspace/deploy/greptime"
cache="$workspace/.chart-cache"
verify=(python3 "$adapter/verify-deploy.py")
k=(kubectl --context "$context" --namespace "$namespace" --request-timeout=30s)

fail() { printf '部署阻塞：%s\n' "$1" >&2; exit 1; }
usage() {
  printf '%s\n' '用法：scripts/deploy-k8s.sh [--preflight | --render-base | --render-community | --install-operator | --init-secrets | --deploy-etcdkeeper | --deploy]' \
    '--deploy-etcdkeeper：仅部署只读 etcdkeeper；需要已运行的 Demo etcd 和本机 Docker。' \
    '默认 --preflight：检查 Kustomize 和固定社区 Chart 的渲染；缺缓存时下载公开发行包，不改集群。' \
    '--render-base / --render-community：输出对应清单，不改集群。' \
    '--install-operator：在健康的 rancher-desktop 集群安装官方社区 Operator 与 CRD（集群级），不覆盖既有 CRD 或 Operator。' \
    '--init-secrets：生成五个本地 Demo Secret，不输出值；不覆盖现有 Secret。' \
    '--deploy：部署社区集群与应用；要求 Operator、Secret 和当前源码的 Java 21 镜像就绪。'
}

[[ $# -le 1 ]] || { usage >&2; exit 2; }
mode=${1:---preflight}
case "$mode" in
  --help|-h) usage; exit 0 ;;
  --preflight|--render-base|--render-community|--install-operator|--init-secrets|--deploy-etcdkeeper|--deploy) ;;
  *) usage >&2; exit 2 ;;
esac

command -v kubectl >/dev/null || fail '缺少 kubectl。'
check_cluster() {
  [[ "$(kubectl config current-context)" == "$context" ]] || fail '当前 Kubernetes context 不是 rancher-desktop；不会自动切换。'
  "${k[@]}" get --raw=/readyz >/dev/null 2>&1 || fail 'Rancher Desktop Kubernetes /readyz 未通过；未执行集群变更。'
  local nodes
  nodes="$("${k[@]}" get nodes -o jsonpath='{range .items[*]}{.status.nodeInfo.architecture}{" "}{.status.nodeInfo.containerRuntimeVersion}{"\n"}{end}')"
  [[ "$nodes" == 'arm64 docker://'* && "$nodes" != *$'\n'* ]] || fail '仅支持单节点 Rancher Desktop ARM64 Moby/Docker。'
}
case "$mode" in --install-operator|--init-secrets|--deploy-etcdkeeper|--deploy) check_cluster ;; esac

prepare_etcdkeeper() (
  unset DOCKER_HOST DOCKER_CONTEXT
  local image=greptimedb-demo/etcdkeeper:v0.7.8-ro.1 base_image=nginx:1.27.5-alpine
  local archive=etcdkeeper-v0.7.8-linux_arm64.tar.gz work actual
  if [[ "$(docker --context "$context" image inspect --format '{{.Os}}/{{.Architecture}}' "$image" 2>/dev/null)" == linux/arm64 ]]; then
    return 0
  fi
  work=$(mktemp -d "$workspace/.etcdkeeper-build.XXXXXXXX")
  trap 'rm -rf -- "$work"' EXIT
  curl -fsSL --max-time 90 "https://github.com/evildecay/etcdkeeper/releases/download/v0.7.8/$archive" -o "$work/$archive"
  actual=$(shasum -a 256 < "$work/$archive")
  [[ ${actual%% *} == d0965a8e8d77432b9991c91f3b7e5a0673b3bb658274bf992a6751fecb44c117 ]] || fail 'etcdkeeper ARM64 发行包摘要不匹配。'
  if [[ "$(docker --context "$context" image inspect --format '{{.Os}}/{{.Architecture}}' "$base_image" 2>/dev/null)" != linux/arm64 ]]; then
    docker --context "$context" pull --platform linux/arm64 "$base_image"
  fi
  printf 'FROM %s\nADD %s /opt/etcdkeeper/\nRUN chmod -R go-w /opt/etcdkeeper && chmod 0555 /opt/etcdkeeper/etcdkeeper\n' "$base_image" "$archive" |
    docker --context "$context" build --progress=plain --pull=false --platform linux/arm64 -t "$image" -f - "$work"
)

if [[ "$mode" == --init-secrets ]]; then
  "${k[@]}" apply -f "$workspace/deploy/base/00-namespace.yaml" >/dev/null
  python3 "$adapter/init-secrets.py"
  exit 0
fi

if [[ "$mode" != --install-operator ]]; then
  python3 -c 'import tomllib, yaml' >/dev/null 2>&1 || fail '部署检查需要 Python 3.11+ 和 PyYAML。'
  base="$(kubectl kustomize "$workspace/deploy/base")"
  printf '%s\n' "$base" | "${verify[@]}" base
  if [[ "$mode" == --render-base ]]; then printf '%s\n' "$base"; exit 0; fi
fi

deploy_etcdkeeper() {
  printf '%s\n' "$base" | "${verify[@]}" etcdkeeper | "${k[@]}" apply --dry-run=server --validate=strict -f - >/dev/null
  printf '%s\n' "$base" | "${verify[@]}" etcdkeeper | "${k[@]}" apply -f -
  "${k[@]}" rollout status deployment/etcdkeeper --timeout=120s
}

if [[ "$mode" == --deploy-etcdkeeper ]]; then
  "${k[@]}" rollout status deployment/etcd --timeout=30s
  prepare_etcdkeeper
  deploy_etcdkeeper
  exit 0
fi

chart_path() {
  local name=$1 expected=$2 path="$cache/$1.tgz" tmp actual
  mkdir -p "$cache"
  if [[ ! -f "$path" ]]; then
    tmp=$(mktemp "$cache/.chart.XXXXXXXX")
    if ! curl -fsSL --max-time 90 "https://github.com/GreptimeTeam/helm-charts/releases/download/$name/$name.tgz" -o "$tmp"; then
      rm -f "$tmp"
      fail "无法下载官方 Chart：$name。"
    fi
    actual=$(shasum -a 256 < "$tmp")
    if [[ ${actual%% *} != "$expected" ]]; then rm -f "$tmp"; fail "Chart 摘要不匹配：$name。"; fi
    mv "$tmp" "$path"
  fi
  actual=$(shasum -a 256 < "$path")
  [[ ${actual%% *} == "$expected" ]] || fail "Chart 缓存摘要不匹配：$name。"
  printf '%s\n' "$path"
}

command -v helm >/dev/null || fail '缺少 Helm。'
if [[ "$mode" == --install-operator ]]; then
  op=(kubectl --context "$context" --namespace "$operator_ns" --request-timeout=30s)
  existing=$("${op[@]}" get "deployment/$operator_deployment" --ignore-not-found -o name)
  if [[ -z "$existing" ]]; then
    crds=$("${k[@]}" get crd --ignore-not-found greptimedbclusters.greptime.io greptimedbstandalones.greptime.io -o name)
    [[ -z "$crds" ]] || fail '已存在 GreptimeDB CRD；不会覆盖或接管，请先核对既有 Operator。'
    chart=$(chart_path greptimedb-operator-1.3.0 8e9def2b500e1bdc950a4c4f3ab1b8618495c9e22ba0400b33a2bd82cf4510b6)
    helm install "$operator_release" "$chart" --namespace "$operator_ns" --create-namespace --kube-context "$context" --wait --timeout 4m
  fi
  "${op[@]}" rollout status "deployment/$operator_deployment" --timeout=90s
  "${k[@]}" wait --for=condition=Established customresourcedefinition/greptimedbclusters.greptime.io --timeout=30s
  exit 0
fi

chart=$(chart_path greptimedb-cluster-1.3.5 6f86a8decec519a0527aa7f4724d17cdbaf0437913def97d34556f835a067ede)
args=(-f "$adapter/values.yaml"
      --set-file "meta.configData=$adapter/config/meta.toml"
      --set-file "datanode.configData=$adapter/config/datanode.toml")
rendered=$(helm template "$release" "$chart" --namespace "$namespace" --no-hooks "${args[@]}")
printf '%s\n' "$rendered" | "${verify[@]}" chart
case "$mode" in
  --render-community) printf '%s\n' "$rendered"; exit 0 ;;
  --preflight) printf '社区 Chart 1.3.5（GreptimeDB v1.3.2）与基础清单渲染校验通过；未部署。\n'; exit 0 ;;
esac

"${k[@]}" get storageclass local-path -o name >/dev/null
"${k[@]}" wait --for=condition=Established customresourcedefinition/greptimedbclusters.greptime.io --timeout=30s >/dev/null || fail '先运行 --install-operator。'
op=(kubectl --context "$context" --namespace "$operator_ns" --request-timeout=30s)
operator_image=$("${op[@]}" get "deployment/$operator_deployment" -o jsonpath='{.spec.template.spec.containers[?(@.name=="greptimedb-operator")].image}')
[[ "$operator_image" == docker.io/greptime/greptimedb-operator:v1.3.0 ]] || fail 'Operator 镜像不是固定版本 v1.3.0。'
"${op[@]}" rollout status "deployment/$operator_deployment" --timeout=90s
"${k[@]}" get secret rustfs-admin greptime-rustfs-s3 greptime-frontend-auth greptime-client greptime-grafana -o name >/dev/null || fail '先运行 --init-secrets 或按相同命名手动准备 Secret。'

unset DOCKER_HOST DOCKER_CONTEXT
for module in gateway-service inventory-service payment-service; do
  [[ "$(docker --context "$context" image inspect --format '{{.Os}}/{{.Architecture}}' "greptimedb-demo/$module:local" 2>/dev/null)" == linux/arm64 ]] ||
    fail "缺少本地 ARM64 应用镜像 $module；先运行 scripts/build-all.sh 和 scripts/import-images.sh。"
done
printf '%s\n' "$rendered" | "${k[@]}" apply --dry-run=server --validate=strict -f - >/dev/null
local_image() {
  local original=$1 replacement=$2
  if [[ "$(docker --context "$context" image inspect --format '{{.Os}}/{{.Architecture}}' "$original" 2>/dev/null)" != linux/arm64 &&
        "$(docker --context "$context" image inspect --format '{{.Os}}/{{.Architecture}}' "$replacement" 2>/dev/null)" == linux/arm64 ]]; then
    sed "s|image: $original\$|image: $replacement|"
  else
    cat
  fi
}
if [[ "$(docker --context "$context" image inspect --format '{{.Os}}/{{.Architecture}}' docker.io/rustfs/rustfs:1.0.7 2>/dev/null)" != linux/arm64 &&
      "$(docker --context "$context" image inspect --format '{{.Os}}/{{.Architecture}}' greptime-demo/rustfs:v1.0.7-local 2>/dev/null)" == linux/arm64 &&
      "$(docker --context "$context" image inspect --format '{{.Os}}/{{.Architecture}}' greptime-demo/rustfs:v1.0.7-ca 2>/dev/null)" != linux/arm64 ]]; then
  printf 'FROM greptime-demo/rustfs:v1.0.7-local\nCOPY --from=greptimedb-demo/gateway-service:local /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt\nENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt\n' | docker --context "$context" build --pull=false --platform linux/arm64 -q -t greptime-demo/rustfs:v1.0.7-ca -f - "$adapter" >/dev/null
fi
printf '%s\n' "$base" | "${verify[@]}" infra | local_image docker.io/rustfs/rustfs:1.0.7 greptime-demo/rustfs:v1.0.7-ca | "${k[@]}" apply -f -
for service in rustfs etcd; do
  "${k[@]}" rollout status "deployment/$service" --timeout=300s
done
printf '%s\n' "$base" | "${verify[@]}" s3-init | local_image docker.io/rustfs/rc:v0.1.38 greptime-demo/rustfs-bootstrap:rc-0.1.38 | "${k[@]}" apply -f -
"${k[@]}" wait --for=condition=complete job/rustfs-init --timeout=200s
"${k[@]}" exec deployment/etcd -- /usr/local/bin/etcdctl --endpoints=http://127.0.0.1:2379 endpoint health
helm upgrade --install "$release" "$chart" --namespace "$namespace" --kube-context "$context" --skip-crds --no-hooks "${args[@]}"
"${k[@]}" wait --for=jsonpath='{.status.clusterPhase}'=Running "greptimedbcluster/$release" --timeout=420s
"${k[@]}" get svc/greptime-frontend -o json | "${verify[@]}" frontend
"${k[@]}" rollout status statefulset/greptime-datanode --timeout=180s
{ "${k[@]}" get statefulset/greptime-datanode -o json; printf '\n---\n';
  "${k[@]}" get pods -l demo.greptime.io/role=datanode -o json; printf '\n---\n';
  "${k[@]}" get pvc wal-greptime-datanode-0 wal-greptime-datanode-1 -o json; } | "${verify[@]}" datanodes
local_image docker.io/library/python:3.13.18-alpine3.23 greptime-demo/python:3.13-local < "$adapter/07-init-ops.yaml" | "${k[@]}" apply -f -
"${k[@]}" wait --for=condition=complete job/greptime-init-ops --timeout=135s
printf '%s\n' "$base" | "${verify[@]}" large-dashboard | "${k[@]}" apply --server-side --field-manager=rustfs-dashboards -f -
printf '%s\n' "$base" | "${verify[@]}" apps | local_image docker.io/library/python:3.13.18-alpine3.23 greptime-demo/python:3.13-local | "${k[@]}" apply -f -
for deployment in otel-collector component-log-collector rustfs-telemetry business-pod-exporter gateway-service inventory-service payment-service grafana; do
  "${k[@]}" rollout status "deployment/$deployment" --timeout=300s
done
prepare_etcdkeeper
deploy_etcdkeeper
printf '社区集群部署完成；按 README 建立回环端口转发并运行 scripts/verify-e2e.sh。\n'
