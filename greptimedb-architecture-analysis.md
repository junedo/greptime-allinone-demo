# 从宽表到联合分析

Architecture analysis · GreptimeDB v1.3.2

结合 GreptimeDB 固定版本源码和下单 Demo，追踪一条指标、一个 Span 和一条日志如何从写入协议进入存储，又如何经由元数据路由和 SQL 汇合成一次排查。

- 开源社区版 v1.3.2
- Rancher Desktop：1 Frontend / 1 Metasrv / 2 Datanode
- 源码、实测、推论分开标注
- 2026-12-13 · 本机只读核验

## 三个实测结果

- **1,383 → 3** — 本轮目录中逻辑指标表数 → 共享物理指标表数
- **16 → 1** — 同查询窗口内，加 Trace ID 后计划命中的 Region 数
- **10 / 2** — 示例 Trace 的 Span 数 / 匹配到的业务事件数

## 目录

- [01 架构总览](#01-all-in-one-是统一表模型与执行栈不是一张万能表)
- [02 两种宽表](#02-两种宽表一行保留上下文或多表共享物理列)
- [03 Mito 存储](#03-mito从-wal-和内存到可裁剪的列式文件)
- [04 元数据结构](#04-拆开三个元数据etcdmetric-元数据-regionmito-manifest)
- [05 联合分析](#05-联合分析共享执行框架不混淆业务语义)
- [06 效率与边界](#06-效率从哪里来哪些优化不能想当然)
- [07 复查手册](#07-怎么用当前-demo-复查)

## 01. All-in-One 是统一表模型与执行栈，不是一张万能表

GreptimeDB 将信号表示为有时间索引、标签（Tag）和字段（Field）的表。**写入时按信号选表和布局，读时按同一套 SQL 执行框架关联。**日志和 Trace 仍是独立的事件表；成百上千个小指标表才复用物理宽表。具体哪一批数据走哪些 Region，由路由决定，而不是由 Grafana 或日志名称决定。

**Frontend · 协议和规划**\
OTLP、Remote Write、SQL、PromQL；解析表和分区规则，写入分组，查询规划。

**Metasrv · 控制面**\
用 etcd 保存表定义、Region 路由及协调状态；接收心跳、下发失效和生命周期指令。

**Datanode · 数据面**\
执行 Region 写入和扫描。Mito 管理 WAL、内存与 SST；Metric Engine 在它之上做指标复用。

**数据与控制流**

``` text
应用 / 主 Collector ──OTLP─────────┐
运维指标 / 主 Collector ──OTLP──────┼──→ Frontend ──分区与路由──→ Datanode
RustFS / 专用 Prometheus ─Remote Write┘     │                        ├─ Local WAL PVC
Grafana ──SQL / PromQL─────────────────────┘                        └─ SST、索引、Manifest → RustFS S3
                                          └···表与路由缓存··· Metasrv → etcd
```

三个业务服务写入 `public`；主 Collector 抓取的运维指标写 `ops`；RustFS 指标经专用 Prometheus 写 `rustfs`。组件日志经 filelog 或 RustFS 原生 OTLP 写 `public.demo_component_logs`。专用 Prometheus 仍负责临时缓冲和记录规则，Grafana 的最终查询不依赖它作为数据源。详见 [Demo README](README.zh-CN.md)。

源码：[行到 Region](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/operator/src/req_convert/common/partitioner.rs#L139-L155) · [Region 到 Leader](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/operator/src/write_dispatcher.rs#L603-L640) · [Metasrv 设计](https://docs.greptime.cn/contributor-guide/metasrv/overview/)

## 02. 两种宽表：一行保留上下文，或多表共享物理列

| 信号 / Demo | 一行表示 | 列和键 | 物理布局 |
|----|----|----|----|
| 日志 `demo_logs` / `demo_component_logs` | 一条 OTLP LogRecord | 纳秒时间索引；正文、级别和双 ID 是字段；资源、作用域、日志属性保留为 JSON。默认日志 TAG 为 `service_name`、`scope_name`，组件表额外提取 `log_source`。 | 两个独立 Mito 追加表；正文全文索引，`trace_id` 有 Bloom 跳数索引。 |
| Trace V1 `demo_traces` | 一个 Span，不是一整个 Trace | 纳秒开始/结束、耗时、父子 ID；`service_name` 为 TAG；`span_attributes.scenario` 等为展开的 Field，事件和 Links 保留 JSON。 | 单独的 Mito 追加表。`trace_id` 同时是分区列和跳数索引列，但**不是**主键 TAG。 |
| 指标 `demo_checkout_requests_total` | 某序列的一个时间样本 | 毫秒时间索引、数值列，`service`、`scenario`、`result`、`instance_id` 等是 TAG。 | Metric Engine 逻辑表。多套指标的样本共享 `public.greptime_physical_table`，每行标明逻辑归属。 |

### 事件宽表：字段化保留现场，不强迫属性全展开

日志把常用列做成直接过滤或 JOIN 的字段，低频属性留在 JSON，必要时用 `x-greptime-log-extract-keys` 提取列。Trace V1 则把属性铺为带前缀的类型化列，未出现的属性为 NULL；规则允许受控增列，并不承诺任意类型冲突都能自动转换。`append_mode=true` 是保留事件的选择，不把同一服务同一时刻的两条记录当一条更新。项目没有使用 Trace V2 的 JSON2 属性模型。

源码：[日志固定列](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/servers/src/otlp/logs.rs#L211-L359) · [属性提取](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/servers/src/otlp/logs.rs#L559-L675) · [Trace V1 属性展开](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/servers/src/otlp/trace/v1.rs#L426-L468) · [Trace 分区与索引](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/operator/src/insert.rs#L1283-L1327)

### 指标物理宽表：借用一个 Region 布局，而不是为每种指标建一套文件

**指标映射示意**

``` text
public.demo_checkout_requests_total  #1571 ─┐
同库的其他指标逻辑表                        ├→ public.greptime_physical_table #1418
                                             ├─ Mito 数据组 0：时间、值、共享 TAG、内部键
                                             └─ Mito 元数据组 1：逻辑 Region / 列映射（ts / k / v）

写入的概念表示：(__table_id=1571, __tsid, TAG..., timestamp, value)
逻辑表读取：把投影改写到物理列，并追加 __table_id = 1571
```

1.  **复用列：**不同指标共有的同名标签使用同一物理列，新标签可在共享 Region 侧增列，新增物理列可空，同时登记逻辑表自己的列映射。不同表仍有独立列视图；不是替换掉 SQL 表名，也不是把缺失标签填成零。
2.  **存储键：**`__table_id` 标记指标归属；`__tsid` 根据非 NULL 标签的名称和值生成序列哈希，与时间、样本值分离。物理键前缀是 `(__table_id, __tsid)`，真实标签信息也保留；默认 sparse 路径可将内部键和实际标签编入二进制主键。两列是引擎内部结构，不应要求 `SHOW CREATE TABLE` 展示它们。
3.  **读写转换：**由逻辑 Region ID 取得逻辑表 ID，再把写请求发送给数据 Region；扫描重写列投影、保留用户条件并附加逻辑表 ID 谓词。直接查物理表不会自动加这个逻辑表过滤；隔离来自表请求边界和权限，不是物理资源隔离。

**Demo 实测：**`public` 109、`ops` 525、`rustfs` 749 张逻辑指标表，各库一张物理指标表；共 1,383 张逻辑表由 3 张物理表承载。`public` 的示例逻辑表 DDL 只显示 12 列，物理表 DDL 显示 39 列。这个数字证明复用发生，不是压缩比、Region 总量或时间序列数。目录会随写入变化，早先 [数据盘点](greptimedb-data-report.md) 记录的是不同时间的截点。

源码：[选项与 Region 分组](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/store-api/src/metric_engine_consts.rs#L19-L70) · [物理主键](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/engine/create.rs#L521-L592) · [TSID 算法](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/row_modifier.rs#L181-L249) · [读计划重写](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/engine/read.rs#L140-L240) · [增列与刷新映射](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/engine/alter.rs#L114-L216) · [Region 元数据写入](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/metadata_region.rs#L633-L666)

## 03. Mito：从 WAL 和内存，到可裁剪的列式文件

Region 是读写和恢复的分片单位。它维护当前 Memtable、已冻结 Memtable、有资格参与读的 SST 版本和写入水位。Metric Engine 数据组和元数据组最终都交给 Mito，日志与 Trace 则直接使用 Mito。

1.  **在线写入：**Frontend 依据分区表达式把行分组，查当前 Leader 后发往 Datanode。Mito worker 为 mutation 分配行序号，通过 LogStore 批量追加 WAL，再更新 Memtable 和提交水位。常规路径不是每条写一次 S3；是否同步 WAL、是否跳过 WAL 取决于 Provider 和选项。Demo 是 `raft_engine`、`sync_write=true` 和独占本地 WAL PVC。
2.  **Flush 发布：**冻结当前 Memtable，新写入转向新的 Memtable。后台把冻结的数据写成 L0 Parquet SST，生成文件元信息，用 `RegionEdit` 发布新增文件和 `flushed_entry_id` / `flushed_sequence`。Manifest 持久化后切换内存版本，再标记旧 WAL 可回收。WAL append 不代表 SST 已上传，标记可回收也不代表文件立刻删除。
3.  **Compaction：**通常按时间窗口选候选 SST，重写不可变列式文件，并在同一 Manifest 编辑中加入新文件、移除旧文件。它减少读时需合并的重叠文件；实际选取、去重/合并和文件回收受模式、TTL 与读版本影响。Compaction 不推进 Flush/WAL 水位。
4.  **恢复：**打开 Region 时读取 Manifest checkpoint 和后续版本增量，重建 SST 集合与持久化水位；常规恢复再从 `max(replay_checkpoint, flushed_entry_id) + 1` 回放 WAL。行的 sequence 与 WAL entry ID 是两种进度，不等于 MetaSrv 的路由版本。

源码：[WAL 后写 Memtable](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/worker/handle_write.rs#L105-L149) · [提交 Flush 编辑](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/flush.rs#L514-L545) · [发布与回收](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/worker/handle_flush.rs#L442-L482) · [Compaction 编辑](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/compaction/compactor.rs#L819-L845) · [恢复水位和回放](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/region/opener.rs#L925-L1007) · Demo：[WAL 配置](deploy/greptime/config/datanode.toml)

### 磁盘结构和扫描裁剪是两件互相配合的事

SST 的 Parquet 列式布局让扫描只投影需要的字段。以源码中的平铺格式为例，除用户数据外，还包含二进制主键编码、sequence、op type；这些内部列让读取能够正确合并多批写入、处理删除或按表模式去重。配置了索引的 SST 可使用单独的 Puffin 文件（如全文、Bloom、倒排）；Parquet 行组统计及索引也可跳过不可能匹配的数据。读时还需考虑尚未 Flush 的 Memtable，不能只看对象存储里的文件。

源码：[Parquet 内部列示例](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/sst/parquet/flat_format.rs#L1438-L1456) · [Parquet / Puffin 位置](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/sst/location.rs#L47-L66) · [组装 Memtable 与候选 SST](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/read/scan_region.rs#L510-L599) · [行组裁剪](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/sst/parquet/reader.rs#L878-L965)

**RustFS 对象路径结构示意**

``` text
greptime/data/greptime/public/
├─ 1026/1026_0000000000/       # demo_traces，第 0 个 Region
│  ├─ <SST>.parquet
│  ├─ index/<SST>.puffin
│  └─ manifest/<20 位版本>.json
└─ 1418/1418_0000000000/       # 共享指标物理表
   ├─ data/                  # 数据组，SST / index / manifest
   └─ metadata/              # 逻辑 Region / 列映射组，SST / manifest
```

这棵树根据 Demo 的 RustFS 对象清单归纳，文件 ID 省略；原始对象清单保留在验证工作区，不随源码分发。清单也见到 `.checkpoint` 和 `_last_checkpoint`，但不是每个 Region 在任意时刻都有 checkpoint 或索引。对象列表不是 PVC 实际占用，也不是性能基准。历史 WAL 实验是在同一 Datanode 的原 PVC 上恢复，未证明丢盘恢复。

## 04. 拆开三个“元数据”：etcd、Metric 元数据 Region、Mito Manifest

| 位置 | 回答的问题 | 不能替代什么 |
|----|----|----|
| etcd / Metasrv | 这个名字对应哪个 Table ID？有哪些列？物理 Region 在哪些节点？ | 不保存观测行，也不是 SST 或 WAL 账本。 |
| Metric 元数据 Region | 在这个共享物理 Region 组内，挂了哪些逻辑 Region？逻辑列如何映射？ | 不负责跨节点选主和路由，不替代 etcd 的表定义。 |
| Mito Manifest | 这个 Region 当前版本有哪些 SST？Flush 到哪个 WAL 水位？ | 不保存全局表名目录，不决定 Region Leader。 |

### etcd KV：先按名字查 ID，再按 ID 查定义和路由

本 Demo 的 `storeKeyPrefix=greptime-allinone-demo` 由 Chroot KV 后端按字节直接拼接，**不自动插入斜杠**。逻辑键是分段的 UTF-8 字符串，数值 ID 用十进制。下表列出的主要 Value 是结构化 JSON；不要外推为 etcd 中所有值都采用相同编码。

| 逻辑键（未拼项目 Prefix） | Value 结构 | 用途 |
|----|----|----|
| `__table_name/{catalog}/{schema}/{table}` | `TableNameValue { table_id }` | 从逻辑名字定位 Table ID；也可按库前缀列名。 |
| `__table_info/{table_id}` | `TableInfoValue { table_info, version }`；`table_info.meta` 内含 schema、引擎、键和选项。 | DDL、列类型与表语义；`version` 不等于 etcd 的 revision。 |
| `__table_route/{table_id}` | 带 `type` 的枚举。`physical` 存 `region_routes` 和版本等；`logical` 只指向 `physical_table_id`。 | Region 分区与 Leader/Follower；物理路由变化不要求逐个改写所有指向它的逻辑路由。 |
| `__dn_table/{node_id}/{table_id}` | `DatanodeTableValue`：Leader/Follower RegionNumber 列表，以及平铺的 `engine`、`region_storage_path`、Region/WAL 选项等。 | Datanode 启动时按节点前缀列出并打开应服务的 Region。 |

**本机 etcd 值的关键字段摘录**

``` text
greptime-allinone-demo__table_name/greptime/public/demo_checkout_requests_total
    → {"table_id":1571}
greptime-allinone-demo__table_route/1571
    → {"type":"logical","physical_table_id":1418}
greptime-allinone-demo__table_route/1418
    → {"type":"physical","region_routes":[…]}       # 本轮 1 个，对应 Leader 节点 2

greptime-allinone-demo__table_name/greptime/public/demo_traces
    → {"table_id":1026}
greptime-allinone-demo__table_route/1026
    → {"type":"physical","region_routes":[…]}       # 16 个，Leader 在节点 1 / 2 各 8 个
__dn_table/1/1026 / __dn_table/2/1026（此行省略部署前缀）
    → 节点 1 持有偶数 RegionNumber；节点 2 持有奇数 RegionNumber；Follower 列表均为空
```

`RegionId = (table_id << 32) | region_number`；低 32 位内还有高 8 位 group / 低 24 位 sequence。举例：Table ID 1026、RegionNumber 12 的组合值是 `4406636445708`，也出现在下文实测的查询计划中。SQL 系统视图是投影，查逻辑表时展示的 Region ID 不能证明 etcd 里另有该表的独立物理路由。

**元数据如何更新：**以物理建表为例，建表流程在表名锁及存在性检查下，将名称映射、表定义、路由、节点索引等变更组成事务；更新表定义和物理路由时，CAS 比较的是读到的旧 Value 原始字节，而不是只比较 JSON 的 `version`。节点索引不需要单独做 CAS。这个 KV 事务保护控制面元数据，不等于一次跨 Region 的数据写入事务。

源码：[前缀包装](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/kv_backend/chroot.rs#L155-L246) · [TableInfoValue](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/table_info.rs#L83-L114) · [路由枚举](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/table_route.rs#L41-L113) · [节点索引](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/datanode_table.rs#L39-L143) · [RegionId 编码](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/store-api/src/storage/descriptors.rs#L29-L94) · [建表组合事务](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key.rs#L828-L907) · [旧值比较](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/table_info.rs#L151-L192) · [Manifest 字段](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/manifest/action.rs#L132-L169)

## 05. 联合分析：共享执行框架，不混淆业务语义

在这个版本，SQL 和 PromQL 是不同的入口。PromQL 由 `PromPlanner` 构造 DataFusion 逻辑计划；SQL 可直接扫描指标逻辑表，或在 CTE 中使用 `TQL EVAL` 得到一个 PromQL 结果集。分布式规划器对可下推子计划生成 `MergeScan`，按分区条件选择 Region，再向 Datanode 发送子计划；默认处理器读 Region Leader。不能假设所有 JOIN、聚合和表达式都在 Datanode 下推，也不必把数据导出到另外一个数据库才能关联。

源码：[PromQL 逻辑规划入口](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/query/src/planner.rs#L324-L359) · [MergeScan 构建及回退](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/query/src/dist_plan/planner.rs#L174-L235) · [分区谓词裁剪](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/query/src/dist_plan/planner.rs#L279-L376) · [Substrait / Arrow Flight](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/client/src/region.rs#L75-L116) · [TQL CTE 文档](https://docs.greptime.cn/user-guide/query-data/cte)

### 路径 A：从趋势到明细，按三个键关联

[项目的三信号 SQL](sql/02_three_signals.sql)不依赖 TQL：按场景、结果和实例取累计计数器的前置基线，用 `LAG` 算增量，遇到回退按重置处理；首样本无基线是 NULL。然后分别聚合指标差分、订单编排 Span、网关终态日志，再按 **UTC 30 秒桶 + 服务 + 场景** JOIN。指标按导出时间、Span/日志按事件时间入桶。用键集合的并集保留单边缺测，避免把三份原始行直接 JOIN 导致乘法放大。

### 路径 B：按请求和 Span 精确匹配

[从桶找 Trace ID](sql/03_bucket_traces.sql)，再用 [精确关联 SQL](sql/01_trace_logs.sql) 先以 `trace_id` 和半开时间窗筛选候选，用 `trace_id + span_id` 左连接业务日志。单独用 Trace ID 会把同一请求里的无关日志挂到每个 Span。示例正常请求在 UTC 10:40–10:45 窗口内返回 10 个 Span，匹配 `checkout.completed` 和 `payment.attempt.completed` 两条事件；没有业务日志的 Span 仍显示。

**可复验的剪枝：**相同时间窗，只有时间过滤时计划列出 16 个 Trace Region；加示例 `trace_id` 后，`MergeScanExec` 只列出 Region `(1026, 12)`。这是分区裁剪的证据，不证明索引已经命中或延迟快了 16 倍。到 Region 后还有独立的 SST、行组、索引裁剪与最终谓词判断。

本轮也验证了 `TQL EVAL` 在 SQL CTE 内返回指标行；它是可选的混合查询能力，不是已有 Demo 三信号 SQL 的实现。窗口对齐不代表单个指标样本和某次请求一一对应，更不构成因果证据。跨信号所需的键来自应用、Collector 和归一化规则，数据库不会自动补齐上下文。

## 06. 效率从哪里来，哪些优化不能想当然

| 机制 | 节省什么 | 代价与验证方法 |
|----|----|----|
| Metric 数据/列复用 | 减少大量小指标表各自维护的物理 Region、Memtable 和文件；同名标签可按列组织。 | 逻辑目录条目仍存在，标签基数仍决定序列数。共享分区也会承载多个指标的读写；监控列增长、活跃序列、Region 写入热点。 |
| 批量 WAL + Flush / Compaction | 把细碎写入合并为批处理与不可变列式对象，降低每条事件直接远端写的压力。 | 会有内存压力、后台合并和对象访问开销。采集 WAL 延迟、Flush/Compaction 资源量与积压，不把对象数当吞吐。 |
| 分区、投影、索引 | 分区减少远程目标；投影减少列读取；时间边界和索引减少文件或行组候选。 | 按 Trace ID 分区利于精确查 ID，纯时间或总览查询仍可扫多 Region。索引增加写入、存储和合并开销；先看 `EXPLAIN`，再以实测扫描字节、延迟等评价。 |
| 一套 SQL 联合分析 | 减少在多个后端手工对齐、拷贝数据和重复建模。 | 宽时间窗、大量 JOIN 或高基数查询会与写入竞争。先筛列、时间和服务，再聚合或匹配；把保留策略和查询预算按信号分开。 |

**本 Demo 的上限：**两 Datanode 是同一主机上的分片分布，不是双副本。MetaSrv 和 etcd 单副本；Region 自动接管关闭，WAL 是本地卷。外部可观测探测、具体 TTL、容量和故障恢复保障应另行评估。本文没有做基准压测、对照成本实验，也不推算生产吞吐或 RPO/RTO。

## 07. 怎么用当前 Demo 复查

在项目根目录运行 `python3 -B scripts/port-forward-consoles.py` 建立本机转发（项目概览见 [README](README.zh-CN.md)）。使用脚本输出的实际 GreptimeDB Dashboard 端口，选 `public`；先确认版本 `1.3.2`，避免误连其它本机实例。etcdkeeper 只连接本 Demo 的 etcd，可按本页列出的完整键名点开 JSON；只需查看，无需写权限。

### SQL：版本、逻辑表映射和 Trace 路由

``` sql
SELECT version();
SHOW CREATE TABLE demo_checkout_requests_total;
SHOW CREATE TABLE greptime_physical_table;
SELECT peer_id, is_leader, COUNT(*) AS regions
FROM information_schema.region_peers
WHERE table_schema = 'public' AND table_name = 'demo_traces'
GROUP BY peer_id, is_leader ORDER BY peer_id;
```

### SQL：对照 Region 剪枝和双键关联

``` sql
EXPLAIN SELECT timestamp, service_name, span_id FROM demo_traces
WHERE timestamp >= CAST(1797158400 AS TIMESTAMPSECOND)
  AND timestamp < CAST(1797158700 AS TIMESTAMPSECOND);

EXPLAIN SELECT timestamp, service_name, span_id FROM demo_traces
WHERE timestamp >= CAST(1797158400 AS TIMESTAMPSECOND)
  AND timestamp < CAST(1797158700 AS TIMESTAMPSECOND)
  AND trace_id = 'cffb5abd9c2a4fb59ea2492f7ec69284';

SELECT s.timestamp, s.service_name, s.span_name, l.body AS event
FROM demo_traces s LEFT JOIN demo_logs l
  ON s.trace_id = l.trace_id AND s.span_id = l.span_id
  AND l.trace_id = 'cffb5abd9c2a4fb59ea2492f7ec69284'
  AND l.timestamp >= CAST(1797158400 AS TIMESTAMPSECOND)
  AND l.timestamp < CAST(1797158700 AS TIMESTAMPSECOND)
WHERE s.trace_id = 'cffb5abd9c2a4fb59ea2492f7ec69284'
  AND s.timestamp >= CAST(1797158400 AS TIMESTAMPSECOND)
  AND s.timestamp < CAST(1797158700 AS TIMESTAMPSECOND)
ORDER BY s.timestamp, s.span_id;
```

### SQL：TQL 作为 CTE（独立示例）

``` sql
WITH req AS (
  TQL EVAL (1797158400, 1797158700, '30s')
  sum by (scenario)(rate(demo_checkout_requests_total{service="gateway-service"}[5m]))
  AS req_per_sec
)
SELECT * FROM req LIMIT 3;
```

示例 Trace ID 来自这个 Demo 的历史流量。新部署请替换为下单响应的 `X-Trace-Id`，并换成匹配的 UTC 时间窗。表 ID、Region 分配和目录计数均可能随重建变化。数据汇总见 [前次数据盘点](greptimedb-data-report.md)；源码入口见 [GreptimeDB v1.3.2 固定版本](https://github.com/GreptimeTeam/greptimedb/tree/v1.3.2) 与 [版本说明](https://docs.greptime.com/release-notes/release-1-3-2)。本轮未调整部署、未发起业务写入或强制 Flush。
