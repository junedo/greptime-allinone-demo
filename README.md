# GreptimeDB All-in-One Demo

**English** · [简体中文](README.zh-CN.md) · [日本語](README.ja.md)

## Project Overview

This observability demo runs on a local Kubernetes cluster. It simulates checkout across gateway, inventory, and payment services to show how to drill down from an anomalous metric in Grafana to the affected request, the failing span, and its associated logs.

## Why GreptimeDB?

- **One backend for all three signals:** Store metrics, logs, and traces together without deploying a separate storage backend for each signal.
- **From a metric anomaly to a specific request:** Use PromQL in Grafana to spot a rise in the payment failure rate, then use SQL to correlate the three signals by time, service, and scenario. Match a failed payment attempt to its business logs using both the trace ID and span ID.
- **Keep your existing collection and dashboards:** Use OpenTelemetry, Prometheus, and Grafana to investigate checkout traces and infrastructure health in one place.

## Technology Stack

- **Application:** Java 21, Spring Boot 3.3.5, Maven
- **Collection and visualization:** OpenTelemetry Collector, Prometheus, Grafana
- **Storage:** GreptimeDB Community Edition v1.3.2, RustFS (S3-compatible object storage), etcd
- **Deployment:** Single-node ARM64 Kubernetes on Rancher Desktop, Helm, Kustomize

## Architecture

The gateway calls inventory first, then payment. The payment service can simulate failures and retries. OpenTelemetry Collectors gather application and infrastructure telemetry, with RustFS metrics forwarded through Prometheus. Grafana queries GreptimeDB using SQL and PromQL.

The GreptimeDB cluster has one Frontend, one Metasrv, and two Datanodes. Flushed table data goes to shared RustFS storage, each Datanode has its own local WAL volume, and dedicated etcd stores cluster metadata.

## Validation Results

The following results are from local validation on 2026-12-13:

| Check | Result |
| --- | --- |
| Automated end-to-end verification | All four scenarios passed: successful checkout, slow inventory, payment failure, and payment retry. Checks covered cross-service traces, exact log-to-span matching, time-bucket correlation across all three signals, and Grafana SQL and PromQL queries. |
| Read-only data audit | 11,064 terminal checkout events from the gateway matched 11,064 checkout traces one-to-one. All 137 failed orders came from injected failures. The snapshot also contained 124,252 spans and 90,901 component logs. |
| Manual storage experiments | Flushed business logs, traces, and metrics were found in RustFS. After restart, the same Datanode recovered an unflushed test record from its original WAL volume. Cross-node failover and recovery from object storage alone were not verified. |

To reproduce the checks: [End-to-end verification script](scripts/verify-e2e.sh)

## Reference Documents

- [GreptimeDB Architecture and Internals](greptimedb-architecture-analysis.en.html): Table models, storage architecture, and cross-signal analysis.
- [GreptimeDB Data Audit and Analysis Report](greptimedb-data-report.en.html): The measured data snapshot, how the numbers were calculated, and queries to reproduce the findings.
