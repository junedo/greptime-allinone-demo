#!/usr/bin/env python3
"""Regenerate deploy/base/40-grafana.yaml after changing dashboard or SQL sources."""
import argparse
import json
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'sql'))
from demo_queries import substitute, template

OUT = ROOT / 'deploy/base/40-grafana.yaml'
NAMESPACE = 'greptime-allinone-demo'
PUBLIC = {'type': 'prometheus', 'uid': 'greptime-prom-public'}
OPS = {'type': 'prometheus', 'uid': 'greptime-prom-ops'}
RUSTFS = {'type': 'prometheus', 'uid': 'greptime-prom-rustfs'}
GREPTIME_CLUSTER = ROOT / 'grafana/greptimedb-v1.3.2/cluster.json'
SQL = {'type': 'mysql', 'uid': 'greptime-sql-public'}
TIME = 'from=${__from}&to=${__to}'
BOUNDS = dict(from_utc_s='${__from:date:seconds}', to_utc_s='${__to:date:seconds}')

# Unmodified JSON from https://github.com/rustfs/rustfs/tree/1.0.7 (Apache-2.0).
# docker/ mirrors .docker/observability/grafana/dashboards/;
# deploy/ mirrors deploy/observability/grafana/.
RUSTFS_DIR = ROOT / 'grafana/rustfs-1.0.7'
RUSTFS_MAIN = RUSTFS_DIR / 'docker/rustfs.json'
RUSTFS_GROUPS = (
    ('grafana-rustfs-main-dashboard', (RUSTFS_MAIN,)),
    ('grafana-rustfs-dashboards', tuple(
        path for path in sorted(RUSTFS_DIR.glob('*/*.json')) if path != RUSTFS_MAIN
    )),
)


def selector(name):
    # Expected keys are URI-unreserved ASCII. Percent encoding preserves those keys and
    # keeps textbox/URL input from introducing quotes or backslashes in MySQL literals.
    return "'${" + name + ":percentencode}'"
# Prometheus scrape -> OTLP -> GreptimeDB adds _total to these verified counters.
OPS_COUNTER_NAMES = re.compile(r'\b(?:greptime_datanode_(?:heartbeat_send_count|region_request_fail_count)'
    r'|greptime_frontend_(?:heartbeat_(?:recv|send)_count|otlp_(?:logs|metrics|traces)_rows)'
    r'|greptime_meta_heartbeat_rate|greptime_mito_(?:cache_(?:eviction|hit|miss)|compaction_(?:input|output)_bytes)'
    r'|greptime_servers_(?:auth_failure_count|error|prometheus_remote_write_samples)|greptime_table_operator_ingest_rows)\b')
OPS_EXPRESSIONS = (
    ('Frontend 写入行数', 'sum by (instance) (rate(greptime_table_operator_ingest_rows_total[$__rate_interval]))'),
    ('Frontend SQL HTTP 查询', 'sum by (instance) (rate(greptime_servers_http_sql_elapsed_count[$__rate_interval]))'),
    ('Local WAL 追加频率', 'sum by (instance) (rate(greptime_logstore_op_elapsed_count{logstore="raft-engine",optype="append_batch"}[$__rate_interval]))'),
    ('Local WAL P99 追加耗时（秒）', 'histogram_quantile(0.99, sum by (instance, le) (rate(greptime_logstore_op_elapsed_bucket{logstore="raft-engine",optype="append_batch"}[$__rate_interval])))'),
    ('RustFS S3 请求错误（Datanode 客户端）', 'sum by (instance, operation, error) (rate(opendal_operation_errors_total{scheme="s3",error!="NotFound"}[$__rate_interval]))'),
    ('Collector 导出失败', 'sum by (exporter) (rate({__name__=~"otelcol_exporter_send_failed_(metric_points|log_records|spans)(_total)?"}[$__rate_interval]))'),
    ('WAL PVC 使用率（可选 kubelet 指标）', '100 * kubelet_volume_stats_used_bytes{namespace="greptime-allinone-demo"} / kubelet_volume_stats_capacity_bytes{namespace="greptime-allinone-demo"}'),
    ('etcd 活跃领导者', 'etcd_server_has_leader'),
)


def panel(id_, title, datasource, query, y, description='', kind='table', x=0, w=24, overrides=()):
    target = {'refId': 'A', 'datasource': datasource}
    target.update({'expr': query, 'range': True, 'instant': False} if datasource['type'] == 'prometheus'
                  else {'rawSql': query, 'rawQuery': True, 'editorMode': 'code', 'format': 'table'})
    return {'id': id_, 'title': title, 'description': description, 'datasource': datasource,
            'type': kind, 'gridPos': {'x': x, 'y': y, 'w': w, 'h': 8}, 'targets': [target],
            'fieldConfig': {'defaults': {}, 'overrides': list(overrides)}, 'options': {}}


def link(field, title, url):
    return {'matcher': {'id': 'byName', 'options': field},
            'properties': [{'id': 'links', 'value': [{'title': title, 'url': url}]}]}


def dashboard(uid, title, panels, variables=()):
    return {'uid': uid, 'title': title, 'schemaVersion': 39, 'timezone': 'utc', 'editable': False,
            'time': {'from': 'now-15m', 'to': 'now'}, 'panels': panels, 'tags': ['greptime-demo'],
            'templating': {'list': [{'name': name, 'label': label, 'type': 'textbox', 'query': '',
                                     'current': {'text': '', 'value': ''}} for name, label in variables]}}


