# GreptimeDB 数据盘点与分析

DATA AUDIT / 01 · 数据快照

这套 Demo 存了什么、采集是否连续、业务终态能否与链路逐笔对账，以及哪些数字不能当作订单量或磁盘占用。

- GreptimeDB v1.3.2 社区集群
- Rancher Desktop · 单节点
- 截点 2026-12-13 18:46:30（UTC+8）
- 只读采集 · 非实时页面

## 关键数字

- **应用数据域: 3** — 1,362 张基础表，含物理表
- **订单终态: 11,064** — 137 条失败 · 1.24%
- **Trace Span: 124,252** — 24,332 个去重 Trace ID
- **组件日志: 90,901** — 3 应用 + etcd + RustFS

## 阅读导航

- [01 核心结论](#01-核心结论)
- [02 数据版图](#02-数据版图三个库四类采集路径)
- [03 订单与指标](#03-订单10927-成功137-失败)
- [04 Trace 与关联](#04-trace24332-条链路中11064-条是订单编排)
- [05 组件日志](#05-日志22214-条业务事件90901-条组件日志)
- [06 运维与存储](#06-运维信号与存储容量)
- [07 缺口与建议](#07-最值得补的三件事)
- [08 口径与复查](#08-分析口径与复查查询)

## 01. 核心结论

### 订单可以逐笔对账

11,064 条网关终态事件与 11,064 个网关编排 Trace 一一对应。22,214 条结构化业务事件全部能匹配到具体 Span。

### 延迟尾部主要来自注入场景

正常订单 P95 为 4.74 ms，支付失败 P95 为 923.31 ms；慢库存只有 7 笔，延迟约 1.2 秒，不宜外推。

### 容器日志和业务事件分开

五个组件均有数据。应用容器日志保留 Pod 元数据，RustFS 走原生 OTLP，etcd 已验证的是现存启动日志，不是持续产生新日志。

### 运维扫描正常，保留仍需决策

截点时 `ops` 七个抓取目标均为 1；RustFS 新旧实例序列可区分。三库的建库 DDL 未显示显式 TTL。

这是一套**可观测数据**，不是订单账本：订单量优先看网关终态事件；性能看 Span，趋势看计数器差分；Pod 探针、支付重试、日志与指标采样都不能直接换算成订单数。

## 02. 数据版图：三个库，四类采集路径

1.  **业务遥测**\
    Gateway / Inventory / Payment → 主 OTel Collector → `public`（应用指标、业务事件、Trace）
2.  **组件日志**\
    三应用 + etcd 标准输出 → 独立采集器；RustFS OTLP → 专用 Collector → `public.demo_component_logs`
3.  **基础设施指标**\
    GreptimeDB / etcd / Collector / 业务 Pod → Prometheus 抓取 → `ops`
4.  **RustFS 指标**\
    RustFS OTLP → 专用 Collector → Prometheus 与记录规则 → `rustfs`

数据流示意。RustFS 自身作为对象存储，也承载 GreptimeDB 已刷盘的对象；这与 RustFS 的观测指标库不是同一个概念。

| 库 | 基础表 | 逻辑指标表 | 共享指标物理表 | Mito 表 | 覆盖 |
|----|----|----|----|----|----|
| `public` | 116 | 109 | 1 | 6 | 业务、HTTP、JVM、组件日志、Trace、WAL 探针 |
| `ops` | 526 | 525 | 1 | 0 | 名称前缀分组：GreptimeDB 253（含物理表）、etcd 126、Collector 37、业务 Pod 11；另有 Go、process 等 |
| `rustfs` | 720 | 719 | 1 | 0 | RustFS 前缀 713（含 13 张冒号命名记录规则指标表），另有抓取及目标信息 |
| 合计 | 1,362 | 1,353 | 3 | 6 | 逻辑指标表不是独立 Region，也不等于时间序列数量 |

目录元数据 · Engine 分类（不按表名猜用途）

上表为 18:46:30 附近的首次目录采样。18:49:29 复查时，`rustfs` 已由 720 张增至 750 张基础表，另两库计数未变；说明目录会随写入新增，附录目录 SQL 返回的是查询当时的对象，不受业务事件截点限制。

另外可见系统库 `information_schema`（42 个系统表入口）和内部库 `greptime_private`（1 张基础表、2 个系统表入口）；未纳入应用数据量。六张 Mito 表包括三个核心信号表、两个 Trace 辅助索引表和一张 WAL 回放测试表。辅助表无时间过滤分别查到 3 个服务、19 条操作索引记录；其时间值为 2100-01-01 00:00 UTC，是辅助表的固定时间值，不参与业务时间窗。

## 03. 订单：10,927 成功，137 失败

从 `demo_logs` 提取网关的 `checkout.completed` 和 `checkout.failed`，11,064 条记录对应 11,064 个不同 Trace ID，没有观察到重复终态。已入库的失败均归于库存失败或支付失败注入场景，**1.24% 是 Demo 的观测失败比例，不是生产故障率**。

| 场景             | 订单   | 失败 | P50      | P95      | 最大     |
|------------------|--------|------|----------|----------|----------|
| `normal`         | 10,913 | 0    | 2.76     | 4.74     | 198.07   |
| `payment_fail`   | 72     | 72   | 910.70   | 923.31   | 932.54   |
| `inventory_fail` | 65     | 65   | 1.64     | 2.81     | 8.57     |
| `payment_retry`  | 7      | 0    | 316.18   | 320.55   | 320.55   |
| `slow_inventory` | 7      | 0    | 1,211.06 | 1,216.09 | 1,216.09 |
| 整体             | 11,064 | 137  | 2.77     | 4.89     | 1,216.09 |

业务终态与对应网关 `checkout orchestration` Span · 延迟单位 ms

整体平均 9.80 ms，P99 约 46.14 ms。分位使用 `APPROX_PERCENTILE_CONT`；这是网关编排 Span 的耗时，不是客户端端到端延迟。未观测到出现在表外的场景终态，不代表实现不支持。

| 时间桶起点（UTC+8） | 订单数 | 失败数 |
|---------------------|--------|--------|
| 12:30               | 24     | 6      |
| 16:30               | 4,795  | 0      |
| 17:30               | 13     | 1      |
| 18:00               | 6,072  | 128    |
| 18:30               | 160    | 2      |

只列有终态的 30 分钟桶（UTC+8，标签为桶起点）；右侧为订单 / 失败。18:00 起的两个相邻桶共 6,232 笔、130 笔失败，不等同于某次脚本运行清单。最后一桶只统计至截点。

### 为什么不能把累计值直接当订单量？

网关计数器共有 **2,009 个样本**。按场景、结果与实例逐序列差分，得到 **11,054 次已知增量**，有 9 个首样本无前值。首样本累计值合计 10，与已知增量相加在本快照中恰好等于 11,064；这只说明本次差额可由首值解释，不是今后可把未知基线一律当零。截点 PromQL 即时值汇总为 11,040，也不是全历史流量。

同一时间窗内，库存请求、支付请求指标表分别有 5,991 和 7,337 个样本；库存余量表有 102,310 个样本，截点即时向量有 389 条序列。样本数、已知差分、支付尝试与网关终态是四种不同单位。按 30 秒对齐三信号时，指标按导出时间入桶，日志和 Span 按事件时间入桶。

## 04. Trace：24,332 条链路中，11,064 条是订单编排

| 服务                | Span 行数 | 服务内去重 Trace ID | 标记 ERROR 的 Span |
|---------------------|-----------|---------------------|--------------------|
| `gateway-service`   | 70,997    | 15,505              | 648                |
| `inventory-service` | 26,542    | 15,478              | 65                 |
| `payment-service`   | 26,713    | 15,412              | 223                |
| 全表                | 124,252   | 24,332              | 936                |

- **链路参与：**11,064 条订单编排 Trace 中，10,999 条可见三个服务，65 条可见两个服务；后者数量与库存失败场景一致。服务内去重数不能相加。
- **业务事件精确关联：**按 `trace_id + span_id` 双键去重后，网关 11,064 / 11,064、支付 11,150 / 11,150 匹配。库存没有独立 OTLP 业务事件设计，但有 Span 和容器日志。
- **支付重试不能按订单计：**支付成功事件 10,927 条；支付失败尝试 223 条，落在 79 个不同 Trace 中。支付失败尝试不等于终态失败；Span 的 `STATUS_CODE_ERROR` 占 0.75%，也是 Span 口径。
- **容器日志关联：**三应用共有 90,756 条容器日志，90,641 条有形态有效的双 ID，90,640 条精确匹配（99.9989%）。未匹配的 1 条网关记录出现在 17:38:40，截点前 Trace 表中连该 Trace ID 也未查到；现有证据不足以判断具体丢失原因。

选中某个请求后，可用 Trace ID 展开链路，再用双键匹配日志；仅按 Trace ID JOIN 会把同一请求里其他 Span 的日志串到一起。

## 05. 日志：22,214 条业务事件，90,901 条组件日志

`demo_logs` 用于分析业务事件；`demo_component_logs` 保存结构化容器日志与 RustFS 原生运行日志。两表为追加模式，正文有全文索引，Trace ID 有跳数索引；组件表以 `log_source` 区分采集来源。

| 组件 / 来源             | 总行数 | INFO   | WARN | ERROR | 未设级别 | 最早 → 最新         |
|-------------------------|--------|--------|------|-------|----------|---------------------|
| Gateway / `container`   | 37,163 | 36,781 | 329  | 1     | 52       | 13:33:07 → 18:46:26 |
| Inventory / `container` | 26,632 | 26,491 | 131  | 0     | 10       | 12:39:14 → 18:46:27 |
| Payment / `container`   | 26,961 | 26,504 | 447  | 0     | 10       | 12:39:14 → 18:46:27 |
| etcd / `container`      | 63     | 52     | 11   | 0     | 0        | 12:17:33 → 12:17:34 |
| RustFS / `otlp`         | 82     | 79     | 3    | 0     | 0        | 18:43:12 → 18:46:12 |

时间均为 2026-12-13 UTC+8；级别大小写归一后汇总

四类容器日志都含 Pod 名；RustFS 当前原生记录不含这个 Kubernetes Resource 字段，且不强行补造 Trace ID。截点前一小时内 Gateway、Inventory、Payment、RustFS 分别新增到该事件时间窗的 19,616、13,250、13,509、82 条；etcd 为 0。历史回采只覆盖节点仍留存的文件，不能把最早日志时间当成服务启动时间或完整保留边界。

## 06. 运维信号与存储容量

### GreptimeDB / etcd

1 Frontend、1 Meta、2 Datanode，均为 v1.3.2；部署在同一 Kubernetes 节点。`ops` 7 个抓取目标均为 1；etcd 可见 Leader、待处理提案 0，后端在用约 23.16 MiB。两 Datanode 最近 5 分钟 WAL 追加批次速率约 1.00、1.59 次/秒，不代表用户订单 TPS。

### RustFS

采集目标 `up=1`。原始 readiness 同时返回当前和旧实例（样本分别约 18 秒、200 秒老），核对 Kubernetes 只有 1 个 Running RustFS Pod。通过新鲜度记录规则，当前容量视图为 92.86 GiB 可用总量、43.59 GiB 空闲、49.26 GiB 已用（约 53.05%），缺失盘和陈旧盘均为 0。

### 业务 Pod / JVM

三个业务 Pod 都就绪，当前容器重启数均为 0。Gateway / Inventory / Payment 工作集约 339.42 / 320.62 / 330.45 MiB，JVM heap 已用约 24.96 / 30.64 / 30.03 MiB。两类内存指标不是同一口径。

### Trace 和指标布局

Trace 表按 `trace_id` 切成 16 个 Region，物理快照分片约 7,240–8,357 行。三个库各有 1 张共享指标物理表。单节点多 Datanode 与多节点高可用是两回事。

| 物理对象                         | Region | 估算行数  | `disk_size` MiB |
|----------------------------------|--------|-----------|-----------------|
| `ops.greptime_physical_table`    | 1      | 9,565,920 | 32.52           |
| `public.greptime_physical_table` | 1      | 1,665,757 | 3.59            |
| `rustfs.greptime_physical_table` | 1      | 1,478,556 | 5.63            |
| `public.demo_component_logs`     | 1      | 90,914    | 48.16           |
| `public.demo_traces`             | 16     | 124,261   | 11.10           |
| `public.demo_logs`               | 1      | 22,214    | 0.78            |

`region_statistics` 动态估算，采样晚于数据截点；仅列主要表

三个库全部 24 个用户 Region 的 `disk_size` 合计约 101.90 MiB；三个指标物理表约 1,271 万行，只计一次，不再把逻辑表叠加。区域统计并不等于 S3 对象总量、PVC 实际占用、WAL 大小或压缩比。RustFS 容量来自 RustFS 自身指标，也不能当作 GreptimeDB 数据体量或 PVC 配额。

持久化路径：已刷盘的 SST 与 manifest 使用 RustFS S3；每个 Datanode 使用独立本地 WAL PVC；元数据由专用 etcd 保存。本次只读报告不证明对象存储单独恢复、跨节点接管或故障下的 RPO/RTO。

## 07. 最值得补的三件事

1.  **先设保留策略和容量告警。**三个库的建库 DDL 及检查过的主要表未显示显式 TTL。优先按用途评估组件日志、Trace、运维指标的不同保留窗口，确认生效默认值再配置。组件日志是本次最大的单张物理对象（按 Region `disk_size` 估算），建议观察一段正常负载后的增长，而非用这次集中回采外推。
2.  **把采集新鲜度纳入告警。**RustFS 以当前实例和样本年龄筛选，保留 `rustfs:storage_snapshot:fresh` 的新鲜度门槛；不要跨旧实例相加容量。对 etcd 用 `up` 和 leader 指标判活，不按最后一条启动日志判活。可为采集器额外跟踪拒收、发送队列与数据库写入延迟。
3.  **把对账做成可重复的验收。**定期记录终态 / checkout Span 双向缺失、日志双键匹配率和计数器基线缺口。告警与回归按 `scenario` 分组，避免把注入故障当真实事故；若需做根因统计，再为 OTLP 业务终态补稳定的错误码字段。

当前报告没有穷举每条时间序列、扫描每个指标逻辑表、导出原始日志正文或执行压测。当前健康、全历史无漏采和故障恢复能力是三个不同的结论。

## 08. 分析口径与复查查询

- **环境：**`rancher-desktop` / `greptime-allinone-demo`，通过回环入口的 SQL 和 Prometheus HTTP API 只读采集；报告不包含凭据、订单 ID、Trace ID 样本或原始日志正文。
- **时间：**2026-12-13 18:46:30（UTC+8）= 10:46:30 UTC，Unix 秒 `1797158790`。核心统计使用事件时间 `< 截点`，起点为各表可读最早记录；PromQL 在该秒求值；目录、Region 和 Kubernetes 为查询当时的动态状态，不是全库事务一致性快照。
- **数据覆盖：**组件日志 12:17:33–18:46:27，Trace 12:39:17–18:46:27，业务事件 12:39:29–18:41:27。`rustfs.up` 代表性样本自约 16:50:39，`ops.demo_business_pod_ready` 自约 17:39:02；不同来源的最早时间不可互换。时刻显示截到秒；MiB / GiB 使用二进制单位。

### SQL · 目录、组件日志、订单终态

``` sql
SELECT table_schema, engine, COUNT(*) AS tables
FROM information_schema.tables
WHERE table_schema IN ('public', 'ops', 'rustfs')
  AND table_type = 'BASE TABLE'
GROUP BY table_schema, engine
ORDER BY table_schema, engine;

SELECT service_name, log_source, COUNT(*) AS records,
       MIN(timestamp) AS oldest, MAX(timestamp) AS latest
FROM public.demo_component_logs
WHERE timestamp < CAST(1797158790 AS TIMESTAMPSECOND)
GROUP BY service_name, log_source ORDER BY service_name;

SELECT json_get_string(log_attributes, '$.scenario') AS scenario,
       body, COUNT(*) AS events, COUNT(DISTINCT trace_id) AS traces
FROM public.demo_logs
WHERE service_name = 'gateway-service'
  AND body IN ('checkout.completed', 'checkout.failed')
  AND LENGTH(trace_id) = 32 AND LENGTH(span_id) = 16
  AND trace_id <> '00000000000000000000000000000000'
  AND span_id <> '0000000000000000'
  AND timestamp < CAST(1797158790 AS TIMESTAMPSECOND)
GROUP BY scenario, body ORDER BY scenario, body;
```

### SQL · 日志精确匹配与 Region 估算

``` sql
WITH spans AS (
  SELECT DISTINCT trace_id, span_id FROM public.demo_traces
  WHERE timestamp < CAST(1797158790 AS TIMESTAMPSECOND)
)
SELECT l.service_name, COUNT(*) AS eligible_logs, COUNT(s.trace_id) AS matched
FROM public.demo_component_logs l LEFT JOIN spans s
ON l.trace_id = s.trace_id AND l.span_id = s.span_id
WHERE l.timestamp < CAST(1797158790 AS TIMESTAMPSECOND)
  AND LENGTH(l.trace_id) = 32 AND LENGTH(l.span_id) = 16
  AND l.trace_id <> '00000000000000000000000000000000'
  AND l.span_id <> '0000000000000000'
GROUP BY l.service_name ORDER BY l.service_name;

SELECT t.table_schema, t.table_name, COUNT(*) AS regions,
       SUM(r.region_rows) AS estimated_rows, SUM(r.disk_size) AS disk_bytes
FROM information_schema.region_statistics r
JOIN information_schema.tables t ON r.table_id = t.table_id
WHERE t.table_schema IN ('public', 'ops', 'rustfs')
GROUP BY t.table_schema, t.table_name ORDER BY t.table_schema, t.table_name;
```

### PromQL · 运行健康、序列年龄与容量

``` promql
ops    | up
ops    | etcd_server_has_leader
ops    | max by (service) (demo_business_pod_ready)
rustfs | time() - timestamp(rustfs_runtime_readiness_ready)
rustfs | rustfs:storage:current{source_metric="rustfs_cluster_capacity_free_bytes"}
public | sum by (scenario,result) (increase(demo_checkout_requests_total{service="gateway-service"}[30m]))
```

竖线左侧是选择的数据库，不属于 PromQL 表达式。`increase` 可外推、可返回小数，不作为本报告订单数的来源。

项目证据：`sql/01_trace_logs.sql`（双键关联）、`sql/02_three_signals.sql`（时间桶 / 差分）、`deploy/base/20-collector.yaml`（信号路由）、`deploy/base/rustfs-rules/rustfs-storage.yml`（容量新鲜度规则）、`deploy/greptime/values.yaml`（持久化）。参考：[GreptimeDB Region 统计说明](https://docs.greptime.com/zh/reference/sql/information-schema/region-statistics)（选读，报告本身离线可用）。
