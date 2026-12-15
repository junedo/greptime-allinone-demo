# GreptimeDB Data Audit and Analysis

DATA AUDIT / 01 · Data Snapshot

What the demo stores, whether collection was continuous, whether individual order outcomes can be reconciled with traces, and which figures should not be read as order counts or disk usage.

- GreptimeDB v1.3.2 Community cluster
- Rancher Desktop · Single node
- Cutoff: 2026-12-13 18:46:30 (UTC+8)
- Read-only collection · Static report

## Key figures

- **Application data domains: 3** — 1,362 base tables, including physical tables
- **Final order outcomes: 11,064** — 137 failures · 1.24%
- **Trace spans: 124,252** — 24,332 distinct trace IDs
- **Component logs: 90,901** — 3 applications + etcd + RustFS

## Contents

- [01 Key Findings](#01-key-findings)
- [02 Data Landscape](#02-data-landscape-three-databases-four-collection-paths)
- [03 Orders & Metrics](#03-orders-10927-succeeded-137-failed)
- [04 Trace Correlation](#04-traces-11064-of-24332-are-order-orchestration-traces)
- [05 Component Logs](#05-logs-22214-business-events-and-90901-component-logs)
- [06 Operations & Storage](#06-infrastructure-signals-and-storage-capacity)
- [07 Gaps & Recommendations](#07-three-priority-improvements)
- [08 Methods & Queries](#08-methods-and-verification-queries)

## 01. Key Findings

### Orders can be reconciled individually

The 11,064 final gateway events map one-to-one to 11,064 gateway orchestration traces. All 22,214 structured business events can be matched to a specific span.

### Injected scenarios drive most of the latency tail

Normal orders have a P95 of 4.74 ms; for payment failures, P95 is 923.31 ms. The slow-inventory scenario contains just 7 orders with latencies around 1.2 seconds, too few to extrapolate from.

### Container logs and business events are collected separately

Data is available for all five components. Application container logs retain Pod metadata, and RustFS emits native OTLP logs. For etcd, only the existing startup logs were verified; ongoing generation of new logs was not established.

### Infrastructure scrapes are healthy; retention is still undecided

At the cutoff, all seven scrape targets in `ops` reported 1. Series from the current and older RustFS instances can be distinguished. The database creation DDL for all three databases shows no explicit TTL.

This is **observability data**, not an order ledger. Count orders using final gateway events, assess performance using spans, and follow trends using counter deltas. Pod probes, payment retries, logs, and metric samples cannot be converted directly to order counts.

## 02. Data Landscape: Three Databases, Four Collection Paths

1.  **Business telemetry**\
    Gateway / Inventory / Payment → primary OTel Collector → `public` (application metrics, business events, traces)
2.  **Component logs**\
    Three applications + etcd standard output → separate collector; RustFS OTLP → dedicated Collector → `public.demo_component_logs`
3.  **Infrastructure metrics**\
    GreptimeDB / etcd / Collector / application Pods → Prometheus scraping → `ops`
4.  **RustFS metrics**\
    RustFS OTLP → dedicated Collector → Prometheus and recording rules → `rustfs`

Data flow. RustFS also serves as object storage for flushed GreptimeDB objects. That role is separate from the RustFS observability metrics database.

| Database | Base tables | Logical metric tables | Shared physical metric tables | Mito tables | Coverage |
|----|----|----|----|----|----|
| `public` | 116 | 109 | 1 | 6 | Business telemetry, HTTP, JVM, component logs, traces, and a WAL probe |
| `ops` | 526 | 525 | 1 | 0 | Grouped by name prefix: GreptimeDB 253 (including the physical table), etcd 126, Collector 37, application Pods 11; also Go, process, and others |
| `rustfs` | 720 | 719 | 1 | 0 | 713 with the RustFS prefix (including 13 recording-rule metric tables with colons in their names), plus scrape and target information |
| Total | 1,362 | 1,353 | 3 | 6 | Logical metric tables are not standalone Regions, and their count is not the number of time series |

Catalog metadata · Grouped by storage engine, not by what table names suggest

The table shows the initial catalog sample taken around 18:46:30. On recheck at 18:49:29, `rustfs` had grown from 720 to 750 base tables, while the counts for the other two databases were unchanged. Writes can add catalog entries, so the catalog SQL in the appendix returns the objects present when it runs, regardless of the business-event cutoff.

The system database `information_schema` (42 system table entries) and the internal database `greptime_private` (1 base table, 2 system table entries) are also visible but are excluded from application data counts. The six Mito tables comprise three core signal tables, two auxiliary trace index tables, and one WAL replay test table. Without a time filter, the auxiliary tables return 3 services and 19 operation index records, respectively. Their fixed timestamp of 2100-01-01 00:00 UTC is excluded from the business-event window.

## 03. Orders: 10,927 Succeeded, 137 Failed

The `demo_logs` table was used to extract the gateway’s `checkout.completed` and `checkout.failed` events. The 11,064 records correspond to 11,064 distinct trace IDs, with no observed duplicate final outcomes. All recorded failures came from injected inventory or payment failure scenarios. **1.24% is the demo’s observed failure rate, not a production failure rate**.

| Scenario         | Orders | Failures | P50      | P95      | Max      |
|------------------|--------|----------|----------|----------|----------|
| `normal`         | 10,913 | 0        | 2.76     | 4.74     | 198.07   |
| `payment_fail`   | 72     | 72       | 910.70   | 923.31   | 932.54   |
| `inventory_fail` | 65     | 65       | 1.64     | 2.81     | 8.57     |
| `payment_retry`  | 7      | 0        | 316.18   | 320.55   | 320.55   |
| `slow_inventory` | 7      | 0        | 1,211.06 | 1,216.09 | 1,216.09 |
| Overall          | 11,064 | 137      | 2.77     | 4.89     | 1,216.09 |

Final order outcomes and their corresponding gateway `checkout orchestration` spans · Latency in ms

Overall mean latency was 9.80 ms, and P99 was approximately 46.14 ms. Percentiles use `APPROX_PERCENTILE_CONT`. These timings are for the gateway orchestration span, not client end-to-end latency. The absence of final outcomes for unlisted scenarios does not mean the implementation does not support them.

| Bucket start (UTC+8) | Orders | Failures |
|----------------------|--------|----------|
| 12:30                | 24     | 6        |
| 16:30                | 4,795  | 0        |
| 17:30                | 13     | 1        |
| 18:00                | 6,072  | 128      |
| 18:30                | 160    | 2        |

Only 30-minute buckets with final outcomes are shown (UTC+8; labels mark bucket start times). The values on the right are orders / failures. The two consecutive buckets starting at 18:00 contain 6,232 orders, including 130 failures; they are not a record of any single script run. The last bucket counts only events before the cutoff.

### Why not use cumulative counter values as order counts?

The gateway counters contain **2,009 samples**. Taking deltas within each series, grouped by scenario, result, and instance, yields **11,054 known increments**; 9 initial samples have no previous value. The initial cumulative values add up to 10, which brings the total to exactly 11,064 in this snapshot. That explains the gap here, but it does not justify treating unknown baselines as zero in future analyses. The sum of the PromQL instant values at the cutoff is 11,040, which is also not the all-time order volume.

In the same window, the inventory request and payment request metric tables have 5,991 and 7,337 samples, respectively. The table tracking remaining inventory has 102,310 samples, and its instant vector at the cutoff contains 389 series. Sample counts, known deltas, payment attempts, and final gateway outcomes measure four different things. When aligning all three signals in 30-second buckets, metrics are grouped by export time, and logs and spans by event time.

## 04. Traces: 11,064 of 24,332 Are Order Orchestration Traces

| Service | Span rows | Distinct trace IDs per service | Spans marked ERROR |
|----|----|----|----|
| `gateway-service` | 70,997 | 15,505 | 648 |
| `inventory-service` | 26,542 | 15,478 | 65 |
| `payment-service` | 26,713 | 15,412 | 223 |
| Whole table | 124,252 | 24,332 | 936 |

- **Service participation:** Of the 11,064 order orchestration traces, 10,999 include three services and 65 include two services. The latter count matches the inventory failure scenario. Distinct counts per service cannot be added together.
- **Exact business-event correlation:** After deduplication on the composite key `trace_id + span_id`, matches were found for 11,064 / 11,064 gateway events and 11,150 / 11,150 payment events. The inventory service does not emit separate OTLP business events by design, but it has spans and container logs.
- **Payment retries are not separate orders:** There are 10,927 successful payment events and 223 failed payment attempts across 79 distinct traces. Failed payment attempts are not the same as final failures. The `STATUS_CODE_ERROR` rate of 0.75% is likewise measured per span.
- **Container log correlation:** Across the three applications, there are 90,756 container log records. Of these, 90,641 have well-formed trace and span IDs, and 90,640 match exactly (99.9989%). There was 1 unmatched gateway record, at 17:38:40. Even its trace ID was absent from the trace table before the cutoff, and the available evidence does not establish why it was missing.

For a given request, use its trace ID to open the trace, then match logs on both IDs. Joining on the trace ID alone mixes logs from other spans in the same request.

## 05. Logs: 22,214 Business Events and 90,901 Component Logs

`demo_logs` is for business-event analysis; `demo_component_logs` stores structured container logs and native RustFS runtime logs. Both tables are append-only, with a full-text index on the body and a skipping index on the trace ID. The component log table uses `log_source` to distinguish collection sources.

| Component / Source | Total rows | INFO | WARN | ERROR | Level unset | Earliest → Latest |
|----|----|----|----|----|----|----|
| Gateway / `container` | 37,163 | 36,781 | 329 | 1 | 52 | 13:33:07 → 18:46:26 |
| Inventory / `container` | 26,632 | 26,491 | 131 | 0 | 10 | 12:39:14 → 18:46:27 |
| Payment / `container` | 26,961 | 26,504 | 447 | 0 | 10 | 12:39:14 → 18:46:27 |
| etcd / `container` | 63 | 52 | 11 | 0 | 0 | 12:17:33 → 12:17:34 |
| RustFS / `otlp` | 82 | 79 | 3 | 0 | 0 | 18:43:12 → 18:46:12 |

All timestamps are for 2026-12-13 in UTC+8. Log levels are normalized to a common case before counting.

All four container log sources include the Pod name. Current native RustFS records do not contain this Kubernetes Resource field, and no synthetic trace IDs are added. In the hour before the cutoff, Gateway, Inventory, Payment, and RustFS contributed 19,616, 13,250, 13,509, and 82 records, respectively, to that event-time window; etcd contributed 0. Historical backfill is limited to files still on the node, so the earliest log timestamp does not establish the service start time or the full retention boundary.

## 06. Infrastructure Signals and Storage Capacity

### GreptimeDB / etcd

1 Frontend, 1 Meta, and 2 Datanodes, all on v1.3.2, run on the same Kubernetes node. All 7 scrape targets in `ops` report 1. etcd has a leader, 0 pending proposals, and about 23.16 MiB of backend space in use. The two Datanodes averaged about 1.00 and 1.59 WAL append batches per second over the last 5 minutes, respectively. These rates do not measure user order TPS.

### RustFS

The scrape target reports `up=1`. The raw readiness metric returns both the current and previous instances, with samples about 18 and 200 seconds old, respectively. Kubernetes shows only 1 Running RustFS Pod. With the freshness recording rules applied, the current capacity view shows 92.86 GiB of usable capacity, 43.59 GiB free, and 49.26 GiB used (about 53.05%). The missing-drive and stale-drive counts are both 0.

### Application Pods / JVM

All three application Pods are ready, and all current container restart counts are 0. Gateway / Inventory / Payment working sets are about 339.42 / 320.62 / 330.45 MiB, respectively; JVM heap in use is about 24.96 / 30.64 / 30.03 MiB. These memory metrics measure different things.

### Trace and metric layout

The trace table is partitioned by `trace_id` into 16 Regions, with about 7,240–8,357 rows per shard in the physical snapshot. Each of the three databases has 1 shared physical metric table. Multiple Datanodes on a single node do not provide multi-node high availability.

| Physical object                  | Region | Estimated rows | `disk_size` MiB |
|----------------------------------|--------|----------------|-----------------|
| `ops.greptime_physical_table`    | 1      | 9,565,920      | 32.52           |
| `public.greptime_physical_table` | 1      | 1,665,757      | 3.59            |
| `rustfs.greptime_physical_table` | 1      | 1,478,556      | 5.63            |
| `public.demo_component_logs`     | 1      | 90,914         | 48.16           |
| `public.demo_traces`             | 16     | 124,261        | 11.10           |
| `public.demo_logs`               | 1      | 22,214         | 0.78            |

`region_statistics` live estimates sampled after the data cutoff; key tables only

Across all 24 user Regions in the three databases, `disk_size` totals about 101.90 MiB. The three physical metric tables contain about 12.71 million rows and are counted only once, without adding their logical tables. Region statistics do not measure total S3 object size, actual PVC usage, WAL size, or compression ratio. RustFS capacity comes from its own metrics and does not measure GreptimeDB’s data volume or PVC quota.

Persistence: Flushed SSTs and manifests use RustFS S3. Each Datanode uses its own local WAL PVC, and dedicated etcd stores metadata. This read-only report does not establish whether recovery from object storage alone or cross-node failover works, or what RPO/RTO can be met during a failure.

## 07. Three Priority Improvements

1.  **Define retention policies and capacity alerts first.** No explicit TTL was found in the creation DDL for the three databases or in the key tables checked. Consider different retention windows for component logs, traces, and infrastructure metrics based on how they are used, and confirm the effective defaults before configuring TTL. The component log table is the largest single physical object in this snapshot by estimated Region `disk_size`. Observe its growth under normal load before projecting capacity instead of extrapolating from this concentrated backfill.
2.  **Alert on collection freshness.** Filter RustFS by current instance and sample age, and keep the freshness threshold in `rustfs:storage_snapshot:fresh`. Do not add capacity across current and older instances. Monitor etcd liveness with `up` and leader metrics, not the latest startup log. For collectors, consider tracking rejected data, send queues, and database write latency as well.
3.  **Make reconciliation a repeatable acceptance check.** Regularly record final outcomes without checkout spans and checkout spans without final outcomes, the log match rate on both IDs, and gaps in counter baselines. Group alerts and regression checks by `scenario` to avoid mistaking injected failures for actual incidents. If you need statistics on root causes, add a stable error-code field to final OTLP business events.

This report does not enumerate every time series, scan every logical metric table, export raw log bodies, or run a load test. Current health, complete historical collection, and the ability to recover from failures are separate questions.

## 08. Methods and Verification Queries

- **Environment:** `rancher-desktop` / `greptime-allinone-demo`. Read-only data was collected through the loopback endpoint using SQL and the Prometheus HTTP API. The report contains no credentials, order IDs, trace ID samples, or raw log bodies.
- **Time:** 2026-12-13 18:46:30 (UTC+8) = 10:46:30 UTC, Unix time in seconds: `1797158790`. Core statistics use event times `< cutoff`, starting with the earliest readable record in each table. PromQL is evaluated at that second. Catalog, Region, and Kubernetes values reflect live state at query time, not a transactionally consistent snapshot of the whole database.
- **Data coverage:** Component logs: 12:17:33–18:46:27; traces: 12:39:17–18:46:27; business events: 12:39:29–18:41:27. Representative `rustfs.up` samples begin around 16:50:39, and `ops.demo_business_pod_ready` samples around 17:39:02. The first timestamps are specific to each source. Displayed times are truncated to the second; MiB / GiB are binary units.

### SQL · Catalog, Component Logs, and Final Order Outcomes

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

### SQL · Exact Log Matching and Region Estimates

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

### PromQL · Operational Health, Series Age, and Capacity

``` promql
ops    | up
ops    | etcd_server_has_leader
ops    | max by (service) (demo_business_pod_ready)
rustfs | time() - timestamp(rustfs_runtime_readiness_ready)
rustfs | rustfs:storage:current{source_metric="rustfs_cluster_capacity_free_bytes"}
public | sum by (scenario,result) (increase(demo_checkout_requests_total{service="gateway-service"}[30m]))
```

The value to the left of the vertical bar selects the database and is not part of the PromQL expression. `increase` can extrapolate and return fractional values, so it is not the source of order counts in this report.

Project references: `sql/01_trace_logs.sql` (correlation on both IDs), `sql/02_three_signals.sql` (time buckets / deltas), `deploy/base/20-collector.yaml` (signal routing), `deploy/base/rustfs-rules/rustfs-storage.yml` (capacity freshness rules), `deploy/greptime/values.yaml` (persistence). See also: [GreptimeDB Region statistics documentation](https://docs.greptime.com/zh/reference/sql/information-schema/region-statistics) (optional; the report itself works offline).