def dashboards():
    bucket_ctes, _ = template('buckets').split('-- @bucket-output', 1)
    base_buckets = substitute(bucket_ctes, **BOUNDS)
    # Data links keep the original half-open window, including partial edge buckets.
    bucket_url = ('/d/greptime-demo-buckets/utc-buckets?' + TIME
                  + '&var-bucket=${__value.raw}&var-service=${__data.fields.service:percentencode}'
                  + '&var-scenario=${__data.fields.scenario:percentencode}')
    trace_url = '/d/greptime-demo-trace/exact-trace?' + TIME + '&var-trace=${__value.raw}'
    # Start with all scenarios: the bucket table is the authoritative service/scenario/time selection.
    prom_url = '/d/greptime-demo-buckets/utc-buckets?' + TIME
    ops_note = ('以目标镜像和 Collector 实际指标名/标签为准。无数据不等于 0；GreptimeDB 全部停止时有自监控缺口。'
                'WAL 回放以同节点/PVC 的受控实验与日志为证，不能用此面板代替。')
    business = [
        panel(1, '下单速率（按场景与结果）', PUBLIC,
              'sum by (scenario, result) (rate(demo_checkout_requests_total{service="gateway-service"}[$__rate_interval]))',
              0, '点击样本打开相同 UTC 窗口的三信号时间桶。', 'timeseries'),
        panel(2, '下单错误速率 · 点击下钻', PUBLIC,
              'sum by (scenario) (rate(demo_checkout_requests_total{service="gateway-service",result="error"}[$__rate_interval]))',
              8, 'PromQL rate 是异常线索，和 SQL 导出样本桶不等价。', 'timeseries'),
    ]
    for item in business:
        item['fieldConfig']['defaults']['links'] = [{'title': '查看同窗三信号时间桶', 'url': prom_url}]
    yield dashboard('greptime-demo-business', '下单 · 业务异常', business)
    bucket_description = ('bucket_utc 为 UTC Unix 秒；30 秒桶。NULL 代表缺测或无已知差分；0 是观测零增量。'
                          'known_deltas < metric_samples 表示至少一个序列样本缺基线。时间邻近不代表逐请求匹配或因果。')
    yield dashboard('greptime-demo-buckets', '下单 · UTC 三信号时间桶', [
        panel(1, '异常桶 · 失败或耗时 ≥ 1000 ms', SQL, base_buckets +
              'SELECT * FROM buckets WHERE known_errors > 0 OR failed_logs > 0 OR max_checkout_ms >= 1000\n'
              'ORDER BY bucket_utc DESC, service, scenario;', 0, bucket_description,
              overrides=[link('bucket_utc', '查看桶内 Trace', bucket_url)]),
        panel(2, '全部时间桶', SQL, substitute(template('buckets'), **BOUNDS), 8, bucket_description,
              overrides=[link('bucket_utc', '查看桶内 Trace', bucket_url)]),
        panel(3, '所选桶的 checkout Trace · 点击 Trace ID', SQL,
              substitute(template('bucket_traces'), **BOUNDS, bucket_utc_s=selector('bucket'),
                         service=selector('service'), scenario=selector('scenario')), 16,
              '点击上方桶设置三个键；只有带业务 span 的桶才有 Trace。',
              overrides=[link('trace_id', '查看同 Trace 的 span 和日志', trace_url)]),
    ], [('bucket', '桶 UTC 秒'), ('service', '服务'), ('scenario', '场景')])
    yield dashboard('greptime-demo-trace', '下单 · Trace 与日志', [
        panel(1, 'Trace span 与精确匹配日志', SQL,
              substitute(template('exact'), **BOUNDS, trace_id=selector('trace')), 0,
              'Trace ID 从桶内 checkout span 传入；日志按 trace_id 与 span_id 定位，使用同一 UTC 窗口。'),
    ], [('trace', 'Trace ID')])
    yield greptime_cluster_dashboard(ops_note)
    yield etcd_dashboard()
    yield business_runtime_dashboard()


