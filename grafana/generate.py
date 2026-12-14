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

# JSON from https://github.com/rustfs/rustfs/tree/1.0.7 (Apache-2.0).
# Only the Object Data Cache panel descriptions are translated locally.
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
    ('Frontend Row Ingest Rate', 'sum by (instance) (rate(greptime_table_operator_ingest_rows_total[$__rate_interval]))'),
    ('Frontend SQL-over-HTTP Query Rate', 'sum by (instance) (rate(greptime_servers_http_sql_elapsed_count[$__rate_interval]))'),
    ('Local WAL Append Rate', 'sum by (instance) (rate(greptime_logstore_op_elapsed_count{logstore="raft-engine",optype="append_batch"}[$__rate_interval]))'),
    ('Local WAL Append Latency P99 (seconds)', 'histogram_quantile(0.99, sum by (instance, le) (rate(greptime_logstore_op_elapsed_bucket{logstore="raft-engine",optype="append_batch"}[$__rate_interval])))'),
    ('RustFS S3 Request Errors (Datanode Client)', 'sum by (instance, operation, error) (rate(opendal_operation_errors_total{scheme="s3",error!="NotFound"}[$__rate_interval]))'),
    ('Collector Export Failures', 'sum by (exporter) (rate({__name__=~"otelcol_exporter_send_failed_(metric_points|log_records|spans)(_total)?"}[$__rate_interval]))'),
    ('WAL PVC Utilization (Optional Kubelet Metrics)', '100 * kubelet_volume_stats_used_bytes{namespace="greptime-allinone-demo"} / kubelet_volume_stats_capacity_bytes{namespace="greptime-allinone-demo"}'),
    ('etcd Leader Presence', 'etcd_server_has_leader'),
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
    ops_note = ('Use the metric names and labels exposed by the target images and Collector. Missing data is not zero; if all GreptimeDB instances stop, self-monitoring has a gap. '
                'Verify WAL replay with a controlled test and logs on the same node and PVC, not with this panel.')
    business = [
        panel(1, 'Checkout Request Rate by Scenario and Result', PUBLIC,
              'sum by (scenario, result) (rate(demo_checkout_requests_total{service="gateway-service"}[$__rate_interval]))',
              0, 'Click a sample to open the three-signal time buckets for the same UTC window.', 'timeseries'),
        panel(2, 'Checkout Error Rate · Click to Drill Down', PUBLIC,
              'sum by (scenario) (rate(demo_checkout_requests_total{service="gateway-service",result="error"}[$__rate_interval]))',
              8, 'PromQL rate can flag an anomaly, but it is not equivalent to the exported SQL sample buckets.', 'timeseries'),
    ]
    for item in business:
        item['fieldConfig']['defaults']['links'] = [{'title': 'View Three-Signal Time Buckets for This Window', 'url': prom_url}]
    yield dashboard('greptime-demo-business', 'Checkout · Business Anomalies', business)
    bucket_description = ('bucket_utc is Unix time in UTC seconds, grouped into 30-second buckets. NULL means missing data or no known delta; 0 is an observed zero increment. '
                          'known_deltas < metric_samples means at least one time-series sample lacks a baseline. Proximity in time does not establish a per-request match or causation.')
    yield dashboard('greptime-demo-buckets', 'Checkout · UTC Three-Signal Time Buckets', [
        panel(1, 'Anomalous Buckets · Failures or Latency ≥ 1000 ms', SQL, base_buckets +
              'SELECT * FROM buckets WHERE known_errors > 0 OR failed_logs > 0 OR max_checkout_ms >= 1000\n'
              'ORDER BY bucket_utc DESC, service, scenario;', 0, bucket_description,
              overrides=[link('bucket_utc', 'View Traces in This Bucket', bucket_url)]),
        panel(2, 'All Time Buckets', SQL, substitute(template('buckets'), **BOUNDS), 8, bucket_description,
              overrides=[link('bucket_utc', 'View Traces in This Bucket', bucket_url)]),
        panel(3, 'Checkout Traces in the Selected Bucket · Click a Trace ID', SQL,
              substitute(template('bucket_traces'), **BOUNDS, bucket_utc_s=selector('bucket'),
                         service=selector('service'), scenario=selector('scenario')), 16,
              'Click a bucket above to set all three keys. Only buckets with business spans have traces.',
              overrides=[link('trace_id', 'View Spans and Logs for This Trace', trace_url)]),
    ], [('bucket', 'Bucket (UTC Seconds)'), ('service', 'Service'), ('scenario', 'Scenario')])
    yield dashboard('greptime-demo-trace', 'Checkout · Traces and Logs', [
        panel(1, 'Trace Spans and Exact Log Matches', SQL,
              substitute(template('exact'), **BOUNDS, trace_id=selector('trace')), 0,
              'The Trace ID comes from a checkout span in the bucket. Logs are matched on trace_id and span_id in the same UTC window.'),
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
        defaults.update(unit=unit, noValue='No data')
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

    modules = (('Checkout Gateway', 'checkout'), ('Inventory Reservations', 'inventory'), ('Payment Attempts', 'payment'))
    business_route = 'uri=~"/api/(checkout|inventory|payment)(/.*)?"'

    group('Business Overview · Throughput, Errors, and Latency')
    chart('Throughput by Module', 'ops', [(name, rate(f'demo_{key}_requests_total')) for name, key in modules],
          'One order can produce multiple payment attempts; the three series are not independent order streams.')
    chart('Failure Rate by Module', 'percent', [(name, ratio(rate(f'demo_{key}_requests_total', 'result="error"'),
                                                    rate(f'demo_{key}_requests_total'))) for name, key in modules],
          'Each module reports its own failures. No requests means no reading, not 0%.')
    chart('Processing Latency P95 by Module', 'ms', [(name, quantile(0.95, f'demo_{key}_duration_milliseconds')) for name, key in modules])
    chart('Completions by Module in the Selected Range (Estimated)', 'short', [(name, f'sum(increase({metric(f"demo_{key}_requests_total")}[$__range]))')
                                                   for name, key in modules], 'Prometheus increase extrapolates to the range boundaries; it is not an order audit.', stat=True)

    for name, key in modules:
        group(f'Business Module · {name}')
        req = f'demo_{key}_requests_total'
        duration = f'demo_{key}_duration_milliseconds'
        chart(f'{name} · Request Rate by Scenario and Result', 'ops', [('{{scenario}} · {{result}}', rate(req, by='scenario, result'))])
        chart(f'{name} · Processing Latency Percentiles', 'ms', quantiles(duration, by='scenario', legend='{{scenario}}'),
              'Calculated from Micrometer histograms in milliseconds. Idle windows have no latency samples.')
        chart(f'{name} · Mean Processing Latency', 'ms', [('{{scenario}}', f'{rate(duration + "_sum", by="scenario")} / ({rate(duration + "_count", by="scenario")} > 0)')])
        chart(f'{name} · Error Rate', 'ops', [('{{scenario}}', rate(req, 'result="error"', 'scenario'))])
        if key == 'checkout':
            chart('Downstream Call Latency P95', 'ms', [(label, quantile(0.95, f'demo_downstream_{down}_milliseconds'))
                                            for label, down in (('Inventory', 'inventory'), ('Payment', 'payment'))])
            chart('Downstream HTTP Call Rate', 'ops', [('{{client_name}} · {{status}}', rate('http_client_requests_milliseconds_count', by='client_name, status'))])
        elif key == 'inventory':
            chart('Lowest-Stock SKUs (Up to 12)', 'short', [('{{product}} · {{instance_id}}', f'bottomk(12, {metric("demo_inventory_remaining_stock")})')],
                  'Demo inventory is held in process memory. This panel limits the number of displayed SKUs; order latency is not broken down by SKU.')
            chart('Inventory Delay Injections', 'ops', [('{{scenario}}', rate('demo_inventory_reserve_inventory_delay_injected_total', by='scenario'))])
        else:
            chart('Payment Retry Triggers / Simulated Failures', 'ops', [('Retries {{scenario}}', rate('demo_payment_charge_payment_retry_triggered_total', by='scenario')),
                  ('Failures {{scenario}}', rate('demo_payment_charge_payment_failure_injected_total', by='scenario'))], 'Counts events recorded by the instrumentation. If none occur, data may be absent.')
            chart('Payment Retry Scenario: Successful and Failed Attempts', 'ops', [('{{result}}', rate(req, 'scenario="payment_retry"', 'result'))], 'A failed attempt can be followed by a successful retry; it does not mean the order ultimately failed.')

    group('Spring Boot · HTTP, Startup, Tomcat, and Logs')
    chart('Business HTTP Request Rate', 'ops', [('{{service}} · {{method}} · {{uri}}', rate('http_server_requests_milliseconds_count', business_route, 'service, method, uri'))],
          'Matches only business routes, excluding Actuator, probes, and home page traffic.')
    chart('Business HTTP Status Codes', 'ops', [('{{service}} · {{status}}', rate('http_server_requests_milliseconds_count', business_route, 'service, status'))])
    chart('Business HTTP Server Latency', 'ms', quantiles('http_server_requests_milliseconds', business_route))
    chart('HTTP Client Latency', 'ms', quantiles('http_client_requests_milliseconds', by='service, client_name', legend='{{service}} → {{client_name}}'))
    chart('Time to Start and Become Ready', 'ms', [('Started {{service}}', metric('application_started_time_milliseconds')), ('Ready {{service}}', metric('application_ready_time_milliseconds'))], stat=True)
    chart('Tomcat Active and Peak Sessions', 'short', [('Current {{service}}', metric('tomcat_sessions_active_current')), ('Peak {{service}}', metric('tomcat_sessions_active_max'))],
          'This is zero when stateless APIs create no sessions; it does not measure HTTP concurrency.')
    chart('Tomcat Session Lifecycle', 'ops', [(state + ' {{service}}', rate('tomcat_sessions_' + kind + '_total'))
                                         for state, kind in (('Created', 'created'), ('Expired', 'expired'), ('Rejected', 'rejected'))])
    chart('Logback Event Rate by Level', 'ops', [('{{service}} · {{level}}', rate('logback_events_total', by='service, level'))])

    group('JDK · JVM, GC, and Process Metrics')
    chart('JDK Version and Process Uptime', 's', [('{{service}} · {{version}} · {{vendor}}',
          f'({metric("process_uptime_milliseconds")} / 1000) * on(service, instance_id) group_left(version,vendor) {metric("jvm_info")}')], stat=True)
    chart('JVM Memory: Used / Committed', 'bytes', [(label + ' {{service}} · {{area}}', grouped('sum', metric(kind), 'service, instance_id, area'))
                                            for label, kind in (('Used', 'jvm_memory_used_bytes'), ('Committed', 'jvm_memory_committed_bytes'))])
    heap = grouped('sum', metric('jvm_memory_used_bytes', 'area="heap"'), 'service, instance_id')
    heap_max = grouped('sum', metric('jvm_memory_max_bytes', 'area="heap"') + ' > 0', 'service, instance_id')
    chart('JVM Heap Utilization', 'percent', f'100 * ({heap}) / (({heap_max}) > 0)', 'Utilization is calculated only for JVM heap pools that report a positive maximum.', threshold=85)
    chart('JVM Memory Usage by Pool', 'bytes', [('{{service}} · {{id}}', metric('jvm_memory_used_bytes'))])
    chart('Direct / Mapped Buffer Memory Usage', 'bytes', [('{{service}} · {{id}}', metric('jvm_buffer_memory_used_bytes'))])
    chart('Direct / Mapped Buffer Count', 'short', [('{{service}} · {{id}}', metric('jvm_buffer_count_buffers'))])
    chart('GC Pause Percentiles', 'ms', quantiles('jvm_gc_pause_milliseconds'))
    chart('GC Pause Rate', 'ops', [('{{service}} · {{action}} · {{cause}}', rate('jvm_gc_pause_milliseconds_count', by='service, action, cause'))])
    chart('GC Overhead', 'percentunit', metric('jvm_gc_overhead'), 'Micrometer reports the overhead as a ratio from 0 to 1.')
    chart('JVM Allocation / Promotion Rate', 'Bps', [(label + ' {{service}}', rate('jvm_gc_memory_' + kind + '_bytes_total'))
                                          for label, kind in (('Allocated', 'allocated'), ('Promoted', 'promoted'))])
    chart('Live Data After GC', 'bytes', [('Live {{service}}', metric('jvm_gc_live_data_size_bytes')), ('Maximum {{service}}', metric('jvm_gc_max_data_size_bytes'))])
    chart('JVM Platform Threads', 'short', [(label + ' {{service}}', metric('jvm_threads_' + kind))
                                    for label, kind in (('Live', 'live'), ('Peak', 'peak'), ('Daemon', 'daemon'))],
          'ThreadMXBean reports platform threads, not JDK 21 virtual threads.')
    chart('JVM Platform Thread States', 'short', [('{{service}} · {{state}}', metric('jvm_threads_states'))])
    chart('Loaded Classes / Unload Rate', 'short', metric('jvm_classes_loaded'), 'Number of currently loaded classes. The unload rate is shown separately.')
    chart('Class Unload Rate', 'ops', rate('jvm_classes_unloaded_total'))
    chart('Cumulative JIT Compilation Time', 'ms', metric('jvm_compilation_time_milliseconds_total'))
    chart('Process and JVM-Visible System CPU Utilization', 'percentunit', [('Process {{service}}', metric('process_cpu_usage')), ('System {{service}}', metric('system_cpu_usage'))],
          'This is JVM process and environment utilization, not the CPU core usage reported by the container Metrics API.')
    chart('Process CPU Usage (Cores)', 'short', f'{rate("process_cpu_time_nanoseconds_total")} / 1e9')
    chart('Process File Descriptors', 'short', [('Open {{service}}', metric('process_files_open')), ('Maximum {{service}}', metric('process_files_max'))])
    chart('Free Space on the JVM File System', 'bytes', [('Free {{service}} · {{path}}', metric('disk_free_bytes')), ('Total {{service}} · {{path}}', metric('disk_total_bytes'))],
          'These are Actuator file system metrics, not Kubernetes PVC quotas.')

    def pod_metric(suffix, extra=''):
        return metric('demo_business_pod_' + suffix, extra, pod=True)

    group('Kubernetes · Pod Status and Container Resources')
    chart('Pod Readiness', 'short', pod_metric('ready'), '1 = Ready; 0 = Not Ready. Missing data leaves readiness unknown.', pod=True, stat=True)
    chart('Ready Pods by Module', 'short', grouped('sum', pod_metric('ready')), pod=True, stat=True)
    chart('Pod Lifecycle Phase', 'short', [('{{service}} · {{pod}} · {{phase}}', pod_metric('phase') + ' == 1')], pod=True, stat=True)
    chart('Cumulative Container Restarts', 'short', [('{{service}} · {{pod}} · {{container}}', pod_metric('restarts_total'))], pod=True)
    chart('Restarts in the Selected Range (Estimated)', 'short', f'increase({pod_metric("restarts_total")}[$__range])', pod=True, stat=True)
    for label, usage, request, limit, unit in (
            ('CPU', 'cpu_usage_cores', 'cpu_request_cores', 'cpu_limit_cores', 'short'),
            ('Memory', 'memory_working_set_bytes', 'memory_request_bytes', 'memory_limit_bytes', 'bytes')):
        actual, requested, capped = (pod_metric(suffix) for suffix in (usage, request, limit))
        targets = [('Usage {{service}} · {{pod}} · {{container}}', actual),
                   ('Request {{service}} · {{pod}} · {{container}}', requested),
                   ('Limit {{service}} · {{pod}} · {{container}}', capped)]
        chart(f'Container {label} Usage / Request / Limit', unit, targets,
              'Usage comes from the Metrics API: CPU is measured in cores and memory is the working set, not the Java heap.', pod=True)
        chart(f'Container {label} Usage / Limit', 'percent',
              f'100 * {actual} / on(namespace,service,pod,container) ({capped} > 0)',
              'Calculated only when the container has a positive limit and a usage sample.', pod=True, threshold=85)
        chart(f'Container {label} Usage / Request', 'percent',
              f'100 * {actual} / on(namespace,service,pod,container) ({requested} > 0)', pod=True)
    chart('Container Readiness', 'short', [('{{service}} · {{pod}} · {{container}}', pod_metric('container_ready'))], pod=True, stat=True)
    chart('Pod Uptime', 's', f'time() - {pod_metric("start_time_seconds")}', pod=True, stat=True)
    chart('Collector Scrape Status', 'short', [('{{job}}', 'up{job="business-pods"}')], '0 means the /metrics scrape failed; it does not mean the Pod is not ready.', pod=True, stat=True)
    chart('Kubernetes Data Source Health', 'short', [('{{source}}', f'demo_business_pod_source_up{{job="business-pods",namespace="{NAMESPACE}"}}')],
          'If the Metrics API is unavailable, CPU and memory usage are missing rather than zero.', pod=True, stat=True)

    item = dashboard('greptime-demo-business-runtime', 'Business Modules · Runtime Overview', panels)
    item.update(refresh='30s', description='Runtime metrics for checkout, inventory, and payment. Spring and JVM queries use public; Pod queries use ops. Missing data is not zero.')
    item['links'] = [{'type': 'link', 'title': title, 'url': url} for title, url in (
        ('Business Anomalies and Three-Signal Drilldown', '/d/greptime-demo-business'), ('GreptimeDB Cluster Operations', '/d/greptime-demo-ops'),
    )]
    query = f'label_values(jvm_info{{namespace="{NAMESPACE}",service=~"{services}"}},service)'
    item['templating']['list'] = [{'name': 'module', 'label': 'Business Module', 'type': 'query', 'datasource': PUBLIC,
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
        defaults.update(unit=unit, noValue='No data')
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

    healthy = (('0', {'text': 'Unavailable', 'color': 'red'}), ('1', {'text': 'Healthy', 'color': 'green'}))
    quota = metric('etcd_server_quota_backend_bytes')
    allocated = metric('etcd_mvcc_db_total_size_in_bytes')
    used = metric('etcd_mvcc_db_total_size_in_use_in_bytes')
    readyz = metric('etcd_server_healthcheck', 'type="readyz"')
    unary = 'grpc_type="unary"'
    rpc_by = 'instance, grpc_service, grpc_method'
    rpc_total = rate('grpc_server_handled_total', unary, rpc_by)
    rpc_failed = rate('grpc_server_handled_total', unary + ',' + rpc_failure, rpc_by)
    rpc_pct = f'100 * (({rpc_failed}) or on ({rpc_by}) (0 * ({rpc_total}))) / ({rpc_total} > 0)'

    group('Cluster Overview and Health')
    chart('Scrape Target Status', 'short', metric('up'), 'Shows whether the Collector could scrape /metrics, not whether the cluster still has quorum.', stat=True, mappings=healthy)
    chart('Leader Visible to Member', 'short', metric('etcd_server_has_leader'), 'Shows each member’s view. The official mixin alerts if a member sees no leader for 1 minute.', stat=True, mappings=healthy)
    chart('Readyz Checks', 'short', [('{{instance}} · {{name}}', readyz)], 'Each internal check is shown separately. Missing data does not indicate health.', stat=True, mappings=healthy)
    chart('Version and Uptime', 's', [('{{instance}} · {{server_version}}', f'(time() - {metric("process_start_time_seconds")}) * on(instance) group_left(server_version) {metric("etcd_server_version")}')], stat=True)
    chart('Backend Quota Utilization', 'percent', f'100 * {allocated} / ({quota} > 0)', 'Official mixin reference: allocated size exceeds 95% of quota for 10 minutes.', thresholds=((95, 'red'),))
    chart('Members That See a Leader', 'short', [('Scraped Targets', f'count({metric("up")})'), ('Members with a Leader', f'sum({metric("etcd_server_has_leader")})'), ('Leader', f'sum({metric("etcd_server_is_leader")})')], 'Counts only the selected targets. Do not use this count to infer cluster-wide quorum.')

    group('Raft Consensus and Proposals')
    chart('Leader / Learner Status', 'short', [('Leader {{instance}}', metric('etcd_server_is_leader')), ('Learner {{instance}}', metric('etcd_server_is_learner'))])
    chart('Leader Changes per Member (15 Minutes)', 'short', f'increase({metric("etcd_server_leader_changes_seen_total")}[15m])', 'Counts are per member and are not summed across members.')
    chart('Committed / Applied Proposals', 'short', [('Committed {{instance}}', metric('etcd_server_proposals_committed_total')), ('Applied {{instance}}', metric('etcd_server_proposals_applied_total'))], 'Both metrics are shown as per-member gauges.')
    chart('Pending Commit / Pending Apply', 'short', [('Pending Commit {{instance}}', metric('etcd_server_proposals_pending')), ('Pending Apply {{instance}}', f'clamp_min({metric("etcd_server_proposals_committed_total")} - {metric("etcd_server_proposals_applied_total")}, 0)')], 'Pending apply is committed minus applied for the same member.')
    chart('Proposal and Heartbeat Failure Rates', 'ops', [('Proposal Failures {{instance}}', rate('etcd_server_proposals_failed_total')), ('Heartbeat Send Failures {{instance}}', rate('etcd_server_heartbeat_send_failures_total'))])
    chart('Slow Apply / ReadIndex and ReadIndex Failures', 'ops', [('Slow Apply {{instance}}', rate('etcd_server_slow_apply_total')), ('Slow ReadIndex {{instance}}', rate('etcd_server_slow_read_indexes_total')), ('ReadIndex Failures {{instance}}', rate('etcd_server_read_indexes_failed_total'))])
    chart('Snapshot Apply Status', 'short', metric('etcd_server_snapshot_apply_in_progress_total'), '1 means a snapshot is being applied. A single-member cluster has no peer catch-up.')
    chart('Health Check Success and Failure Rates', 'ops', [('Successes {{instance}}', rate('etcd_server_health_success_total')), ('Failures {{instance}}', rate('etcd_server_health_failures_total'))], 'The collection pipeline adds _total to source counters that lack the suffix.')

    group('Disk · WAL and bbolt Backend')
    chart('WAL fsync Latency', 's', quantiles('etcd_disk_wal_fsync_duration_seconds'), 'The official mixin uses P99 thresholds of 0.5 seconds for warning and 1 second for critical, sustained for 10 minutes.', thresholds=((0.5, 'orange'), (1, 'red')))
    chart('Backend Commit Latency', 's', quantiles('etcd_disk_backend_commit_duration_seconds'), 'Official mixin reference: P99 exceeds 0.25 seconds for 10 minutes.', thresholds=((0.25, 'orange'),))
    chart('WAL Write Latency', 's', quantiles('etcd_disk_wal_write_duration_seconds'))
    chart('Cumulative WAL Bytes Written', 'bytes', metric('etcd_disk_wal_write_bytes_total'), 'etcd 3.6.11 exposes this cumulative value as a gauge. It does not show the current size of WAL files.')
    chart('WAL fsync / Backend Commit Rates', 'ops', [('fsync {{instance}}', rate('etcd_disk_wal_fsync_duration_seconds_count')), ('commit {{instance}}', rate('etcd_disk_backend_commit_duration_seconds_count'))])
    chart('Backend Commit P99 by Stage (Debug)', 's', [(stage + ' {{instance}}', quantiles(f'etcd_debugging_disk_backend_commit_{stage}_duration_seconds', quantile_levels=(0.99,))[0][1]) for stage in ('rebalance', 'spill', 'write')])

    group('MVCC · Capacity, Transactions, and Revisions')
    chart('Backend Allocation / Usage / Quota', 'bytes', [('Allocated {{instance}}', allocated), ('In Use {{instance}}', used), ('Quota {{instance}}', quota)])
    chart('Remaining Quota and Reclaimable Space', 'bytes', [('Remaining Quota {{instance}}', f'{quota} - {allocated}'), ('Estimated Reclaimable Space {{instance}}', f'clamp_min({allocated} - {used}, 0)')])
    chart('Fragmentation Ratio', 'percent', f'100 * (1 - {used} / ({allocated} > 0))', 'The official mixin also requires more than 100 MiB in use and high fragmentation to persist for 10 minutes.')
    chart('Backend Size: 4-Hour Linear Forecast', 'bytes', [('Forecast {{instance}}', f'predict_linear({allocated}[4h], 14400)'), ('Quota {{instance}}', quota)], 'Like the official mixin, this extrapolates from the last 4 hours. It is not a capacity guarantee.')
    chart('MVCC Operation Rate', 'ops', [(op + ' {{instance}}', rate('etcd_mvcc_' + op + '_total')) for op in ('put', 'range', 'delete', 'txn')])
    chart('Open Read Transactions', 'short', metric('etcd_mvcc_db_open_read_transactions'))
    chart('MVCC Revision and Compaction Progress (Debug)', 'short', [('Current {{instance}}', metric('etcd_debugging_mvcc_current_revision')), ('Compacted {{instance}}', metric('etcd_debugging_mvcc_compact_revision'))])
    chart('Current Key Count (Debug)', 'short', metric('etcd_debugging_mvcc_keys_total'), 'Shows the current key count. See the Maintenance section for the compaction rate.')

    group('Clients · gRPC, Watch, and Lease')
    chart('Unary gRPC Request Rate', 'ops', [('{{instance}} · {{grpc_method}}', rate('grpc_server_started_total', unary, rpc_by))])
    chart('gRPC Status Code Distribution', 'ops', [('{{instance}} · {{grpc_method}} · {{grpc_code}}', rate('grpc_server_handled_total', unary, rpc_by + ', grpc_code'))])
    chart('Unary gRPC Server Failure Rate', 'percent', [('{{instance}} · {{grpc_method}}', rpc_pct)], 'Uses the failure codes from the official mixin. A value of 0 means there was traffic but no matching failures. With no traffic, the rate is not calculated. The 1% and 5% thresholds are for reference, not configured alerts.', thresholds=((1, 'orange'), (5, 'red')))
    chart('Unary gRPC P99 (Excluding Defragment)', 's', quantiles('grpc_server_handling_seconds', unary + ',grpc_method!="Defragment"', rpc_by, (0.99,)), 'Requires etcd to expose RPC latency histograms. The current metrics mode is basic. Official mixin reference: P99 exceeds 0.15 seconds for 10 minutes.', thresholds=((0.15, 'red'),))
    chart('Range Processing Latency', 's', quantiles('etcd_server_range_duration_seconds', by='instance, success'), 'Measures transaction Range processing time, not end-to-end gRPC latency.')
    chart('Active Bidirectional Watch / Lease Streams', 'short', [(svc + ' {{instance}}', active_streams(svc)) for svc in ('Watch', 'Lease')], 'Estimated as started minus handled, following the official mixin.')
    chart('Watchers, Slow Watchers, and Pending Events (Debug)', 'short', [(label + ' {{instance}}', metric('etcd_debugging_mvcc_' + name)) for label, name in (('Watcher', 'watcher_total'), ('Slow Watchers', 'slow_watcher_total'), ('Pending Events', 'pending_events_total'))])
    chart('Lease Lifecycle (Debug)', 'ops', [(op + ' {{instance}}', rate('etcd_debugging_lease_' + op + '_total')) for op in ('granted', 'renewed', 'revoked')] + [('expired {{instance}}', rate('etcd_debugging_server_lease_expired_total'))])
    chart('gRPC Messages Received and Sent', 'ops', [(name + ' {{instance}}', rate(f'grpc_server_msg_{name}_total', by='instance')) for name in ('received', 'sent')])
    chart('Client API Versions and Request Types', 'ops', [('{{instance}} · {{client_api_version}} · {{type}}', rate('etcd_server_client_requests_total'))])

    group('Network · Clients and Raft Peers')
    chart('Client gRPC Traffic', 'Bps', [(direction + ' {{instance}}', rate(f'etcd_network_client_grpc_{name}_bytes_total')) for direction, name in (('Inbound', 'received'), ('Outbound', 'sent'))])
    chart('Known Peer Count', 'short', metric('etcd_network_known_peers'), 'A single-node cluster normally has no other members.')
    chart('Peer Traffic', 'Bps', [('Inbound {{instance}} ← {{From}}', rate('etcd_network_peer_received_bytes_total')), ('Outbound {{instance}} → {{To}}', rate('etcd_network_peer_sent_bytes_total'))], 'No data is shown when a single-node cluster has no peer traffic.')
    chart('Peer RTT P99', 's', quantiles('etcd_network_peer_round_trip_time_seconds', by='instance, To', quantile_levels=(0.99,)), 'Official mixin reference: P99 exceeds 0.15 seconds for 10 minutes. A single-node cluster has no peer RTT.', thresholds=((0.15, 'orange'),))
    chart('Peer Send and Receive Failures', 'ops', [('Receive {{instance}} ← {{From}}', rate('etcd_network_peer_received_failures_total')), ('Send {{instance}} → {{To}}', rate('etcd_network_peer_sent_failures_total'))], 'No data is shown when a single-node cluster has no peers.')
    chart('Process Network Traffic', 'Bps', [('Inbound {{instance}}', rate('process_network_receive_bytes_total')), ('Outbound {{instance}}', rate('process_network_transmit_bytes_total'))], 'Measures process-level traffic, not application-level gRPC traffic.')

    group('Maintenance · Compaction, Snapshots, and Defragmentation')
    chart('Key Compaction Rate (Debug)', 'ops', rate('etcd_debugging_mvcc_db_compaction_keys_total'))
    chart('Time Since Last Compaction (Debug)', 's', f'time() - ({metric("etcd_debugging_mvcc_db_compaction_last")} > 0)', 'If compaction has never run, the panel shows no data rather than measuring from the Unix epoch.')
    chart('MVCC Compaction Duration P99 (Debug)', 'ms', [(title + ' {{instance}}', quantiles(f'etcd_debugging_mvcc_{name}_duration_milliseconds', quantile_levels=(0.99,))[0][1]) for title, name in (('Total Duration', 'db_compaction_total'), ('Batch Pause', 'db_compaction_pause'), ('Index Pause', 'index_compaction_pause'))])
    chart('Backend Defragmentation', 's', quantiles('etcd_disk_backend_defrag_duration_seconds'), 'Duration is recorded only when Defragment runs. This panel does not trigger it.')
    chart('Defragmentation in Progress', 'short', metric('etcd_disk_defrag_inflight'))
    chart('Snapshot Save / fsync P99', 's', [(label + ' {{instance}}', quantiles(name, quantile_levels=(0.99,))[0][1]) for label, name in (('Backend Snapshot', 'etcd_disk_backend_snapshot_duration_seconds'), ('DB Save', 'etcd_snap_db_save_total_duration_seconds'), ('DB fsync', 'etcd_snap_db_fsync_duration_seconds'), ('Snap fsync', 'etcd_snap_fsync_duration_seconds'))], 'Latency samples exist only when the corresponding snapshot operation runs.')
    chart('MVCC Hash / HashKV P99', 's', [(label + ' {{instance}}', quantiles(name, quantile_levels=(0.99,))[0][1]) for label, name in (('Hash', 'etcd_mvcc_hash_duration_seconds'), ('HashKV', 'etcd_mvcc_hash_rev_duration_seconds'))])

    group('Process and Go Runtime')
    chart('CPU Usage (Cores)', 'short', rate('process_cpu_seconds_total'))
    chart('Process RSS / Go Heap Memory', 'bytes', [('RSS {{instance}}', metric('process_resident_memory_bytes')), ('Heap allocated {{instance}}', metric('go_memstats_heap_alloc_bytes')), ('Heap in-use {{instance}}', metric('go_memstats_heap_inuse_bytes'))])
    chart('Open File Descriptors / Limit', 'short', [('Open {{instance}}', metric('process_open_fds')), ('Maximum {{instance}}', metric('process_max_fds'))])
    chart('File Descriptor Utilization', 'percent', f'100 * {metric("process_open_fds")} / ({metric("process_max_fds")} > 0)')
    chart('Goroutines / OS Threads', 'short', [('Goroutine {{instance}}', metric('go_goroutines')), ('Threads {{instance}}', metric('go_threads'))])
    chart('GC Run Rate', 'ops', [('GC Runs/s {{instance}}', rate('go_gc_duration_seconds_count'))], 'See the next panel for GC pause duration.')
    chart('GC Pause Duration', 's', [('P50 {{instance}}', metric('go_gc_duration_seconds', 'quantile="0.5"')), ('Mean {{instance}}', f'{rate("go_gc_duration_seconds_sum")} / ({rate("go_gc_duration_seconds_count")} > 0)')], 'Go exposes GC pause duration as a summary, so histogram_quantile does not apply.')
    chart('Heap Allocation Rate', 'Bps', rate('go_memstats_alloc_bytes_total'))

    item = dashboard('greptime-demo-etcd', 'etcd · Cluster Monitoring', panels)
    item.update(refresh='30s', description='Based on the etcd v3.6 metrics documentation and v3.6.11 mixin, with queries against the GreptimeDB ops database. A single-node cluster has no peer RTT, and some metrics are emitted only when needed.')
    item['links'] = [{'type': 'link', 'title': title, 'url': target, 'targetBlank': True} for title, target in (
        ('Official Metrics Documentation', 'https://etcd.io/docs/v3.6/metrics/'),
        ('Official v3.6.11 Mixin', 'https://github.com/etcd-io/etcd/tree/v3.6.11/contrib/mixin'),
        ('GreptimeDB Cluster Operations', '/d/greptime-demo-ops'),
    )]
    query = 'label_values(up{job="etcd"},instance)'
    item['templating']['list'] = [{'name': 'member', 'label': 'etcd Member', 'type': 'query', 'datasource': OPS,
                                    'definition': query, 'query': {'qryType': 1, 'query': query, 'refId': 'variable-member'},
                                    'refresh': 1, 'includeAll': True, 'multi': True,
                                    'current': {'text': 'All', 'value': '$__all'}}]
    return item


def greptime_cluster_dashboard(ops_note):
    # Vendored v1.3.2 upstream dashboard (Apache-2.0); keep its panel tree and adapt the local metric schema.
    item = json.loads(GREPTIME_CLUSTER.read_text(encoding='utf-8'))
    item.update(id=None, uid='greptime-demo-ops', title='GreptimeDB · Cluster Operations', editable=False,
                refresh='30s', timezone='utc', tags=['greptime-demo', 'official-v1.3.2'],
                description='Official GreptimeDB v1.3.2 cluster monitoring plus local demo panels. Metrics may be absent for disabled features such as Flownode, Kafka, or enterprise features, or if the relevant events have not occurred. Missing data is not zero.')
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
            metric_panel['description'] += ' Upstream estimates WAL size from memtable_size; this is not actual PVC usage.'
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
    item['panels'].append({'id': next_id, 'type': 'row', 'title': 'Local Demo · WAL, Collection, and Dependencies', 'collapsed': False,
                           'gridPos': {'x': 0, 'y': position, 'w': 24, 'h': 1}, 'panels': []})
    item['panels'].extend(panel(next_id + i + 1, title, OPS, expr, position + 1 + (i // 2) * 8,
                                ops_note, 'timeseries', (i % 2) * 12, 12)
                          for i, (title, expr) in enumerate(OPS_EXPRESSIONS))
    item['panels'].append(panel(next_id + len(OPS_EXPRESSIONS) + 1, 'Region and Datanode Distribution', SQL,
                                "SELECT table_name, region_id, peer_id, status FROM information_schema.region_peers "
                                "WHERE table_schema = 'public' ORDER BY table_name, region_id;",
                                position + 1 + ((len(OPS_EXPRESSIONS) + 1) // 2) * 8,
                                'Shows where business tables and physical metrics tables reside. It does not show whether an individual JOIN spans nodes.'))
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
      - name: GreptimeDB Business PromQL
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
      - name: GreptimeDB Operations PromQL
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
      - name: GreptimeDB Business SQL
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
        folder: Business Runtime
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
    parser.add_argument('--check', action='store_true', help='Check that the generated manifest is up to date without writing files')
    args = parser.parse_args()
    content = generate()
    if args.check:
        if not OUT.is_file() or OUT.read_text(encoding='utf-8') != content:
            parser.exit(1, '40-grafana.yaml is out of date; run python3 grafana/generate.py\n')
    else:
        OUT.write_text(content, encoding='utf-8')


if __name__ == '__main__':
    main()
