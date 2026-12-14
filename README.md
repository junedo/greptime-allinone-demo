# GreptimeDB All-in-One Demo

这是一个可在本机复验的可观测性 Demo：**用 Grafana 发现下单异常，再用 GreptimeDB 把它追到具体请求、服务和失败的 Span**。`gateway-service` 编排下单，`inventory-service` 预留库存，`payment-service` 模拟扣款和重试。三类业务信号、五个组件的运行日志以及基础设施指标都保存在同一个 GreptimeDB 社区版集群中。

[为什么用 GreptimeDB](#greptimedb-带来的可观测性优势) · [架构与存储](#架构与存储边界) · [构建与部署](#构建与部署) · [运行与复验](#运行与复验) · [实测结果](#实测结果) · [HTML 数据盘点报告](greptimedb-data-report.html) · [HTML 技术架构与原理分析](greptimedb-architecture-analysis.html)

## GreptimeDB 带来的可观测性优势

| 优势 | 在本项目里如何体现 |
|---|---|
| **三信号共用一个查询与持久化后端** | 指标、日志和 Trace 各有表或库，但统一由 GreptimeDB 存储。Grafana 通过 PromQL 看趋势、用 SQL 查明细；本 Demo 不需要另部署 Loki、Tempo 或独立的长期指标库。OpenTelemetry Collector 仍负责采集，RustFS 侧的 Prometheus 仍负责抓取、短期缓冲和规则计算。 |
| **从异常趋势下钻到具体 Span** | 先用 PromQL 看失败率，再用 SQL 按 UTC 30 秒桶、服务和场景并排查看指标增量、Span 耗时和终态事件；点进 Trace 后，用 `trace_id + span_id` 精确定位失败的支付尝试，不把同一请求的所有日志挂到每个 Span。 |
| **指标与原始记录可以独立对账** | 用网关终态事件统计已观测到的订单数，用 Trace 分析调用链与尾延迟，用计数器差分看吞吐。三者可以相互核对，但采样点、支付尝试和订单终态不是同一个计数单位。 |
| **保留现有采集和仪表盘习惯** | 应用和 RustFS 保留 OTLP，运维侧沿用 Prometheus 抓取/Remote Write，Grafana 可继续用现有 PromQL 面板，并以 SQL 查询日志、Trace 和 Region 元数据。 |
| **业务和基础设施能在同一处排查** | 应用日志带可用的 Trace ID、Span ID 和 Pod 元数据；同时可查业务 Pod/JVM、etcd、RustFS、GreptimeDB Region/WAL 等信号，判断问题更像是业务失败、基础设施异常还是采集缺测。 |

这些是本地 Demo 已验证的查询与排查能力，不是性能、成本、零丢失或高可用承诺。同库自监控也有代价：GreptimeDB 完全停机时，不能只依赖集群内的看板告警。

## 架构与存储边界

```text
业务请求：网关先调用库存，再调用支付；两次 HTTP 调用都传播 W3C Trace Context
  三个应用 OTLP ──→ 主 otel-collector ───────────────→ public：应用指标、业务事件、Trace
  三应用 / etcd 容器日志 ──→ component-log-collector ─┐
  RustFS OTLP 日志 ────────→ rustfs-telemetry ─────────┴→ public.demo_component_logs
  GreptimeDB / etcd / Collector / 业务 Pod 指标 ──→ 主 otel-collector ──→ ops
  RustFS OTLP 指标 ──→ rustfs-telemetry ──→ 同 Pod Prometheus ──Remote Write──→ rustfs

Grafana ── SQL / PromQL ──→ GreptimeDB Frontend × 1
                              ├─ Metasrv × 1 → 专用 etcd
                              └─ Datanode × 2 → 各自的 Local WAL PVC + 共享 RustFS S3
```

部署目标是单节点 ARM64 Rancher Desktop（Moby/Docker、Kubernetes），命名空间为 `greptime-allinone-demo`。实测组件为 JDK 21、Spring Boot `3.3.5`、OpenTelemetry Collector `0.107.0`、GreptimeDB 社区版 `v1.3.2`、RustFS `1.0.7`、etcd `3.6.11-0` 和 Grafana `11.4.0`。

| 状态 | 存储位置 |
|---|---|
| 已刷盘的三信号表数据（Parquet SST）与 Region manifest | 共享 RustFS S3：桶 `greptime-allinone-demo`，前缀 `greptime/`。RustFS 自身是单副本，使用 10 GiB `rustfs-data` PVC。 |
| 尚未刷盘的已确认写入 | 每个 Datanode 独立的 5 GiB RWO `/wal` PVC，`raft_engine`，`sync_write = true` |
| Datanode 本地数据目录 | 每个 Datanode 独立的 2 GiB PVC，挂载到 `/data/greptimedb`，不是 RustFS 对象数据的副本 |
| Catalog、表定义、Region 路由 | 专用 2 GiB `etcd-data` PVC，不复用 Kubernetes 控制平面的存储 |
| 容器日志读取偏移和发送队列 | `component-log-state`（512 MiB PVC），与 GreptimeDB 表数据分开 |

两个 Datanode 用于验证 Region 分布，不复制本地 WAL。关闭 Region 自动接管：进程崩溃后由原 Datanode 挂载原 PVC 回放；WAL 盘永久丢失时，未刷入 RustFS 的数据可能丢失。**不验证主机级高可用、跨节点故障接管或仅凭 S3 恢复整个集群。**

## 数据存在哪里

| 库 / 表 | 内容与来源 |
|---|---|
| `public.demo_traces` | 三应用 OTLP Span，使用 `greptime_trace_v1`，保留父子关系、服务、场景和纳秒耗时。 |
| `public.demo_logs` | 网关和支付主动发送的结构化 OTLP 业务事件，例如 `checkout.failed`、`payment.attempt.failed`；库存服务有 Span 和容器日志，但不发这类业务事件。 |
| `public.demo_component_logs` | 三应用和 etcd 的容器标准输出（`log_source=container`），以及 RustFS 原生运行日志（`log_source=otlp`）。 |
| `public` 指标表 | 下单、库存、支付、HTTP、JVM 等 OTLP 指标，例如 `demo_checkout_requests_total`。 |
| `ops` | GreptimeDB、主 Collector、专用 etcd 和业务 Pod 的 Prometheus 指标。 |
| `rustfs` | RustFS 原生指标与 Prometheus 记录规则结果；RustFS 日志不写这个库。 |

[组件日志采集器](deploy/base/20-collector.yaml)只匹配本 Demo 的四个容器，回采节点仍保留的日志，再跟踪新增内容。它以 root 只读挂载 Moby 日志路径、不挂 Docker socket，使用独立 PVC 保存读取偏移和发送队列。其他容器运行时或多节点部署需重新适配。RustFS 通过[专用 Collector](deploy/base/rustfs-rules/collector.yaml)导出 `INFO` 及以上运行日志，不回采开启 OTLP 之前的历史。

## 三信号怎么关联

| 查询 | 关联方式 | 用途 |
|---|---|---|
| [Trace 与日志](sql/01_trace_logs.sql) | 用 `trace_id` 选出请求，再用 `trace_id + span_id` 精确关联 | 对应哪次支付尝试失败、哪次成功，不把同一请求的所有日志关联到每个 Span |
| [三信号时间桶](sql/02_three_signals.sql) | 各信号先独立聚合，再按 UTC 30 秒桶、服务、场景 JOIN | 在同一视图查看指标增量、链路耗时和失败日志；累计指标先计算增量，区分零和缺测 |
| [桶内 Trace](sql/03_bucket_traces.sql) | 从选中的时间桶按服务和场景找到 Trace ID | Grafana 从异常桶继续下钻到实际 Span 和对应日志 |

这些查询里的日志指 `demo_logs` 业务事件。时间桶只表示时间和维度上的关联，不表示指标样本与单次请求一一对应，也不证明因果。精确关联仍以 Trace ID 和 Span ID 为准。

## 项目结构

| 目录或入口 | 职责 |
|---|---|
| `gateway-service/`、`inventory-service/`、`payment-service/` | 下单编排、库存预留和支付模拟 |
| `common/`、`pom.xml` | 共享模型、请求上下文和 Maven 多模块构建 |
| `deploy/base/`、`deploy/greptime/` | Kustomize 基础资源、GreptimeDB 社区 Helm values、本地 WAL、RustFS 与 etcd 配置 |
| `sql/`、`grafana/generate.py` | 真实验收查询、SQL 测试夹具及 Grafana 清单生成 |
| `scripts/deploy-k8s.sh`、`scripts/verify-e2e.sh` | 部署前置检查、安装和端到端验收 |

## 构建与部署

需要 JDK 21、Maven、Python 3.11+ 和 PyYAML，以及 `kubectl`、Helm、Docker。以下构建和静态校验不改动 Kubernetes：

```bash
JAVA_HOME=/opt/homebrew/opt/openjdk@21 ./scripts/build-all.sh
python3 -B -m unittest discover -s sql/fixtures -v
python3 -B grafana/generate.py --check
./scripts/deploy-k8s.sh --preflight
```

Java 测试覆盖原生 OTLP 关联 ID、支付重试 Span 和累计指标。SQL 夹具用 SQLite 做离线语义回归，不替代真实 GreptimeDB 执行验证。修改查询模板或面板定义后，运行 `python3 -B grafana/generate.py` 同步 `deploy/base/40-grafana.yaml`。

先准备三个应用的本地 ARM64 镜像，再部署社区版集群：

```bash
docker --context rancher-desktop pull --platform linux/arm64 eclipse-temurin:21-jre
./scripts/import-images.sh
kubectl --context rancher-desktop get --raw=/readyz
./scripts/deploy-k8s.sh --install-operator
./scripts/deploy-k8s.sh --init-secrets
./scripts/deploy-k8s.sh --deploy
```

- 部署脚本使用集群 Chart `1.3.5` 和 Operator Chart `1.3.0`，从官方发行渠道下载并校验 SHA-256，无需企业许可证、私仓或订阅。`--install-operator` 安装具有集群级权限的官方 Operator 和 CRD，不覆盖已有 CRD。
- `--init-secrets` 生成 Demo 本地凭据，不打印或覆盖已有 Secret。不要把凭据写入源码、日志或终端历史。
- 若 `/readyz` 失败，先恢复 Rancher Desktop Kubernetes；脚本不会切换上下文、重启或重置集群。若出现 `ImagePullBackOff`，先检查事件和同版本 ARM64 镜像是否已拉取，不用 `latest` 替换固定版本。

## 运行与复验

在一个终端打开全部本地控制台和诊断入口：

```bash
python3 -B scripts/port-forward-consoles.py
```

脚本仅绑定 `127.0.0.1`，从首选端口开始自动跳过占用，输出实际访问地址，不停止占用端口的进程。请打开输出中的 **「网关首页（使用实际端口）」**，该链接会让网关首页的 Grafana 和 GreptimeDB 跳转也使用本次分配的端口。按 `Ctrl-C` 关闭转发，不影响集群和数据。

| 组件 | 首选本机端口 | 入口 |
|---|---:|---|
| 网关、库存、支付 | `18080` / `18081` / `18082` | 网关 `/`；三个服务均提供 `/actuator/health` |
| Grafana | `13000` | `/login`，管理员密码来自 `greptime-grafana` Secret |
| GreptimeDB | `14000` | `/dashboard/`，连接 `public` 数据库的用户名和密码来自 `greptime-client` Secret |
| RustFS | `19001` / `19000` | 控制台 `/rustfs/console/`，管理员密钥来自 `rustfs-admin` Secret；S3 健康检查 `/health/ready` |
| 主 OTel Collector（`otel-collector`） | `14318` / `13133` / `18888` | OTLP/HTTP、健康接口 `/`、指标 `/metrics`；另外两套 Collector 不在端口转发清单中 |
| etcd | `12379` | `/health`；当前部署无独立 Web 控制台，详细状态用 `etcdctl endpoint status` |

发生端口冲突时，以脚本输出为准，并将验收脚本的 `GATEWAY_URL`、`GRAFANA_URL` 和 `GREPTIME_URL` 设为实际端口对应的基础 URL（不含路径或查询参数）。

在本机安全设置 `GREPTIME_USERNAME`、`GREPTIME_PASSWORD`；完整 Grafana API 检查还需 `GRAFANA_TOKEN` 或 `GRAFANA_ADMIN_PASSWORD`。首次联调可先用 `--first-slice` 跑正常和支付失败；完整验收会再验证慢库存、支付重试、三信号入库、两种 JOIN、Grafana 查询和自监控。

```bash
./scripts/verify-e2e.sh --first-slice
./scripts/verify-e2e.sh
```

### 从异常看板下钻，或按 ID 查历史 Trace

1. 打开脚本输出中的 Grafana 地址。从「下单 · 业务异常」进入「下单 · UTC 三信号时间桶」，点击 `payment_fail` 异常桶，再点 Trace ID。查正常订单时，从同页的「全部时间桶」选桶。下钻链接会保留时间范围。
2. 已有 Trace ID 时，可直接打开「下单 · Trace 与日志」（`/d/greptime-demo-trace/exact-trace`），粘贴完整的 32 位十六进制 ID，并把右上角改成**覆盖该 Span 的绝对时间范围（UTC）**。面板同时按 ID 和时间查询；默认 `Last 15 minutes` 查旧 ID 会显示 `No data`，不等于 Trace 不存在。
3. 不知道发生时间时，先在 GreptimeDB Dashboard 的 `public` 库用下面的只读 SQL 按 ID 查出时间。Grafana Trace 面板只关联 `demo_logs` 的业务事件；应用容器日志和 RustFS、etcd 运行日志请单独查询 `demo_component_logs`。

```sql
-- 替换为待查 Trace ID；这条 SQL 不套用 Grafana 的时间范围。
SELECT timestamp, service_name, span_name, span_id, parent_span_id,
       duration_nano / 1000000.0 AS duration_ms
FROM public.demo_traces
WHERE trace_id = 'cffb5abd9c2a4fb59ea2492f7ec69284'
ORDER BY timestamp, span_id;

-- 查看五个来源的日志覆盖与最新事件时间。
SELECT service_name, log_source, COUNT(*) AS records, MAX(timestamp) AS latest
FROM public.demo_component_logs
GROUP BY service_name, log_source
ORDER BY service_name;
```

示例 ID 来自本次实测快照，新部署不会自带这条数据；可用下单响应的 `X-Trace-Id` 替换。历史 `No data` 的复查案例见[实测结果](#实测结果)。

`./scripts/verify-e2e.sh --verify-rustfs` 和 `./scripts/verify-e2e.sh --verify-local-wal-recovery` **只列出人工验收步骤**，不会自动刷盘、终止进程或报告通过。普通停机请保留命名空间和 PVC，包括 RustFS、etcd、Datanode 数据与 WAL、组件采集器状态；停止端口转发不会删除任何数据。

## 业务模块运行全景

在 Grafana 的独立 **业务运行** 文件夹打开 **业务模块 · 运行全景**（`/d/greptime-demo-business-runtime`），可按网关、库存、支付筛选。业务和 Spring Boot Actuator / Micrometer 指标查询 `public` 库，包括各场景的吞吐、失败率、耗时、支付重试、库存、HTTP 状态码、Tomcat 会话、日志级别，以及 JDK 版本、堆和非堆、GC、缓冲池、平台线程、类加载和进程资源。支付尝试数不等于订单终态数；HTTP 延迟和业务 Timer 均按本项目的毫秒直方图显示，JVM 平台线程面板不是虚拟线程计数。

Pod 面板查询 `ops` 库：命名空间内的 `business-pod-exporter` 以只读权限访问 Pod API 和 Metrics API，仅导出三个业务模块，Collector 每 15 秒抓取。包括 Pod Ready、阶段、重启、容器 CPU / 内存工作集及 Request / Limit；三个业务容器未配置 CPU Limit，相关比例不计算。Metrics API 失败时，用量缺测而不是零，数据源健康面板会明确提示。无需改变 Java 服务或增加业务指标的采集副本。

## GreptimeDB 官方集群运维

Grafana 的「GreptimeDB · 集群运维」（`/d/greptime-demo-ops`）保留原访问入口，基于 [GreptimeDB v1.3.2 官方集群看板](https://github.com/GreptimeTeam/greptimedb/tree/v1.3.2/grafana/dashboards/metrics/cluster)。包含集群概览、写入、查询、节点资源、Region、缓存、Flush/Compaction、索引、Metasrv、对象存储和 WAL 等官方分组，末尾增加本地 Demo 的 Local WAL、Collector、etcd 与 Region 面板，合计 20 个分组、170 个数据面板。官方原始 JSON 和许可保存在 `grafana/greptimedb-v1.3.2/`。

指标从 GreptimeDB 的 `ops` 库读 PromQL，运行拓扑和 Region 统计通过 MySQL 数据源读取 `information_schema`。适配层处理采集链路实际产生的 `_total` 计数器后缀；总查询速率不会因一个协议未使用而吞掉其他协议的数据，所有协议无样本时仍显示无数据。官方概览的 WAL 容量是估算，不能当作实际 PVC 占用。

当前为社区版、Local WAL，未部署 Flownode 或 Kafka，也未采集 kubelet 卷指标；相应面板可能无数据。原始 `/metrics` 未暴露的 `raft_engine` fsync 直方图不会伪造，Local WAL 追加速率和延迟使用当前实际采集的 `greptime_logstore_op_elapsed_*`。GreptimeDB 完全停机时，自监控仍有缺口。

## etcd 集群监控

在 Grafana 的独立 **etcd** 文件夹打开 **etcd · 集群监控**（`/d/greptime-demo-etcd`），可按成员筛选。沿用 Collector 抓取 etcd `/metrics` 后写入 GreptimeDB `ops` 库的现有链路；所有查询限定 `job="etcd"`，不会把 Kubernetes 管控面的 etcd、其他组件的 Go 指标混进来。

大盘参考 [etcd v3.6 指标说明](https://etcd.io/docs/v3.6/metrics/)及 [v3.6.11 官方 mixin](https://github.com/etcd-io/etcd/tree/v3.6.11/contrib/mixin)，覆盖健康、Raft、磁盘、MVCC、gRPC/Watch/Lease、网络、维护与 Go 运行时。面板标出了 mixin 的参考数值，但没有启用告警规则或通知。`etcd_debugging_*` 面板仅用于排障，名称可能随版本变化。

本 Demo 的 etcd 是单成员、basic 指标模式，在集群内部使用明文 HTTP。看板保留了 Peer RTT/流量及 unary gRPC 延迟面板，但当前没有相应样本；未运行快照、碎片整理等操作时，相关面板也可能无数据。已采到的 etcd 日志主要是启动期记录，判断当前状态应看 `up{job="etcd"}` 和 `etcd_server_has_leader`，而不是最后一条日志。

### 用 etcdkeeper 只读浏览键值

基础部署包含 etcdkeeper。旧环境可用 `./scripts/deploy-k8s.sh --deploy-etcdkeeper` 单独安装，不会重启 etcd。仅需此控制台时，可在终端单独转发：

```bash
kubectl --context rancher-desktop -n greptime-allinone-demo port-forward --address 127.0.0.1 svc/etcdkeeper 12380:8080
```

打开 <http://127.0.0.1:12380/etcdkeeper/>，保持 `v3` 和默认地址 `127.0.0.1:2379`。在左侧列表点键，右侧查看值，例如 `greptime-allinone-demo__catalog_name/greptime`。GreptimeDB 元数据键没有前导 `/`，如果目录模式下列表为空，点左侧 **Tree mode** 图标切回列表模式。这里浏览的是 Demo 专用 etcd 的 Catalog、表和路由等元数据，不是 Kubernetes 控制平面 etcd，也不是 GreptimeDB 的日志或指标行。代理固定实际连接目标并禁止写入，即使上游界面仍显示编辑功能。不要将这个无独立登录的本地入口暴露到公网。

## RustFS 官方监控

在 Grafana 的 **RustFS 1.0.7** 文件夹打开主看板 **RustFS**（`/d/rustfs-s3/rustfs`），还可查看节点、KMS、对象缓存、GET 完整性/资源/发布健康/性能归因，以及 PUT 性能归因。主看板的 **Storage cluster** 选 `greptime-allinone-demo`；需要切换储存观测时，从 **Cluster observer** 选择一个当前有效的观察节点。

链路为 `RustFS 原生 OTLP → rustfs-telemetry 中的 Collector → 同 Pod Prometheus 抓取和规则计算 → Remote Write → GreptimeDB rustfs 库 → Grafana`。中间 Prometheus 不作为 Grafana 数据源，仅用临时 TSDB 缓冲并计算上游 recording rules；最终查询和持久存储均在 GreptimeDB。采集保留上游资源标签与时间戳；启用了 RustFS 可选的 PUT 阶段指标。规则文件见 `deploy/base/rustfs-rules/`；原始看板取自 [RustFS 1.0.7 仓库](https://github.com/rustfs/rustfs/tree/1.0.7)，保存在 `grafana/rustfs-1.0.7/`，部署时固定指向 `greptime-prom-rustfs`，不改写上游 PromQL。

当前 RustFS 是单节点。滚动重启后，旧实例的序列在查询回看窗口内仍可能出现；容量用带新鲜度判断的 `rustfs:storage:current`，不要把新旧实例相加，也不要把 RustFS 报告的容量当作 PVC 配额。未启用 KMS、复制或 Node Exporter 时，相关面板可能无数据，缺测不等于零。若使用无系统信任库的本地 RustFS 发行包镜像，部署脚本会为其补充 CA，版本仍为 `1.0.7`。

## 实测结果

以下是 2026-12-13 在本地 Rancher Desktop 上的验证，区分自动验收、只读盘点与人工存储实验。

| 验证方式 | 结果与证据 |
|---|---|
| 自动验收：订单与三信号 | 1 Frontend、1 Metasrv、2 Datanode；正常、慢库存、支付失败、支付重试四场景通过。跨服务父子 Span、支付重试日志、精确 JOIN 和时间桶 JOIN 均已核对；错误 ID、服务、场景和时间窗口未误匹配。 |
| 自动验收：Grafana 查询和自监控 | 核对数据源、仪表板配置与实际 SQL/PromQL 查询。支付失败的 SQL 结果包含库存 Span、`checkout.failed` 和三条 `payment.attempt.failed`；浏览器点击下钻不属于自动断言。 |
| 只读盘点：订单对账与五组件日志 | 截至 18:46:30（UTC+8），11,064 条网关终态与 11,064 个订单编排 Trace 一一对应，137 笔失败均为 Demo 注入场景。库中有 124,252 个 Span、90,901 条组件日志；三应用带有效双 ID 的 90,641 条容器日志中，90,640 条可精确匹配 Span。 |
| 只读复查：历史 Trace `No data` | 上方示例 ID 的 Span 发生在 `10:41:27 UTC`。同一面板 SQL 在后续 15 分钟窗口返回 0 行，换成 `10:40–10:45 UTC` 返回 10 个 Span，2 个 Span 匹配业务事件。 |
| 人工实验：RustFS 落盘 | 显式刷盘后，按 Region 核对 `demo_logs`、`demo_traces` 和指标物理表 `greptime_physical_table`，三者均找到 Parquet SST 与 manifest。该实验不涵盖后来接入的组件日志表。 |
| 人工实验：同一 Datanode 的 Local WAL 回放 | 写入成功但 SST 为零时受控终止 `greptime-datanode-0`；约 5.86 秒后容器就绪，从原 PVC 和原 Region 读回测试标记。另一个 Datanode 未重启。自动报告中的存储项标为「未运行」是预期。 |

[HTML 数据盘点报告](greptimedb-data-report.html)包含表和 Region 统计、数据覆盖、业务场景延迟以及可复跑的 SQL/PromQL。报告中的数据量是带时间截点的快照，不是实时值。抽查的建库 DDL 未显示显式 TTL；长期运行前应核实实际保留策略、配置容量告警，并为自身完全停机留一个外部观测入口。

端到端复验原始输出、RustFS 对象清单和 Local WAL 回放记录保留在原验证工作区的 `.chart-cache/`，不纳入版本控制。新检出可按「运行与复验」生成本机验证结果。