def business_runtime_dashboard():
    services = 'gateway-service|inventory-service|payment-service'
    scope = f'namespace="{NAMESPACE}",service=~"{services}",service=~"${{module:regex}}"'
    pod_scope = scope + ',job="business-pods"'
    window = '$__rate_interval'
    panels = []
    y = 0
    column = 0

    def metric(name, extra='', *, pod=False):
        matcher = pod_scope if pod else scope
        return f'{name}{{{matcher}{"," + extra if extra else ""}}}'

    def grouped(func, expr, labels='service'):
        return f'{func} by ({labels}) ({expr})'

    def rate(name, extra='', by='service'):
        return grouped('sum', f'rate({metric(name, extra)}[{window}])', by)

    def quantile(q, name, extra='', by='service'):
        return f'histogram_quantile({q}, {rate(name + "_bucket", extra, by + ", le")})'

    def quantiles(name, extra='', by='service', legend='{{service}}'):
        return [(f'P{round(q * 100)} {legend}', quantile(q, name, extra, by)) for q in (0.50, 0.95, 0.99)]

    def ratio(part, total, labels='service'):
        return f'100 * (({part}) or on ({labels}) (0 * ({total}))) / ({total} > 0)'

    def group(title):
        nonlocal y, column
        if column:
            y += 8
        panels.append({'id': len(panels) + 1, 'type': 'row', 'title': title, 'collapsed': False,
                       'gridPos': {'x': 0, 'y': y, 'w': 24, 'h': 1}, 'panels': []})
        y += 1
        column = 0

    def chart(title, unit, queries, note='', *, pod=False, stat=False, threshold=None):
        nonlocal y, column
        source = OPS if pod else PUBLIC
        if isinstance(queries, str):
            queries = [('{{service}} · {{pod}}' if pod else '{{service}}', queries)]
        item = panel(len(panels) + 1, title, source, queries[0][1], y, note,
                     'stat' if stat else 'timeseries', column * 12, 12)
        item['targets'] = [{'refId': chr(65 + i), 'datasource': source, 'expr': expr,
                            'legendFormat': legend, 'instant': stat, 'range': not stat}
                           for i, (legend, expr) in enumerate(queries)]
        defaults = item['fieldConfig']['defaults']
        defaults.update(unit=unit, noValue='无数据')
        if threshold is not None:
            defaults['thresholds'] = {'mode': 'absolute', 'steps': [{'color': 'green', 'value': None},
                                                                  {'color': 'orange', 'value': threshold}]}
            defaults['custom'] = {'thresholdsStyle': {'mode': 'line'}}
        if stat:
            item['options'] = {'reduceOptions': {'calcs': ['lastNotNull'], 'fields': '', 'values': False},
                               'textMode': 'value_and_name', 'graphMode': 'none'}
        panels.append(item)
        column ^= 1
        if not column:
            y += 8

    modules = (('下单网关', 'checkout'), ('库存预留', 'inventory'), ('支付尝试', 'payment'))
    business_route = 'uri=~"/api/(checkout|inventory|payment)(/.*)?"'

    group('业务概览 · 吞吐、错误、耗时')
    chart('三模块吞吐', 'ops', [(name, rate(f'demo_{key}_requests_total')) for name, key in modules],
          '同一订单可能产生多次支付尝试；三条曲线不是三条独立订单流。')
    chart('三模块失败率', 'percent', [(name, ratio(rate(f'demo_{key}_requests_total', 'result="error"'),
                                                    rate(f'demo_{key}_requests_total'))) for name, key in modules],
          '各模块自身失败口径；无请求不报告 0%。')
    chart('三模块处理耗时 P95', 'ms', [(name, quantile(0.95, f'demo_{key}_duration_milliseconds')) for name, key in modules])
    chart('所选区间各模块完成量（估算）', 'short', [(name, f'sum(increase({metric(f"demo_{key}_requests_total")}[$__range]))')
                                                   for name, key in modules], 'Prometheus increase 会外推区间边界；不是订单审计结果。', stat=True)

    for name, key in modules:
        group(f'业务模块 · {name}')
        req = f'demo_{key}_requests_total'
        duration = f'demo_{key}_duration_milliseconds'
        chart(f'{name} · 场景与结果速率', 'ops', [('{{scenario}} · {{result}}', rate(req, by='scenario, result'))])
        chart(f'{name} · 处理耗时分位', 'ms', quantiles(duration, by='scenario', legend='{{scenario}}'),
              '从 Micrometer 毫秒直方图计算；空闲窗口没有延迟样本。')
        chart(f'{name} · 平均处理耗时', 'ms', [('{{scenario}}', f'{rate(duration + "_sum", by="scenario")} / ({rate(duration + "_count", by="scenario")} > 0)')])
        chart(f'{name} · 错误速率', 'ops', [('{{scenario}}', rate(req, 'result="error"', 'scenario'))])
        if key == 'checkout':
            chart('下游调用耗时 P95', 'ms', [(label, quantile(0.95, f'demo_downstream_{down}_milliseconds'))
                                            for label, down in (('库存', 'inventory'), ('支付', 'payment'))])
            chart('下游 HTTP 调用量', 'ops', [('{{client_name}} · {{status}}', rate('http_client_requests_milliseconds_count', by='client_name, status'))])
        elif key == 'inventory':
            chart('最低库存 SKU（最多 12 条）', 'short', [('{{product}} · {{instance_id}}', f'bottomk(12, {metric("demo_inventory_remaining_stock")})')],
                  '进程内 Demo 库存；限制可视化数量，不把 SKU 引入订单延迟维度。')
            chart('库存延迟场景触发', 'ops', [('{{scenario}}', rate('demo_inventory_reserve_inventory_delay_injected_total', by='scenario'))])
        else:
            chart('支付重试触发 / 人工故障注入', 'ops', [('重试 {{scenario}}', rate('demo_payment_charge_payment_retry_triggered_total', by='scenario')),
                  ('故障 {{scenario}}', rate('demo_payment_charge_payment_failure_injected_total', by='scenario'))], '按实际埋点统计；没有触发时可能无数据。')
            chart('支付重试场景：成功与错误尝试', 'ops', [('{{result}}', rate(req, 'scenario="payment_retry"', 'result'))], '错误尝试可能随后成功，不等同于订单终态错误。')

    group('Spring Boot · HTTP、启动、Tomcat 与日志')
    chart('业务 HTTP 请求速率', 'ops', [('{{service}} · {{method}} · {{uri}}', rate('http_server_requests_milliseconds_count', business_route, 'service, method, uri'))],
          '仅匹配业务路由，排除 Actuator、探针和首页流量。')
    chart('业务 HTTP 状态码', 'ops', [('{{service}} · {{status}}', rate('http_server_requests_milliseconds_count', business_route, 'service, status'))])
    chart('业务 HTTP 服务端耗时', 'ms', quantiles('http_server_requests_milliseconds', business_route))
    chart('HTTP 客户端耗时', 'ms', quantiles('http_client_requests_milliseconds', by='service, client_name', legend='{{service}} → {{client_name}}'))
    chart('启动与就绪耗时', 'ms', [('启动 {{service}}', metric('application_started_time_milliseconds')), ('就绪 {{service}}', metric('application_ready_time_milliseconds'))], stat=True)
    chart('Tomcat 活跃 / 历史最高会话', 'short', [('当前 {{service}}', metric('tomcat_sessions_active_current')), ('最高 {{service}}', metric('tomcat_sessions_active_max'))],
          '无状态 API 不创建会话时为零，不等同于 HTTP 并发。')
    chart('Tomcat 会话生命周期', 'ops', [(state + ' {{service}}', rate('tomcat_sessions_' + kind + '_total'))
                                         for state, kind in (('创建', 'created'), ('过期', 'expired'), ('拒绝', 'rejected'))])
    chart('Logback 事件速率（按级别）', 'ops', [('{{service}} · {{level}}', rate('logback_events_total', by='service, level'))])

    group('JDK · JVM、GC 与进程')
    chart('JDK 版本与进程运行时长', 's', [('{{service}} · {{version}} · {{vendor}}',
          f'({metric("process_uptime_milliseconds")} / 1000) * on(service, instance_id) group_left(version,vendor) {metric("jvm_info")}')], stat=True)
    chart('JVM 内存：已用 / 已提交', 'bytes', [(label + ' {{service}} · {{area}}', grouped('sum', metric(kind), 'service, instance_id, area'))
                                            for label, kind in (('已用', 'jvm_memory_used_bytes'), ('已提交', 'jvm_memory_committed_bytes'))])
    heap = grouped('sum', metric('jvm_memory_used_bytes', 'area="heap"'), 'service, instance_id')
    heap_max = grouped('sum', metric('jvm_memory_max_bytes', 'area="heap"') + ' > 0', 'service, instance_id')
    chart('JVM 堆使用率', 'percent', f'100 * ({heap}) / (({heap_max}) > 0)', '只对暴露正上限的 JVM 堆池计算使用率。', threshold=85)
    chart('JVM 内存池分布', 'bytes', [('{{service}} · {{id}}', metric('jvm_memory_used_bytes'))])
    chart('直接 / 映射缓冲区用量', 'bytes', [('{{service}} · {{id}}', metric('jvm_buffer_memory_used_bytes'))])
    chart('直接 / 映射缓冲区数量', 'short', [('{{service}} · {{id}}', metric('jvm_buffer_count_buffers'))])
    chart('GC 暂停分位', 'ms', quantiles('jvm_gc_pause_milliseconds'))
    chart('GC 暂停次数', 'ops', [('{{service}} · {{action}} · {{cause}}', rate('jvm_gc_pause_milliseconds_count', by='service, action, cause'))])
    chart('GC 开销', 'percentunit', metric('jvm_gc_overhead'), 'Micrometer 的 0–1 开销比例。')
    chart('JVM 分配 / 晋升速率', 'Bps', [(label + ' {{service}}', rate('jvm_gc_memory_' + kind + '_bytes_total'))
                                          for label, kind in (('分配', 'allocated'), ('晋升', 'promoted'))])
    chart('GC 后存活数据', 'bytes', [('存活 {{service}}', metric('jvm_gc_live_data_size_bytes')), ('上限 {{service}}', metric('jvm_gc_max_data_size_bytes'))])
    chart('JVM 平台线程', 'short', [(label + ' {{service}}', metric('jvm_threads_' + kind))
                                    for label, kind in (('活动', 'live'), ('峰值', 'peak'), ('守护', 'daemon'))],
          '来自 ThreadMXBean，不能当成 JDK 21 虚拟线程数量。')
    chart('JVM 平台线程状态', 'short', [('{{service}} · {{state}}', metric('jvm_threads_states'))])
    chart('已加载类 / 卸载速率', 'short', metric('jvm_classes_loaded'), '当前加载类数；卸载速率单独展示。')
    chart('类卸载速率', 'ops', rate('jvm_classes_unloaded_total'))
    chart('JIT 累计编译时间', 'ms', metric('jvm_compilation_time_milliseconds_total'))
    chart('进程 / JVM 所见系统 CPU 使用率', 'percentunit', [('进程 {{service}}', metric('process_cpu_usage')), ('系统 {{service}}', metric('system_cpu_usage'))],
          'JVM 进程/环境口径，不等于容器 Metrics API 的 CPU 核数。')
    chart('进程 CPU 消耗（核）', 'short', f'{rate("process_cpu_time_nanoseconds_total")} / 1e9')
    chart('进程文件描述符', 'short', [('已打开 {{service}}', metric('process_files_open')), ('上限 {{service}}', metric('process_files_max'))])
    chart('JVM 所在文件系统可用空间', 'bytes', [('空闲 {{service}} · {{path}}', metric('disk_free_bytes')), ('总量 {{service}} · {{path}}', metric('disk_total_bytes'))],
          'Actuator 的文件系统指标，不是 Kubernetes PVC 配额。')

    def pod_metric(suffix, extra=''):
        return metric('demo_business_pod_' + suffix, extra, pod=True)

    group('Kubernetes · Pod 状态与容器资源')
    chart('Pod 就绪状态', 'short', pod_metric('ready'), '1=Ready，0=未就绪，缺测不能判断状态。', pod=True, stat=True)
    chart('各模块就绪 Pod 数', 'short', grouped('sum', pod_metric('ready')), pod=True, stat=True)
    chart('Pod 生命周期阶段', 'short', [('{{service}} · {{pod}} · {{phase}}', pod_metric('phase') + ' == 1')], pod=True, stat=True)
    chart('容器累计重启', 'short', [('{{service}} · {{pod}} · {{container}}', pod_metric('restarts_total'))], pod=True)
    chart('区间新增重启（估算）', 'short', f'increase({pod_metric("restarts_total")}[$__range])', pod=True, stat=True)
    for label, usage, request, limit, unit in (
            ('CPU', 'cpu_usage_cores', 'cpu_request_cores', 'cpu_limit_cores', 'short'),
            ('内存', 'memory_working_set_bytes', 'memory_request_bytes', 'memory_limit_bytes', 'bytes')):
        actual, requested, capped = (pod_metric(suffix) for suffix in (usage, request, limit))
        targets = [('实际 {{service}} · {{pod}} · {{container}}', actual),
                   ('Request {{service}} · {{pod}} · {{container}}', requested),
                   ('Limit {{service}} · {{pod}} · {{container}}', capped)]
        chart(f'容器 {label} 实际 / Request / Limit', unit, targets,
              '实际使用量来自 Metrics API；CPU 为核，内存为工作集，非 Java 堆。', pod=True)
        chart(f'容器 {label} / Limit', 'percent',
              f'100 * {actual} / on(namespace,service,pod,container) ({capped} > 0)',
              '只在容器有正 Limit 且有实际用量样本时计算。', pod=True, threshold=85)
        chart(f'容器 {label} / Request', 'percent',
              f'100 * {actual} / on(namespace,service,pod,container) ({requested} > 0)', pod=True)
    chart('容器就绪状态', 'short', [('{{service}} · {{pod}} · {{container}}', pod_metric('container_ready'))], pod=True, stat=True)
    chart('Pod 运行时长', 's', f'time() - {pod_metric("start_time_seconds")}', pod=True, stat=True)
    chart('采集器抓取状态', 'short', [('{{job}}', 'up{job="business-pods"}')], '0 表示 /metrics 抓取失败；不等同于 Pod 未就绪。', pod=True, stat=True)
    chart('Kubernetes 数据源健康', 'short', [('{{source}}', f'demo_business_pod_source_up{{job="business-pods",namespace="{NAMESPACE}"}}')],
          'Metrics API 不可用时，CPU 和内存实际值缺测；不会补成零。', pod=True, stat=True)

    item = dashboard('greptime-demo-business-runtime', '业务模块 · 运行全景', panels)
    item.update(refresh='30s', description='订单、库存、支付运行态；Spring/JVM 查询 public，Pod 查询 ops。缺测不等于零。')
    item['links'] = [{'type': 'link', 'title': title, 'url': url} for title, url in (
        ('业务异常与三信号入口', '/d/greptime-demo-business'), ('GreptimeDB 集群运维', '/d/greptime-demo-ops'),
    )]
    query = f'label_values(jvm_info{{namespace="{NAMESPACE}",service=~"{services}"}},service)'
    item['templating']['list'] = [{'name': 'module', 'label': '业务模块', 'type': 'query', 'datasource': PUBLIC,
                                   'definition': query, 'query': {'qryType': 1, 'query': query, 'refId': 'variable-module'},
                                   'refresh': 1, 'includeAll': True, 'multi': True,
                                   'current': {'text': 'All', 'value': '$__all'}}]
    return item


