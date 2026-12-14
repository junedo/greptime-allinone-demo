# GreptimeDB All-in-One Demo

[English](README.md) · **简体中文** · [日本語](README.ja.md)

## 项目简介

这是一个在本地 Kubernetes 上运行的可观测性 Demo。它用网关、库存和支付三个服务模拟下单，验证如何从 Grafana 上的异常指标下钻到具体请求、失败的 Span 和关联日志。

## GreptimeDB 优势

- **三类信号共用一个后端**：统一存储指标、日志和 Trace，无需为每类信号单独部署存储后端。
- **从指标异常定位到具体请求**：在 Grafana 用 PromQL 发现支付失败率上升，再用 SQL 按时间、服务和场景关联三类信号，并用 Trace ID 和 Span ID 精确匹配失败的支付尝试与业务日志。
- **复用现有采集与看板**：沿用 OpenTelemetry、Prometheus 和 Grafana，在同一处排查下单链路和基础设施状态。

## 技术栈

- **应用**：Java 21、Spring Boot 3.3.5、Maven
- **采集与展示**：OpenTelemetry Collector、Prometheus、Grafana
- **存储**：GreptimeDB 社区版 v1.3.2、RustFS（S3 兼容对象存储）、etcd
- **部署**：Rancher Desktop 单节点 ARM64 Kubernetes、Helm、Kustomize

## 技术架构

网关先调用库存服务，再调用支付服务；支付服务可模拟失败和重试。OpenTelemetry Collector 汇集业务与基础设施的观测数据，其中 RustFS 指标经 Prometheus 转发。Grafana 使用 SQL 和 PromQL 查询 GreptimeDB。

GreptimeDB 集群由 1 个 Frontend、1 个 Metasrv 和 2 个 Datanode 组成。已刷盘的表数据存入共享 RustFS；每个 Datanode 使用独立的本地 WAL 卷；集群元数据保存在专用 etcd 中。

## 验证结果

以下结果来自 2026-12-13 的本地验证：

| 验证项 | 结果 |
| --- | --- |
| 自动端到端验收 | 正常下单、慢库存、支付失败、支付重试四个场景通过。核对了跨服务 Trace、日志精确匹配、三信号时间桶关联，以及 Grafana 的 SQL / PromQL 查询。 |
| 只读数据盘点 | 11,064 条网关订单终态事件与 11,064 条下单 Trace 一一对应；137 笔失败均为 Demo 注入。另记录了 124,252 个 Span 和 90,901 条组件日志。 |
| 人工存储实验 | 在 RustFS 中确认了已刷盘的业务日志、Trace 和指标；同一 Datanode 重启后，使用原 WAL 卷恢复了尚未刷盘的测试记录。未验证跨节点接管或仅靠对象存储恢复。 |

复验工具：[端到端验收脚本](scripts/verify-e2e.sh)

## 参考文档

- [GreptimeDB 技术架构与原理](greptimedb-architecture-analysis.html)：表模型、存储架构与跨信号分析。
- [GreptimeDB 数据盘点与分析报告](greptimedb-data-report.html)：实测数据快照、统计口径与复查查询。
