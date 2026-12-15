# From Wide Tables to Cross-Signal Analysis

Architecture analysis · GreptimeDB v1.3.2

Using the pinned GreptimeDB source and the checkout demo, follow a metric sample, a span, and a log record from ingestion to storage, then see how metadata-driven routing and SQL bring them together in a single investigation.

- Open-source Community Edition v1.3.2
- Rancher Desktop: 1 Frontend / 1 Metasrv / 2 Datanodes
- Source findings, measured results, and inferences labeled separately
- 2026-12-13 · Local read-only verification

## Three measured results

- **1,383 → 3** — Logical metric tables → shared physical metric tables in this catalog snapshot
- **16 → 1** — Regions in the query plan before and after adding a trace ID filter, with the same time window
- **10 / 2** — Spans in the example trace / matching business events

## Contents

- [01 Architecture](#01-all-in-one-means-a-unified-table-model-and-execution-stack-not-one-table-for-everything)
- [02 Two Wide Table Models](#02-two-wide-table-models-keep-context-in-one-row-or-share-physical-columns-across-tables)
- [03 Mito Storage](#03-mito-from-wal-and-memory-to-columnar-files-with-scan-pruning)
- [04 Metadata](#04-three-kinds-of-metadata-etcd-metric-engine-metadata-regions-and-the-mito-manifest)
- [05 Cross-Signal Analysis](#05-cross-signal-analysis-a-shared-execution-framework-distinct-business-semantics)
- [06 Trade-offs](#06-where-the-efficiency-comes-from-and-what-not-to-assume)
- [07 Verification](#07-how-to-verify-these-findings-in-the-demo)

## 01. All-in-One means a unified table model and execution stack, not one table for everything

GreptimeDB represents signals as tables with a time index, tags, and fields. **At write time, the signal determines the table and layout. At read time, the same SQL execution framework can correlate the signals.** Logs and traces remain in separate event tables; hundreds or thousands of small metric tables share physical wide tables. Routing determines which regions a batch goes to, not Grafana or the name of a log.

**Frontend · Protocols and planning**\
Handles OTLP, Remote Write, SQL, and PromQL. Resolves tables and partition rules, groups writes, and plans queries.

**Metasrv · Control plane**\
Stores table definitions, region routes, and coordination state in etcd. Receives heartbeats and issues invalidation and lifecycle instructions.

**Datanode · Data plane**\
Executes region writes and scans. Mito manages the WAL, memory, and SSTs; the Metric Engine runs on top of Mito to share metric storage.

**Data and control flow**

``` text
App / main Collector ──OTLP─────────────────┐
Ops metrics / main Collector ──OTLP─────────┼──→ Frontend ──Partitioning & routing──→ Datanode
RustFS / dedicated Prometheus ─Remote Write─┘      │                                    ├─ Local WAL PVC
Grafana ──SQL / PromQL──────────────────────────────┤                                    └─ SSTs, indexes, manifest → RustFS S3
                                                   └···Table and route cache··· Metasrv → etcd
```

The three business services write to `public`. The main Collector sends the infrastructure metrics it scrapes to `ops`, and a dedicated Prometheus sends RustFS metrics to `rustfs`. Component logs go to `public.demo_component_logs` via filelog or native OTLP from RustFS. The dedicated Prometheus still handles temporary buffering and recording rules, but Grafana does not use it as the data source for its queries. See the [Demo README](README.md) for details.

Source: [Rows to regions](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/operator/src/req_convert/common/partitioner.rs#L139-L155) · [Regions to leaders](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/operator/src/write_dispatcher.rs#L603-L640) · [Metasrv design](https://docs.greptime.cn/contributor-guide/metasrv/overview/)

## 02. Two wide table models: keep context in one row or share physical columns across tables

| Signal / Demo table | What one row represents | Columns and keys | Physical layout |
|----|----|----|----|
| Logs `demo_logs` / `demo_component_logs` | One OTLP LogRecord | Nanosecond time index; the body, severity, and both IDs are fields. Resource, scope, and log attributes remain in JSON. The default log tags are `service_name` and `scope_name`, and the component table also extracts `log_source`. | Two separate append-only Mito tables. The body has a full-text index, and `trace_id` has a Bloom skipping index. |
| Trace V1 `demo_traces` | One span, not a whole trace | Nanosecond start and end times, duration, parent and child IDs. `service_name` is a tag. Attributes such as `span_attributes.scenario` are flattened into fields, while events and links remain in JSON. | A separate append-only Mito table. `trace_id` is both a partition column and a skipping-index column, but it is **not** a primary-key tag. |
| Metrics `demo_checkout_requests_total` | One sample from a time series | Millisecond time index and a numeric value column. Tags include `service`, `scenario`, `result`, `instance_id`. | A Metric Engine logical table. Samples from multiple metrics share `public.greptime_physical_table`; each row records which logical table it belongs to. |

### Wide event tables: preserve context without flattening every attribute

Logs expose common columns for direct filtering or joins and keep rarely used attributes in JSON. Use `x-greptime-log-extract-keys` to extract columns as needed. Trace V1 flattens attributes into typed, prefixed columns; missing attributes are NULL. The rules allow columns to be added in a controlled way, but do not guarantee automatic conversion for every type conflict. `append_mode=true` preserves events: two records from the same service at the same timestamp are not treated as an update to one row. The demo does not use Trace V2’s JSON2 attribute model.

Source: [Fixed log columns](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/servers/src/otlp/logs.rs#L211-L359) · [Attribute extraction](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/servers/src/otlp/logs.rs#L559-L675) · [Trace V1 attribute flattening](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/servers/src/otlp/trace/v1.rs#L426-L468) · [Trace partitioning and indexing](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/operator/src/insert.rs#L1283-L1327)

### Physical wide tables for metrics: share one region layout instead of creating files for every metric

**Logical-to-physical metric table mapping**

``` text
public.demo_checkout_requests_total  #1571 ───┐
Other logical metrics in the same schema ─────┼→ public.greptime_physical_table #1418
                                              ├─ Mito data group 0: time, value, shared tags, internal keys
                                              └─ Mito metadata group 1: logical region / column mapping (ts / k / v)

Conceptual write: (__table_id=1571, __tsid, TAG..., timestamp, value)
Logical table read: rewrite the projection to physical columns and add __table_id = 1571
```

1.  **Column sharing:** Tags with the same name use the same physical column across metrics. A new tag can add a nullable column to the shared region, and the engine also registers the logical table’s own column mapping. Each table still has its own view of the columns. Sharing neither replaces SQL table names nor fills missing tags with zeros.
2.  **Storage keys:** `__table_id` identifies the metric’s logical table. `__tsid` hashes the names and values of non-NULL tags to identify the series independently of the timestamp and sample value. The physical key prefix is `(__table_id, __tsid)`, and the original tags are preserved. The default sparse path can encode the internal keys and the actual tags into a binary primary key. These two columns are internal to the engine, so do not expect `SHOW CREATE TABLE` to display them.
3.  **Read and write translation:** The engine derives the logical table ID from the logical region ID, then sends the write to the data region. For scans, it rewrites the column projection, preserves user filters, and adds a predicate on the logical table ID. A direct query against the physical table does not add that filter automatically. Isolation comes from the table targeted by the request and from permissions, not from separate physical resources.

**Measured in the demo:** Logical metric tables by schema: `public` 109, `ops` 525, and `rustfs` 749. Each schema has one physical metric table, so 3 physical tables serve 1,383 logical tables in total. In `public`, the example logical table’s DDL shows only 12 columns, while the physical table’s DDL shows 39. These figures demonstrate sharing, not a compression ratio, a total region count, or a time series count. The catalog changes as writes arrive; the earlier [data audit](greptimedb-data-report.en.md) is a snapshot from a different time.

Source: [Options and region groups](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/store-api/src/metric_engine_consts.rs#L19-L70) · [Physical primary key](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/engine/create.rs#L521-L592) · [TSID algorithm](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/row_modifier.rs#L181-L249) · [Read plan rewriting](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/engine/read.rs#L140-L240) · [Adding columns and refreshing mappings](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/engine/alter.rs#L114-L216) · [Writing region metadata](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/metadata_region.rs#L633-L666)

## 03. Mito: from WAL and memory to columnar files with scan pruning

A region is the unit of sharding for reads, writes, and recovery. It tracks the active and frozen memtables, the SST version visible to readers, and the write watermark. Mito backs both Metric Engine groups, data and metadata; logs and traces use Mito directly.

1.  **Write path:** The Frontend groups rows by the partition expression, looks up the current leader, and sends the rows to the Datanode. A Mito worker assigns row sequence numbers to mutations and appends them to the WAL in batches through LogStore before updating the memtable and commit watermark. The normal path does not write to S3 for every record. Whether the WAL is synced or skipped depends on the provider and options. The demo uses `raft_engine`, `sync_write=true`, and a dedicated local WAL PVC.
2.  **Publishing a flush:** The active memtable is frozen, and new writes go to a new memtable. A background task writes the frozen data to L0 Parquet SSTs, generates file metadata, and uses `RegionEdit` to publish the added files and `flushed_entry_id` / `flushed_sequence`. Once the manifest is durable, Mito switches the in-memory version and marks the old WAL data as eligible for reclamation. Appending to the WAL does not mean the SSTs have been uploaded, and eligibility for reclamation does not mean files are deleted immediately.
3.  **Compaction:** Typically, compaction selects candidate SSTs by time window, rewrites immutable columnar files, and adds the new files and removes the old ones in the same manifest edit. This reduces the number of overlapping files that reads must merge. The actual selection, deduplication or merging, and file reclamation depend on the mode, TTL, and the version being read. Compaction does not advance the flush or WAL watermark.
4.  **Recovery:** On opening a region, Mito loads the manifest checkpoint and subsequent versions’ deltas to reconstruct the set of SSTs and the persisted watermark. Normal recovery then replays the WAL starting at `max(replay_checkpoint, flushed_entry_id) + 1`. The row sequence and WAL entry ID track distinct kinds of progress, and neither is the Metasrv route version.

Source: [Updating the memtable after WAL append](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/worker/handle_write.rs#L105-L149) · [Submitting the flush edit](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/flush.rs#L514-L545) · [Publishing and reclaiming](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/worker/handle_flush.rs#L442-L482) · [Compaction edit](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/compaction/compactor.rs#L819-L845) · [Recovery watermarks and replay](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/region/opener.rs#L925-L1007) · Demo: [WAL configuration](deploy/greptime/config/datanode.toml)

### On-disk layout and scan pruning work together

The Parquet columnar layout of SSTs lets scans read only the fields they need. The flat format in the source, for example, stores a binary primary key, sequence, and operation type alongside user data. These internal columns let readers merge batches correctly, handle deletes, and deduplicate according to the table mode. Indexed SSTs can use separate Puffin files for indexes such as full-text, Bloom, and inverted indexes. Parquet row-group statistics and indexes can skip data that cannot match. Reads also need to consider unflushed memtables, not just the files in object storage.

Source: [Example of internal Parquet columns](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/sst/parquet/flat_format.rs#L1438-L1456) · [Parquet / Puffin locations](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/sst/location.rs#L47-L66) · [Collecting memtables and candidate SSTs](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/read/scan_region.rs#L510-L599) · [Row-group pruning](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/sst/parquet/reader.rs#L878-L965)

**RustFS object path layout**

``` text
greptime/data/greptime/public/
├─ 1026/1026_0000000000/       # demo_traces, region 0
│  ├─ <SST>.parquet
│  ├─ index/<SST>.puffin
│  └─ manifest/<20-digit-version>.json
└─ 1418/1418_0000000000/       # Shared physical metric table
   ├─ data/                  # Data group: SST / index / manifest
   └─ metadata/              # Logical region / column mapping group: SST / manifest
```

This tree summarizes the demo’s RustFS object listing, omitting file IDs. The original listing is kept in the verification workspace and is not distributed with the source. It also included `.checkpoint` and `_last_checkpoint`, but not every region has a checkpoint or an index at all times. An object listing does not measure actual PVC usage or benchmark performance. The earlier WAL experiment recovered data on the same Datanode using its original PVC; it did not verify recovery after disk loss.

## 04. Three kinds of metadata: etcd, Metric Engine metadata regions, and the Mito manifest

| Where it lives | Questions it answers | What it does not do |
|----|----|----|
| etcd / Metasrv | Which table ID does this name map to? What columns does the table have? Which nodes host the physical regions? | It does not store telemetry rows or track SST or WAL state. |
| Metric Engine metadata region | Which logical regions are attached to this shared physical region group? How do their logical columns map to physical columns? | It does not handle leader election or routing across nodes, and it does not replace the table definitions in etcd. |
| Mito Manifest | Which SSTs belong to the current version of this region? Up to what WAL watermark has it flushed? | It does not store the global table-name catalog or determine the region leader. |

### etcd key-value store: look up the ID by name, then the definition and route by ID

The Chroot KV backend prepends the demo’s `storeKeyPrefix=greptime-allinone-demo` byte for byte, with **no slash inserted automatically**. Logical keys are segmented UTF-8 strings; numeric IDs are decimal. The main values listed below are structured JSON, but not all etcd values necessarily use this encoding.

| Logical key (before the project prefix is prepended) | Value structure | Purpose |
|----|----|----|
| `__table_name/{catalog}/{schema}/{table}` | `TableNameValue { table_id }` | Resolves the logical name to a table ID and supports listing table names by schema prefix. |
| `__table_info/{table_id}` | `TableInfoValue { table_info, version }`; `table_info.meta` contains the schema, engine, keys, and options. | DDL, column types, and table semantics. The `version` field is not the etcd revision. |
| `__table_route/{table_id}` | An enum tagged with `type`. A `physical` route stores `region_routes`, version information, and other fields. A `logical` route points only to `physical_table_id`. | Region partitions and leaders/followers. Changes to a physical route do not require rewriting every logical route that points to it. |
| `__dn_table/{node_id}/{table_id}` | `DatanodeTableValue`: leader and follower RegionNumber lists, plus flat fields for `engine`, `region_storage_path`, region and WAL options, and more. | At startup, a Datanode uses its node prefix to list and open the regions it should serve. |

**Selected fields from local etcd values**

``` text
greptime-allinone-demo__table_name/greptime/public/demo_checkout_requests_total
    → {"table_id":1571}
greptime-allinone-demo__table_route/1571
    → {"type":"logical","physical_table_id":1418}
greptime-allinone-demo__table_route/1418
    → {"type":"physical","region_routes":[…]}       # 1 in this run; leader on node 2

greptime-allinone-demo__table_name/greptime/public/demo_traces
    → {"table_id":1026}
greptime-allinone-demo__table_route/1026
    → {"type":"physical","region_routes":[…]}       # 16; 8 leaders each on nodes 1 and 2
__dn_table/1/1026 / __dn_table/2/1026 (deployment prefix omitted on this line)
    → Node 1 holds even RegionNumbers; node 2 holds odd RegionNumbers; both follower lists are empty
```

`RegionId = (table_id << 32) | region_number`. The low 32 bits are split into the high 8 bits for the group and the low 24 bits for the sequence. For example, table ID 1026 and RegionNumber 12 combine to give `4406636445708`, which also appears in the measured query plan below. SQL system views are projections: the region ID shown for a logical table does not prove that the table has its own physical route in etcd.

**How metadata is updated:** When creating a physical table, the process locks the table name, checks whether it exists, and groups changes to the name mapping, table definition, route, node index, and related metadata in one transaction. When updating a table definition or physical route, compare-and-swap (CAS) checks the raw bytes of the previous value that was read, not just its JSON `version` field. The node index does not require a separate CAS. This key-value transaction protects control-plane metadata; it is not a cross-region data write transaction.

Source: [Prefix wrapper](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/kv_backend/chroot.rs#L155-L246) · [TableInfoValue](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/table_info.rs#L83-L114) · [Route enum](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/table_route.rs#L41-L113) · [Node index](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/datanode_table.rs#L39-L143) · [RegionId encoding](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/store-api/src/storage/descriptors.rs#L29-L94) · [Combined table creation transaction](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key.rs#L828-L907) · [Previous-value comparison](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/table_info.rs#L151-L192) · [Manifest fields](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/manifest/action.rs#L132-L169)

## 05. Cross-signal analysis: a shared execution framework, distinct business semantics

In this version, SQL and PromQL use different entry points. `PromPlanner` builds a DataFusion logical plan for PromQL. SQL can scan logical metric tables directly or use `TQL EVAL` in a CTE to get a PromQL result set. The distributed planner generates `MergeScan` for subplans eligible for pushdown, selects regions using partition predicates, and sends the subplans to Datanodes. The default handler reads from region leaders. Not all joins, aggregations, and expressions are pushed down to Datanodes, but you do not have to export data to another database to correlate it.

Source: [PromQL logical planning entry point](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/query/src/planner.rs#L324-L359) · [MergeScan construction and fallback](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/query/src/dist_plan/planner.rs#L174-L235) · [Partition pruning by predicate](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/query/src/dist_plan/planner.rs#L279-L376) · [Substrait / Arrow Flight](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/client/src/region.rs#L75-L116) · [TQL in CTEs](https://docs.greptime.cn/user-guide/query-data/cte)

### Path A: from trends to details, joining on three keys

[The demo’s three-signal SQL](sql/02_three_signals.sql) does not depend on TQL. It finds a prior baseline for the cumulative counter by scenario, result, and instance. It uses `LAG` to compute increments and treats a drop as a reset. If there is no baseline for the first sample, its increment is NULL. The query separately aggregates metric deltas, checkout orchestration spans, and terminal gateway logs, then joins them on **UTC 30-second bucket + service + scenario**. Metrics are bucketed by export time; spans and logs use event time. The query takes the union of keys to keep buckets where one or more signals are missing and avoids the row multiplication of joining all three raw datasets directly.

### Path B: match the exact request and span

[Find the trace ID for a bucket](sql/03_bucket_traces.sql), then use the [exact correlation SQL](sql/01_trace_logs.sql) to narrow candidates by `trace_id` and a half-open time window before left-joining business logs on `trace_id + span_id`. Joining on the trace ID alone would attach unrelated logs within the same request to every span. In the 10:40–10:45 UTC window, the successful example request returns 10 spans and matches two events, `checkout.completed` and `payment.attempt.completed`. Spans without business logs still appear.

**Reproducible pruning:** Using the same time window, the plan lists 16 trace regions with the time filter alone. Adding the example `trace_id` makes `MergeScanExec` list only region `(1026, 12)`. This demonstrates partition pruning. It does not demonstrate an index hit or a 16× latency improvement. Within the region, SST, row-group, and index pruning are separate steps, and the final predicate still has to be evaluated.

This run also verified that `TQL EVAL` returns metric rows inside a SQL CTE. That is an optional mixed-query capability, not how the demo’s existing three-signal SQL works. Aligning time windows neither establishes a one-to-one link between a metric sample and a particular request nor demonstrates causality. Cross-signal correlation keys come from the application, Collector, and normalization rules; the database does not fill in missing context.

## 06. Where the efficiency comes from, and what not to assume

| Mechanism | What it saves | Costs and how to verify them |
|----|----|----|
| Shared metric data and columns | Many small metric tables share physical regions, memtables, and files instead of maintaining their own. Tags with the same name can be stored in the same column. | Logical catalog entries still exist, and tag cardinality still determines the number of series. Shared partitions serve reads and writes from multiple metrics. Monitor column growth, active series, and region write hotspots. |
| Batched WAL writes, flushing, and compaction | Combines small writes into batches and immutable columnar objects, so individual events do not need to be written directly to remote storage. | Memory pressure, background merges, and object access still have costs. Measure WAL latency, resource use and backlogs for flushes and compactions. Object count is not a throughput metric. |
| Partitioning, projection, and indexes | Partitioning reduces the number of remote targets. Projection reads fewer columns. Time bounds and indexes narrow the set of candidate files or row groups. | Partitioning by trace ID helps exact ID lookups, but time-only or overview queries can still scan multiple regions. Indexes add write, storage, and merge costs. Start with `EXPLAIN`, then assess using measured scan bytes, latency, and other metrics. |
| Cross-signal analysis in SQL | Reduces manual alignment, data copying, and duplicate modeling across backends. | Wide time windows, many joins, or high-cardinality queries can compete with writes. Select columns and narrow the time and service filters before aggregating or joining. Set retention policies and query budgets separately for each signal. |

**Limits of this demo:** The two Datanodes distribute shards on one host; they are not two replicas. Metasrv and etcd each have one replica. Automatic region failover is disabled, and the WAL uses local volumes. Evaluate external observability probes, specific TTLs, capacity, and recovery guarantees separately. This report did not run load benchmarks or controlled cost comparisons and does not estimate production throughput or RPO/RTO.

## 07. How to verify these findings in the demo

From the project root, run `python3 -B scripts/port-forward-consoles.py` to set up local port forwarding (see the [README](README.md) for a project overview). Open GreptimeDB Dashboard on the actual port printed by the script and select `public`. First confirm the version is `1.3.2` so you do not accidentally connect to another local instance. etcdkeeper connects only to this demo’s etcd. Open the full keys listed on this page to inspect their JSON values; no write access is needed.

### SQL: version, logical table mapping, and trace routing

``` sql
SELECT version();
SHOW CREATE TABLE demo_checkout_requests_total;
SHOW CREATE TABLE greptime_physical_table;
SELECT peer_id, is_leader, COUNT(*) AS regions
FROM information_schema.region_peers
WHERE table_schema = 'public' AND table_name = 'demo_traces'
GROUP BY peer_id, is_leader ORDER BY peer_id;
```

### SQL: compare region pruning and correlate using two keys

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

### SQL: TQL as a CTE (standalone example)

``` sql
WITH req AS (
  TQL EVAL (1797158400, 1797158700, '30s')
  sum by (scenario)(rate(demo_checkout_requests_total{service="gateway-service"}[5m]))
  AS req_per_sec
)
SELECT * FROM req LIMIT 3;
```

The example trace ID comes from historical demo traffic. For a fresh deployment, use the `X-Trace-Id` response header from a checkout request and substitute the matching UTC time window. Table IDs, region assignments, and catalog counts may change when the demo is rebuilt. See the [earlier data audit](greptimedb-data-report.en.md) for a data summary and the [pinned GreptimeDB v1.3.2 source](https://github.com/GreptimeTeam/greptimedb/tree/v1.3.2) and its [release notes](https://docs.greptime.com/release-notes/release-1-3-2) for source and release information. This verification did not change the deployment, generate business writes, or force a flush.