def etcd_dashboard():
    job = 'job="etcd",instance=~"${member:regex}"'
    window = '$__rate_interval'
    rpc_failure = 'grpc_code=~"Unknown|FailedPrecondition|ResourceExhausted|Internal|Unavailable|DataLoss|DeadlineExceeded"'
    panels = []
    y = 0
    columns = 0

    def metric(name, condition=''):
        return f'{name}{{{job}{"," + condition if condition else ""}}}'

    def rate(name, condition='', by=''):
        expr = f'rate({metric(name, condition)}[{window}])'
        return f'sum by ({by}) ({expr})' if by else expr

    def quantiles(name, condition='', by='instance', quantile_levels=(0.50, 0.95, 0.99)):
        return [(f'P{int(q * 100)} {{{{instance}}}}' + (' {{grpc_method}}' if 'grpc_method' in by else '')
                 + (' {{To}}' if 'To' in by else ''),
                 f'histogram_quantile({q}, {rate(name + "_bucket", condition, by + ", le")})')
                for q in quantile_levels]

    def active_streams(service):
        condition = f'grpc_service="etcdserverpb.{service}",grpc_type="bidi_stream"'
        started = metric('grpc_server_started_total', condition)
        handled = metric('grpc_server_handled_total', condition)
        return f'clamp_min(sum by (instance) ({started}) - sum by (instance) ({handled}), 0)'

    def group(title):
        nonlocal y, columns
        if columns:
            y += 8
        panels.append({'id': len(panels) + 1, 'type': 'row', 'title': title, 'collapsed': False,
                       'gridPos': {'x': 0, 'y': y, 'w': 24, 'h': 1}, 'panels': []})
        y += 1
        columns = 0

    def chart(title, unit, queries, note='', *, stat=False, thresholds=(), mappings=()):
        nonlocal y, columns
        if isinstance(queries, str):
            queries = [('{{instance}}', queries)]
        kind = 'stat' if stat else 'timeseries'
        item = panel(len(panels) + 1, title, OPS, queries[0][1], y, note, kind, columns * 12, 12)
        item['targets'] = [{'refId': chr(65 + i), 'datasource': OPS, 'expr': expr,
                            'legendFormat': legend, 'instant': stat, 'range': not stat}
                           for i, (legend, expr) in enumerate(queries)]
        defaults = item['fieldConfig']['defaults']
        defaults.update(unit=unit, noValue='无数据')
        if thresholds:
            defaults['thresholds'] = {'mode': 'absolute', 'steps': [{'color': 'green', 'value': None},
                *[{'color': color, 'value': value} for value, color in thresholds]]}
            if not stat:
                defaults['custom'] = {'thresholdsStyle': {'mode': 'line'}}
        if mappings:
            defaults['mappings'] = [{'type': 'value', 'options': dict(mappings)}]
        if stat:
            item['options'] = {'reduceOptions': {'calcs': ['lastNotNull'], 'fields': '', 'values': False},
                               'colorMode': 'value', 'graphMode': 'none', 'textMode': 'value_and_name'}
        panels.append(item)
        columns += 1
        if columns == 2:
            columns = 0
            y += 8

    healthy = (('0', {'text': '不可用', 'color': 'red'}), ('1', {'text': '正常', 'color': 'green'}))
    quota = metric('etcd_server_quota_backend_bytes')
    allocated = metric('etcd_mvcc_db_total_size_in_bytes')
    used = metric('etcd_mvcc_db_total_size_in_use_in_bytes')
    readyz = metric('etcd_server_healthcheck', 'type="readyz"')
    unary = 'grpc_type="unary"'
    rpc_by = 'instance, grpc_service, grpc_method'
    rpc_total = rate('grpc_server_handled_total', unary, rpc_by)
    rpc_failed = rate('grpc_server_handled_total', unary + ',' + rpc_failure, rpc_by)
    rpc_pct = f'100 * (({rpc_failed}) or on ({rpc_by}) (0 * ({rpc_total}))) / ({rpc_total} > 0)'

    group('集群概览与健康')
    chart('采集目标在线', 'short', metric('up'), 'Collector 拉取 /metrics 的结果，不等于集群仍具备 quorum。', stat=True, mappings=healthy)
    chart('成员可见 Leader', 'short', metric('etcd_server_has_leader'), '成员本地视角；无 Leader 持续 1 分钟是官方 mixin 的告警条件。', stat=True, mappings=healthy)
    chart('Readyz 检查项', 'short', [('{{instance}} · {{name}}', readyz)], '每个内部检查项分别展示；缺测不视为健康。', stat=True, mappings=healthy)
    chart('版本与运行时长', 's', [('{{instance}} · {{server_version}}', f'(time() - {metric("process_start_time_seconds")}) * on(instance) group_left(server_version) {metric("etcd_server_version")}')], stat=True)
    chart('后端配额使用率', 'percent', f'100 * {allocated} / ({quota} > 0)', '官方 mixin 参考：物理分配 / 配额超过 95% 持续 10 分钟。', thresholds=((95, 'red'),))
    chart('可见 Leader 的成员数', 'short', [('已抓取', f'count({metric("up")})'), ('可见 Leader', f'sum({metric("etcd_server_has_leader")})'), ('Leader', f'sum({metric("etcd_server_is_leader")})')], '仅统计筛选到的观测对象，不依据它推断全局法定人数。')

    group('Raft 共识与提案')
    chart('Leader / Learner 状态', 'short', [('Leader {{instance}}', metric('etcd_server_is_leader')), ('Learner {{instance}}', metric('etcd_server_is_learner'))])
    chart('每成员 Leader 变更次数（15 分钟）', 'short', f'increase({metric("etcd_server_leader_changes_seen_total")}[15m])', '每成员独立计数，不跨成员相加。')
    chart('已提交 / 已应用提案', 'short', [('已提交 {{instance}}', metric('etcd_server_proposals_committed_total')), ('已应用 {{instance}}', metric('etcd_server_proposals_applied_total'))], '两项均按成员作为 Gauge 观察。')
    chart('待提交 / 待应用提案', 'short', [('待提交 {{instance}}', metric('etcd_server_proposals_pending')), ('待应用 {{instance}}', f'clamp_min({metric("etcd_server_proposals_committed_total")} - {metric("etcd_server_proposals_applied_total")}, 0)')], '待应用为同一成员的 committed − applied。')
    chart('提案与心跳失败速率', 'ops', [('提案失败 {{instance}}', rate('etcd_server_proposals_failed_total')), ('心跳发送失败 {{instance}}', rate('etcd_server_heartbeat_send_failures_total'))])
    chart('慢 Apply / ReadIndex 与失败', 'ops', [('慢 Apply {{instance}}', rate('etcd_server_slow_apply_total')), ('慢 ReadIndex {{instance}}', rate('etcd_server_slow_read_indexes_total')), ('ReadIndex 失败 {{instance}}', rate('etcd_server_read_indexes_failed_total'))])
    chart('快照应用状态', 'short', metric('etcd_server_snapshot_apply_in_progress_total'), '1 表示正在应用快照；单成员不发生同伴追赶。')
    chart('健康检查成功与失败速率', 'ops', [('成功 {{instance}}', rate('etcd_server_health_success_total')), ('失败 {{instance}}', rate('etcd_server_health_failures_total'))], '采集转译为缺少后缀的原始计数器补充了 _total。')

    group('磁盘 · WAL 与 bbolt 后端')
    chart('WAL fsync 延迟', 's', quantiles('etcd_disk_wal_fsync_duration_seconds'), '官方 mixin 看 P99：0.5 秒警告、1 秒严重，持续 10 分钟。', thresholds=((0.5, 'orange'), (1, 'red')))
    chart('后端 Commit 延迟', 's', quantiles('etcd_disk_backend_commit_duration_seconds'), '官方 mixin 看 P99：超过 0.25 秒持续 10 分钟。', thresholds=((0.25, 'orange'),))
    chart('WAL 写入延迟', 's', quantiles('etcd_disk_wal_write_duration_seconds'))
    chart('WAL 累计写入字节', 'bytes', metric('etcd_disk_wal_write_bytes_total'), '3.6.11 实际暴露类型为 Gauge，直接展示累计值；不是 WAL 文件当前大小。')
    chart('WAL fsync / 后端 Commit 频率', 'ops', [('fsync {{instance}}', rate('etcd_disk_wal_fsync_duration_seconds_count')), ('commit {{instance}}', rate('etcd_disk_backend_commit_duration_seconds_count'))])
    chart('后端 Commit 分阶段 P99（调试）', 's', [(stage + ' {{instance}}', quantiles(f'etcd_debugging_disk_backend_commit_{stage}_duration_seconds', quantile_levels=(0.99,))[0][1]) for stage in ('rebalance', 'spill', 'write')])

    group('MVCC · 容量、事务与历史版本')
    chart('后端已分配 / 在用 / 配额', 'bytes', [('已分配 {{instance}}', allocated), ('在用 {{instance}}', used), ('配额 {{instance}}', quota)])
    chart('剩余配额与可回收空间', 'bytes', [('剩余配额 {{instance}}', f'{quota} - {allocated}'), ('可回收空间估算 {{instance}}', f'clamp_min({allocated} - {used}, 0)')])
    chart('碎片率', 'percent', f'100 * (1 - {used} / ({allocated} > 0))', '官方 mixin 的高碎片判断还要求在用量超过 100 MiB，并持续 10 分钟。')
    chart('后端大小：未来 4 小时线性外推', 'bytes', [('预测 {{instance}}', f'predict_linear({allocated}[4h], 14400)'), ('配额 {{instance}}', quota)], '参考官方 mixin，以过去 4 小时外推；不是容量承诺。')
    chart('MVCC 操作速率', 'ops', [(op + ' {{instance}}', rate('etcd_mvcc_' + op + '_total')) for op in ('put', 'range', 'delete', 'txn')])
    chart('当前读事务数', 'short', metric('etcd_mvcc_db_open_read_transactions'))
    chart('MVCC Revision 与压缩进度（调试）', 'short', [('当前 {{instance}}', metric('etcd_debugging_mvcc_current_revision')), ('已压缩 {{instance}}', metric('etcd_debugging_mvcc_compact_revision'))])
    chart('当前键数量（调试）', 'short', metric('etcd_debugging_mvcc_keys_total'), '当前键数量；压缩速率见维护分组。')

    group('客户端 · gRPC、Watch 与 Lease')
    chart('Unary gRPC 请求速率', 'ops', [('{{instance}} · {{grpc_method}}', rate('grpc_server_started_total', unary, rpc_by))])
    chart('gRPC 返回码分布', 'ops', [('{{instance}} · {{grpc_method}} · {{grpc_code}}', rate('grpc_server_handled_total', unary, rpc_by + ', grpc_code'))])
    chart('Unary gRPC 服务端失败率', 'percent', [('{{instance}} · {{grpc_method}}', rpc_pct)], '使用官方 mixin 失败码集合；有请求且无此类失败才显示 0，无流量时不计算。参考阈值 1% / 5%，不是已配置的告警。', thresholds=((1, 'orange'), (5, 'red')))
    chart('Unary gRPC P99（排除 Defragment）', 's', quantiles('grpc_server_handling_seconds', unary + ',grpc_method!="Defragment"', rpc_by, (0.99,)), '需要 etcd 暴露 RPC 延迟直方图；当前为 basic 模式。官方 mixin 参考 P99 > 0.15 秒持续 10 分钟。', thresholds=((0.15, 'red'),))
    chart('Range 处理延迟', 's', quantiles('etcd_server_range_duration_seconds', by='instance, success'), '事务 Range 的处理耗时，不等同于完整 gRPC 延迟。')
    chart('活跃 Watch / Lease 双向流', 'short', [(svc + ' {{instance}}', active_streams(svc)) for svc in ('Watch', 'Lease')], '按官方 mixin 的 started − handled 估算。')
    chart('Watcher、慢 Watcher、积压事件（调试）', 'short', [(label + ' {{instance}}', metric('etcd_debugging_mvcc_' + name)) for label, name in (('Watcher', 'watcher_total'), ('慢 Watcher', 'slow_watcher_total'), ('积压事件', 'pending_events_total'))])
    chart('Lease 生命周期（调试）', 'ops', [(op + ' {{instance}}', rate('etcd_debugging_lease_' + op + '_total')) for op in ('granted', 'renewed', 'revoked')] + [('expired {{instance}}', rate('etcd_debugging_server_lease_expired_total'))])
    chart('gRPC 消息收发', 'ops', [(name + ' {{instance}}', rate(f'grpc_server_msg_{name}_total', by='instance')) for name in ('received', 'sent')])
    chart('客户端 API 版本和请求类型', 'ops', [('{{instance}} · {{client_api_version}} · {{type}}', rate('etcd_server_client_requests_total'))])

    group('网络 · 客户端与 Raft Peer')
    chart('客户端 gRPC 流量', 'Bps', [(direction + ' {{instance}}', rate(f'etcd_network_client_grpc_{name}_bytes_total')) for direction, name in (('入', 'received'), ('出', 'sent'))])
    chart('已知 Peer 数量', 'short', metric('etcd_network_known_peers'), '单节点通常没有其他成员。')
    chart('Peer 流量', 'Bps', [('入 {{instance}} ← {{From}}', rate('etcd_network_peer_received_bytes_total')), ('出 {{instance}} → {{To}}', rate('etcd_network_peer_sent_bytes_total'))], '单节点无同伴流量时显示无数据。')
    chart('Peer RTT P99', 's', quantiles('etcd_network_peer_round_trip_time_seconds', by='instance, To', quantile_levels=(0.99,)), '官方 mixin 参考：超过 0.15 秒持续 10 分钟。单节点无同伴 RTT。', thresholds=((0.15, 'orange'),))
    chart('Peer 收发失败', 'ops', [('收 {{instance}} ← {{From}}', rate('etcd_network_peer_received_failures_total')), ('发 {{instance}} → {{To}}', rate('etcd_network_peer_sent_failures_total'))], '单节点无同伴时显示无数据。')
    chart('进程网络流量', 'Bps', [('进 {{instance}}', rate('process_network_receive_bytes_total')), ('出 {{instance}}', rate('process_network_transmit_bytes_total'))], '进程指标口径，不等于应用层 gRPC 流量。')

    group('维护 · 压缩、快照与碎片整理')
    chart('压缩键速率（调试）', 'ops', rate('etcd_debugging_mvcc_db_compaction_keys_total'))
    chart('距上次压缩时长（调试）', 's', f'time() - ({metric("etcd_debugging_mvcc_db_compaction_last")} > 0)', '未执行压缩时为无数据，不以 Unix 纪元估算。')
    chart('MVCC 压缩耗时 P99（调试）', 'ms', [(title + ' {{instance}}', quantiles(f'etcd_debugging_mvcc_{name}_duration_milliseconds', quantile_levels=(0.99,))[0][1]) for title, name in (('总耗时', 'db_compaction_total'), ('批次暂停', 'db_compaction_pause'), ('索引暂停', 'index_compaction_pause'))])
    chart('后端碎片整理', 's', quantiles('etcd_disk_backend_defrag_duration_seconds'), '仅在执行 Defragment 时有实测耗时，不会自动触发整理。')
    chart('正在执行碎片整理', 'short', metric('etcd_disk_defrag_inflight'))
    chart('快照保存 / fsync P99', 's', [(label + ' {{instance}}', quantiles(name, quantile_levels=(0.99,))[0][1]) for label, name in (('后端快照', 'etcd_disk_backend_snapshot_duration_seconds'), ('DB 保存', 'etcd_snap_db_save_total_duration_seconds'), ('DB fsync', 'etcd_snap_db_fsync_duration_seconds'), ('Snap fsync', 'etcd_snap_fsync_duration_seconds'))], '只有触发对应快照操作时才有延迟样本。')
    chart('MVCC Hash / HashKV P99', 's', [(label + ' {{instance}}', quantiles(name, quantile_levels=(0.99,))[0][1]) for label, name in (('Hash', 'etcd_mvcc_hash_duration_seconds'), ('HashKV', 'etcd_mvcc_hash_rev_duration_seconds'))])

    group('进程与 Go 运行时')
    chart('CPU 使用量（核）', 'short', rate('process_cpu_seconds_total'))
    chart('进程 RSS / Go Heap 内存', 'bytes', [('RSS {{instance}}', metric('process_resident_memory_bytes')), ('Heap allocated {{instance}}', metric('go_memstats_heap_alloc_bytes')), ('Heap in-use {{instance}}', metric('go_memstats_heap_inuse_bytes'))])
    chart('打开文件描述符 / 上限', 'short', [('已打开 {{instance}}', metric('process_open_fds')), ('上限 {{instance}}', metric('process_max_fds'))])
    chart('文件描述符使用率', 'percent', f'100 * {metric("process_open_fds")} / ({metric("process_max_fds")} > 0)')
    chart('Goroutine / OS 线程', 'short', [('Goroutine {{instance}}', metric('go_goroutines')), ('线程 {{instance}}', metric('go_threads'))])
    chart('GC 执行频率', 'ops', [('GC 次数/s {{instance}}', rate('go_gc_duration_seconds_count'))], 'GC 暂停耗时见下一面板。')
    chart('GC 暂停耗时', 's', [('P50 {{instance}}', metric('go_gc_duration_seconds', 'quantile="0.5"')), ('平均 {{instance}}', f'{rate("go_gc_duration_seconds_sum")} / ({rate("go_gc_duration_seconds_count")} > 0)')], 'Go GC 暴露的是 Summary，不能用 histogram_quantile。')
    chart('堆分配速率', 'Bps', rate('go_memstats_alloc_bytes_total'))

    item = dashboard('greptime-demo-etcd', 'etcd · 集群监控', panels)
    item.update(refresh='30s', description='按 etcd v3.6 指标文档和 v3.6.11 mixin 组织，查询 GreptimeDB ops 库。单节点没有 Peer RTT；按需指标可能缺测。')
    item['links'] = [{'type': 'link', 'title': title, 'url': target, 'targetBlank': True} for title, target in (
        ('官方指标说明', 'https://etcd.io/docs/v3.6/metrics/'),
        ('官方 v3.6.11 Mixin', 'https://github.com/etcd-io/etcd/tree/v3.6.11/contrib/mixin'),
        ('GreptimeDB 集群运维', '/d/greptime-demo-ops'),
    )]
    query = 'label_values(up{job="etcd"},instance)'
    item['templating']['list'] = [{'name': 'member', 'label': 'etcd 成员', 'type': 'query', 'datasource': OPS,
                                    'definition': query, 'query': {'qryType': 1, 'query': query, 'refId': 'variable-member'},
                                    'refresh': 1, 'includeAll': True, 'multi': True,
                                    'current': {'text': 'All', 'value': '$__all'}}]
    return item


def greptime_cluster_dashboard(ops_note):
    # Vendored v1.3.2 upstream dashboard (Apache-2.0); keep its panel tree and adapt the local metric schema.
    item = json.loads(GREPTIME_CLUSTER.read_text(encoding='utf-8'))
    item.update(id=None, uid='greptime-demo-ops', title='GreptimeDB · 集群运维', editable=False,
                refresh='30s', timezone='utc', tags=['greptime-demo', 'official-v1.3.2'],
                description='GreptimeDB v1.3.2 官方集群监控 + 本地 Demo。未启用的 Flownode、Kafka、企业功能及未触发指标可能无数据；缺测不等于零。')
    item['templating']['list'] = [var for var in item['templating']['list'] if var['type'] != 'datasource']
    for var in item['templating']['list']:
        var['hide'] = 0

    def bind(node):
        if isinstance(node, dict):
            datasource = node.get('datasource')
            if isinstance(datasource, dict):
                binding = {'${metrics}': OPS, '${information_schema}': SQL}.get(datasource.get('uid'))
                if binding:
                    node['datasource'] = binding.copy()
            for value in node.values():
                bind(value)
        elif isinstance(node, list):
            for value in node:
                bind(value)

    bind(item)
    upstream_panels = item['panels'] + [child for p in item['panels'] for child in p.get('panels', [])]
    for metric_panel in upstream_panels:
        if metric_panel['title'] == 'Data Size':
            metric_panel['description'] += ' WAL 是上游根据 memtable_size 估算的数值，不是实际 PVC 占用。'
        for target in metric_panel.get('targets', []):
            if 'expr' not in target:
                continue
            expr = OPS_COUNTER_NAMES.sub(lambda match: match[0] + '_total', target['expr'])
            if metric_panel['title'] in ('Total Query Rate', 'Total Query Rate Trend'):
                protocols = expr.split(' + ')
                total = ' + '.join(f'({part} or vector(0))' for part in protocols)
                present = ' or '.join(protocols)
                expr = f'({total}) and on() ({present})'
            target['expr'] = expr

    position = max(p['gridPos']['y'] + p['gridPos']['h'] for p in item['panels'])
    next_id = 1 + max(p['id'] for p in item['panels'] + [child for p in item['panels'] for child in p.get('panels', [])])
    item['panels'].append({'id': next_id, 'type': 'row', 'title': '本地 Demo · WAL、采集和依赖', 'collapsed': False,
                           'gridPos': {'x': 0, 'y': position, 'w': 24, 'h': 1}, 'panels': []})
    item['panels'].extend(panel(next_id + i + 1, title, OPS, expr, position + 1 + (i // 2) * 8,
                                ops_note, 'timeseries', (i % 2) * 12, 12)
                          for i, (title, expr) in enumerate(OPS_EXPRESSIONS))
    item['panels'].append(panel(next_id + len(OPS_EXPRESSIONS) + 1, 'Region 与 Datanode 分布', SQL,
                                "SELECT table_name, region_id, peer_id, status FROM information_schema.region_peers "
                                "WHERE table_schema = 'public' ORDER BY table_name, region_id;",
                                position + 1 + ((len(OPS_EXPRESSIONS) + 1) // 2) * 8,
                                '业务表和物理指标表的实际分布；不可由此推断单条 JOIN 跨节点。'))
    return item


def bind_rustfs_datasources(node):
    if isinstance(node, dict):
        datasource = node.get('datasource')
        if isinstance(datasource, dict) and datasource.get('type') == 'prometheus':
            node['datasource'] = RUSTFS.copy()
        for value in node.values():
            bind_rustfs_datasources(value)
    elif isinstance(node, list):
        for value in node:
            bind_rustfs_datasources(value)


def rustfs_dashboard(path):
    item = json.loads(path.read_text(encoding='utf-8'))
    bind_rustfs_datasources(item)
    # All Prometheus references are fixed to the RustFS database, including upstream
    # query variables which omit a data source and would otherwise use the default.
    variables = item['templating']['list']
    item['templating']['list'] = [var for var in variables if var['type'] != 'datasource']
    for var in item['templating']['list']:
        if var['type'] == 'query':
            var['datasource'] = RUSTFS.copy()
    return item


MANIFEST = '''apiVersion: v1
kind: ConfigMap
metadata:
  name: grafana-datasources
  namespace: greptime-allinone-demo
data:
  datasources.yaml: |
    apiVersion: 1
    datasources:
      - name: GreptimeDB 业务 PromQL
        uid: greptime-prom-public
        type: prometheus
        access: proxy
        url: http://greptime-frontend:4000/v1/prometheus
        isDefault: true
        editable: false
        basicAuth: true
        basicAuthUser: $GREPTIME_USERNAME
        jsonData:
          httpHeaderName1: X-Greptime-DB-Name
          timeInterval: 15s
        secureJsonData:
          httpHeaderValue1: public
          basicAuthPassword: $GREPTIME_PASSWORD
      - name: GreptimeDB 运维 PromQL
        uid: greptime-prom-ops
        type: prometheus
        access: proxy
        url: http://greptime-frontend:4000/v1/prometheus
        editable: false
        basicAuth: true
        basicAuthUser: $GREPTIME_USERNAME
        jsonData:
          httpHeaderName1: X-Greptime-DB-Name
          timeInterval: 15s
        secureJsonData:
          httpHeaderValue1: ops
          basicAuthPassword: $GREPTIME_PASSWORD
      - name: GreptimeDB RustFS PromQL
        uid: greptime-prom-rustfs
        type: prometheus
        access: proxy
        url: http://greptime-frontend:4000/v1/prometheus
        editable: false
        basicAuth: true
        basicAuthUser: $GREPTIME_USERNAME
        jsonData:
          httpHeaderName1: X-Greptime-DB-Name
          timeInterval: 15s
        secureJsonData:
          httpHeaderValue1: rustfs
          basicAuthPassword: $GREPTIME_PASSWORD
      - name: GreptimeDB 业务 SQL
        uid: greptime-sql-public
        type: mysql
        access: proxy
        url: greptime-frontend:4002
        user: $GREPTIME_USERNAME
        editable: false
        jsonData:
          database: public
          timezone: +00:00
        secureJsonData:
          password: $GREPTIME_PASSWORD
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: grafana-dashboard-providers
  namespace: greptime-allinone-demo
data:
  dashboards.yaml: |
    apiVersion: 1
    providers:
      - name: GreptimeDB Demo
        type: file
        folder: GreptimeDB Demo
        allowUiUpdates: false
        options:
          path: /var/lib/grafana/dashboards
      - name: RustFS 1.0.7
        type: file
        folder: RustFS 1.0.7
        allowUiUpdates: false
        options:
          path: /var/lib/grafana/rustfs-dashboards
      - name: etcd
        type: file
        folder: etcd
        folderUid: etcd
        allowUiUpdates: false
        options:
          path: /var/lib/grafana/etcd-dashboards
      - name: Business Runtime
        type: file
        folder: 业务运行
        folderUid: business-runtime
        allowUiUpdates: false
        options:
          path: /var/lib/grafana/business-runtime-dashboards
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: grafana-dashboards
  namespace: greptime-allinone-demo
data:
'''

WORKLOAD = '''---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: grafana
  namespace: greptime-allinone-demo
spec:
  replicas: 1
  selector:
    matchLabels:
      app: grafana
  template:
    metadata:
      labels:
        app: grafana
    spec:
      automountServiceAccountToken: false
      containers:
        - name: grafana
          image: grafana/grafana:11.4.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 3000
          env:
            - name: GF_SECURITY_ADMIN_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: greptime-grafana
                  key: admin-password
            - name: GREPTIME_USERNAME
              valueFrom:
                secretKeyRef:
                  name: greptime-client
                  key: username
                  optional: true
            - name: GREPTIME_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: greptime-client
                  key: password
                  optional: true
          readinessProbe:
            httpGet:
              port: http
              path: /api/health
          volumeMounts:
            - name: datasources
              mountPath: /etc/grafana/provisioning/datasources
              readOnly: true
            - name: providers
              mountPath: /etc/grafana/provisioning/dashboards
              readOnly: true
            - name: dashboards
              mountPath: /var/lib/grafana/dashboards
              readOnly: true
            - name: rustfs-dashboards
              mountPath: /var/lib/grafana/rustfs-dashboards
              readOnly: true
            - name: etcd-dashboards
              mountPath: /var/lib/grafana/etcd-dashboards
              readOnly: true
            - name: business-runtime-dashboards
              mountPath: /var/lib/grafana/business-runtime-dashboards
              readOnly: true
      volumes:
        - name: datasources
          configMap:
            name: grafana-datasources
        - name: providers
          configMap:
            name: grafana-dashboard-providers
        - name: dashboards
          projected:
            sources:
              - configMap:
                  name: grafana-dashboards
              - configMap:
                  name: grafana-greptime-cluster-dashboard
        - name: rustfs-dashboards
          projected:
            sources:
              - configMap:
                  name: grafana-rustfs-main-dashboard
              - configMap:
                  name: grafana-rustfs-dashboards
        - name: etcd-dashboards
          configMap:
            name: grafana-etcd-dashboard
        - name: business-runtime-dashboards
          configMap:
            name: grafana-business-runtime-dashboard
---
apiVersion: v1
kind: Service
metadata:
  name: grafana
  namespace: greptime-allinone-demo
spec:
  type: ClusterIP
  selector:
    app: grafana
  ports:
    - name: http
      port: 3000
      targetPort: http
'''


def generate():
    parts = ['# Generated with python3 grafana/generate.py; do not edit directly.\n', MANIFEST]
    dedicated = {'greptime-demo-ops': 'grafana-greptime-cluster-dashboard',
                 'greptime-demo-etcd': 'grafana-etcd-dashboard',
                 'greptime-demo-business-runtime': 'grafana-business-runtime-dashboard'}
    separated = []
    for item in dashboards():
        uid = item['uid']
        if uid in dedicated:
            separated.append((dedicated[uid], item))
            continue
        parts.append(f'  {uid}.json: |\n')
        parts.extend(f'    {line}\n' for line in json.dumps(item, ensure_ascii=False, indent=2).splitlines())
    for name, item in separated:
        parts.append(f'---\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {name}\n'
                     f'  namespace: {NAMESPACE}\ndata:\n')
        payload = json.dumps(item, ensure_ascii=False, separators=(',', ':'))
        parts.append(f'  {item["uid"]}.json: |\n    {payload}\n')
    # Compact JSON and separate ConfigMaps keep client-side apply's last-applied
    # annotation (which serializes the dashboards again) below Kubernetes' 256 KiB limit.
    for name, paths in RUSTFS_GROUPS:
        parts.append(f'---\n# RustFS 1.0.7 (Apache-2.0), with local Grafana datasource bindings.\n'
                     f'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {name}\n'
                     f'  namespace: {NAMESPACE}\ndata:\n')
        for path in paths:
            item = rustfs_dashboard(path)
            payload = json.dumps(item, ensure_ascii=False, separators=(',', ':'))
            parts.append(f'  {item["uid"]}.json: |\n    {payload}\n')
    parts.append(WORKLOAD)
    return ''.join(parts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='校验生成产物，无文件写入')
    args = parser.parse_args()
    content = generate()
    if args.check:
        if not OUT.is_file() or OUT.read_text(encoding='utf-8') != content:
            parser.exit(1, '40-grafana.yaml 已漂移；请运行 python3 grafana/generate.py\n')
    else:
        OUT.write_text(content, encoding='utf-8')


if __name__ == '__main__':
    main()
