"""Read-only infrastructure checks plus deterministic checkout traffic for verify-e2e.sh."""
import argparse
import base64
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

# Python 3.10+ (dict union and strict zip).

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'sql'))
from demo_queries import render

CONTEXT = 'rancher-desktop'
NAMESPACE = 'greptime-allinone-demo'
SCENARIOS = ('normal', 'payment_fail', 'slow_inventory', 'payment_retry')
RESULT = {name: 'error' if name == 'payment_fail' else 'success' for name in SCENARIOS}
TABLES = {
    'demo_traces': {'timestamp', 'trace_id', 'span_id', 'parent_span_id', 'service_name',
                    'span_name', 'duration_nano', 'span_attributes.scenario'},
    'demo_logs': {'timestamp', 'trace_id', 'span_id', 'service_name', 'body', 'log_attributes'},
    'demo_checkout_requests_total': {'greptime_timestamp', 'greptime_value', 'service', 'scenario',
                                     'result', 'instance_id'},
}
DASHBOARDS = ('greptime-demo-business', 'greptime-demo-buckets', 'greptime-demo-trace', 'greptime-demo-ops')
CATEGORIES = ('集群拓扑', '业务响应', '三信号入库', '精确 JOIN', '时间桶 JOIN', 'Grafana 数据源与仪表板',
              'RustFS SST/manifest', '同一 Datanode Local WAL 落盘', '同一 Datanode Local WAL 回放', '自监控')


class CheckError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise CheckError(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HTTP = build_opener(ProxyHandler({}), NoRedirect())


def get_endpoint(key, port):
    url = os.environ.get(key, f'http://127.0.0.1:{port}').rstrip('/')
    parts = urlsplit(url)
    require(parts.scheme in {'http', 'https'} and parts.hostname in {'127.0.0.1', 'localhost', '::1'}
            and parts.port and not (parts.path or parts.query or parts.fragment or parts.username),
            f'{key} 必须是宿主回环 port-forward URL')
    return url


def basic(user, password):
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()


def request(url, *, params=None, form=None, body=None, auth=None, acceptable=(200,)):
    headers = {'X-Greptime-Timezone': 'UTC'}
    if auth:
        headers['Authorization'] = auth
    if params:
        url += '?' + urlencode(params)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    elif form is not None:
        data = urlencode(form).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    try:
        response = HTTP.open(Request(url, data=data, headers=headers), timeout=20)
    except HTTPError as exc:
        response = exc
    with response:
        require(response.code in acceptable, f'{urlsplit(url).path} HTTP {response.code}')
        raw = response.read()
        try:
            return response.code, response.headers, json.loads(raw)
        except ValueError as exc:
            raise CheckError(f'{urlsplit(url).path} 未返回有效 JSON') from exc


def sql_rows(payload):
    require(payload.get('code', 0) == 0 and not payload.get('error'),
            f'GreptimeDB SQL 错误: {payload.get("error", payload.get("code"))}')
    output = payload.get('output', [])
    require(len(output) == 1 and 'records' in output[0], 'SQL 未返回单一记录集')
    records = output[0]['records']
    columns = [column['name'] for column in records['schema']['column_schemas']]
    return [dict(zip(columns, row, strict=True)) for row in records['rows']]


def positive_samples(payload, scenarios):
    require(payload.get('status') == 'success', f'PromQL 错误: {payload.get("error", "unknown")}')
    samples = payload['data']['result']
    require(any(s.get('metric', {}).get('scenario') in scenarios and float(s['value'][1]) > 0
                for s in samples), 'PromQL 未返回预期非零样本')


def exact_evidence(rows, scenario):
    spans = {row['span_id']: row for row in rows}
    terminal = 'checkout.failed' if scenario == 'payment_fail' else 'checkout.completed'
    orch = [r for r in spans.values() if r['span_name'] == 'checkout orchestration'
            and r['service_name'] == 'gateway-service']
    require(len(orch) == 1, f'{scenario} 缺唯一 gateway checkout span')
    checkout = orch[0]['span_id']
    checkout_duration = orch[0]['duration_nano']

    def chain(span):
        path = []
        parent = span['parent_span_id']
        while parent in spans and parent not in path:
            path.append(parent)
            if parent == checkout:
                break
            parent = spans[parent]['parent_span_id']
        return path

    require(orch[0]['parent_span_id'] in spans and
            spans[orch[0]['parent_span_id']]['service_name'] == 'gateway-service',
            f'{scenario} checkout 缺 gateway 父 span')
    for name, service, client in (('inventory reservation', 'inventory-service', 'inventory http call'),
                                  ('payment charge', 'payment-service', 'payment http call')):
        children = [r for r in spans.values() if r['span_name'] == name and r['service_name'] == service]
        require(children and all(checkout in chain(r) and any(
            spans[parent]['service_name'] == 'gateway-service' and spans[parent]['span_name'] == client
            for parent in chain(r)) for r in children), f'{scenario} {name} 父子链不完整')
        if scenario == 'slow_inventory' and service == 'inventory-service':
            require(max(r['duration_nano'] for r in children) >= 1_000_000_000 and
                    checkout_duration >= 1_000_000_000, 'slow_inventory 未观测到至少 1 秒延迟')

    def events(service, span_name, body):
        return [r for r in rows if r['service_name'] == service == r['log_service']
                and r['span_name'] == span_name and r['log_body'] == body]

    terminals = [r for r in rows if r['log_service'] == 'gateway-service'
                 and r['log_body'] in {'checkout.completed', 'checkout.failed'}]
    require(len(terminals) == 1 and terminals[0]['span_id'] == checkout and terminals[0]['log_body'] == terminal
            and terminals[0]['log_scenario'] == scenario, f'{scenario} 网关终态与 checkout span 未精确关联')
    failures = events('payment-service', 'payment charge', 'payment.attempt.failed')
    completions = events('payment-service', 'payment charge', 'payment.attempt.completed')
    if scenario in {'payment_fail', 'payment_retry'}:
        require(failures, f'{scenario} 没有精确匹配到支付失败日志')
    if scenario != 'payment_fail':
        require(completions, f'{scenario} 没有精确匹配到支付成功日志')
    else:
        require(not completions, 'payment_fail 出现成功支付日志')
    if scenario == 'payment_retry':
        require(any(f['span_id'] != c['span_id'] and f['log_time_utc'] < c['log_time_utc']
                    for f in failures for c in completions), '未证明先失败后成功的两次支付尝试')


class Verification:
    def __init__(self, report, wait):
        self.report = report
        self.report.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.wait = wait
        self.status = dict.fromkeys(CATEGORIES, ('未运行', ''))
        self.gateway = get_endpoint('GATEWAY_URL', 18080)
        self.greptime = get_endpoint('GREPTIME_URL', 14000)
        self.grafana = get_endpoint('GRAFANA_URL', 13000)
        user, password = os.environ.get('GREPTIME_USERNAME', ''), os.environ.get('GREPTIME_PASSWORD', '')
        require(bool(user) == bool(password), 'Greptime 凭据要么都设置，要么都留空')
        self.auth = basic(user, password) if user else None
        token, admin = os.environ.get('GRAFANA_TOKEN'), os.environ.get('GRAFANA_ADMIN_PASSWORD')
        self.grafana_auth = 'Bearer ' + token if token else basic('admin', admin) if admin else None

    def save(self, name, body):
        (self.report / (name + '.json')).write_text(json.dumps(body, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def mark(self, category, result, message=''):
        self.status[category] = result, message

    def summarize(self):
        lines = [f'{key}: {state}' + (f' — {note}' if note else '') for key, (state, note) in self.status.items()]
        lines.append('未验证跨节点故障接管、宿主故障或仅凭 S3 恢复整个库。')
        report = '\n'.join(lines) + '\n'
        (self.report / 'verification-report.txt').write_text(report, encoding='utf-8')
        print(report, end='')
        print(f'证据目录: {self.report}')
        return int(any(state in {'FAIL', '前置阻塞'} for state, _ in self.status.values()))

    def check(self, category, operation):
        try:
            detail = operation()
        except (CheckError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            self.mark(category, 'FAIL', str(exc))
            return False
        self.mark(category, 'PASS', detail or '')
        return True

    def poll(self, operation, timeout=None):
        end = time.monotonic() + (self.wait if timeout is None else timeout)
        while True:
            try:
                return operation()
            except (CheckError, OSError, ValueError, KeyError, TypeError) as exc:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise CheckError(f'等待超时，最近错误: {exc}') from exc
                time.sleep(min(3, remaining))

    def sql(self, query, evidence=None):
        _, _, payload = request(self.greptime + '/v1/sql', params={'db': 'public'}, form={'sql': query}, auth=self.auth)
        if evidence:
            self.save(evidence, payload)
        return sql_rows(payload)

    def prom(self, query, db='public', at=None):
        params = {'db': db, 'query': query}
        if at is not None:
            params['time'] = at
        return request(self.greptime + '/v1/prometheus/api/v1/query', params=params, auth=self.auth)[2]

    def kube(self, *args):
        command = ['kubectl', '--context', CONTEXT, '--namespace', NAMESPACE, '--request-timeout=10s', *args, '-o', 'json']
        return json.loads(subprocess.check_output(command, text=True, timeout=20))

    def topology(self):
        targets = {'gateway-service': {8080}, 'grafana': {3000}, 'greptime-frontend': {4000, 4002}}
        services = self.kube('get', 'service', *targets)['items']
        self.save('service-targets', services)
        require({svc['metadata']['name'] for svc in services} == targets.keys(), '服务名称不匹配')
        for svc in services:
            name, spec = svc['metadata']['name'], svc['spec']
            require(svc['metadata']['namespace'] == NAMESPACE and spec['type'] == 'ClusterIP' and
                    targets[name] <= {p['port'] for p in spec['ports']}, f'{name} namespace、Service 类型或端口不匹配')
        cluster = self.sql('SELECT * FROM information_schema.cluster_info', 'cluster-info')
        require(Counter(r['peer_type'] for r in cluster) == {'DATANODE': 2, 'FRONTEND': 1, 'METASRV': 1}
                and len({r['peer_id'] for r in cluster if r['peer_type'] == 'DATANODE'}) == 2,
                '未确认 2 Datanode / 1 Frontend / 1 Metasrv 拓扑')
        pods = self.kube('get', 'pods')['items']
        wallets = []
        for pod in pods:
            spec = pod['spec']
            claims = {v['name']: v['persistentVolumeClaim']['claimName'] for v in spec.get('volumes', [])
                      if 'persistentVolumeClaim' in v}
            for container in spec['containers']:
                for mount in container.get('volumeMounts', []):
                    if mount['mountPath'] != '/wal' or mount['name'] not in claims:
                        continue
                    claim = self.kube('get', 'pvc', claims[mount['name']])
                    owners = pod['metadata'].get('ownerReferences', [])
                    require(any(owner['kind'] == 'StatefulSet' for owner in owners)
                            and claim['status']['phase'] == 'Bound'
                            and claim['spec']['accessModes'] == ['ReadWriteOnce'], 'Datanode /wal 无 StatefulSet 独占绑定 PVC')
                    wallets.append({'pod': pod['metadata']['name'], 'image': container['image'],
                                    'node': spec['nodeName'], 'claim': claim['metadata']['name'],
                                    'uid': claim['metadata']['uid'], 'volume': claim['spec']['volumeName']})
        self.save('wal-pvc-attachments', wallets)
        require(all(len({item[k] for item in wallets}) == 2 for k in ('pod', 'uid', 'volume'))
                and len(wallets) == 2, '未确认两个不同 Datanode WAL PVC/PV')
        return '已核对 Service、数据库角色与两个 /wal PVC；不包含有效 WAL 配置、failover 或探针 Region 的证明'

    def traffic(self, scenario, phase):
        expected = 502 if scenario == 'payment_fail' else 200
        status, headers, body = request(self.gateway + '/api/checkout/scenario',
                                        params={'scenario': scenario, 'productId': 'demo-product', 'quantity': 2},
                                        acceptable=(200, 502))
        trace = (headers.get('X-Trace-Id') or '').strip()
        self.save(f'{phase}-{scenario}-response', {'status': status, 'trace_id': trace, 'body': body})
        require(status == expected and isinstance(body, dict) and isinstance(body.get('requestId'), str)
                and bool(body['requestId']), f'{scenario} HTTP 状态或响应体错误')
        require(re.fullmatch(r'[0-9a-f]{32}', trace) and trace != '0' * 32, f'{scenario} 缺有效 X-Trace-Id')
        if expected == 200:
            require(body.get('success') is True and body.get('scenario') == scenario and
                    body.get('inventoryStatus') == 'RESERVED' and body.get('paymentStatus') == 'CHARGED',
                    f'{scenario} 未成功预留库存并支付')
        else:
            require(body.get('success') is not True and bool(body.get('code')), 'payment_fail 缺受控错误响应')
        return trace

    def schema(self):
        def check():
            for table, expected in TABLES.items():
                rows = self.sql(f'DESCRIBE {table}', f'{table}-describe')
                columns = {str(next(iter(row.values()))) for row in rows}
                require(not (expected - columns), f'{table} 缺字段: {sorted(expected - columns)}')
                self.sql(f'SHOW CREATE TABLE {table}', f'{table}-create')
        self.poll(check)

    def metric_baseline(self, scenarios, since):
        def check():
            active = self.sql('SELECT scenario, result, instance_id, greptime_timestamp FROM demo_checkout_requests_total '
                              f"WHERE service = 'gateway-service' AND greptime_timestamp >= CAST({since} AS TIMESTAMPSECOND) "
                              'AND greptime_value > 0', 'metric-baseline')
            require(all(any(row['scenario'] == s and row['result'] == RESULT[s] and row['instance_id']
                            for row in active) for s in scenarios), '未看到各场景累计计数器的窗口前基线')
        self.poll(check)

    def exact(self, traces, bounds):
        for scenario, trace in traces.items():
            def check():
                rows = self.sql(render('exact', trace_id=trace, **bounds), f'exact-{scenario}')
                exact_evidence(rows, scenario)
            self.poll(check)
        wrong = ('b' if next(iter(traces.values())).startswith('a') else 'a') + next(iter(traces.values()))[1:]
        require(not self.sql(render('exact', trace_id=wrong, **bounds), 'exact-wrong-trace'), '错误 trace_id 返回记录')
        cutoff = dict(from_utc_s=bounds['from_utc_s'] - 300, to_utc_s=bounds['from_utc_s'] - 1)
        require(not self.sql(render('exact', trace_id=next(iter(traces.values())), **cutoff), 'exact-wrong-time'),
                '正确 trace_id 错误时间窗返回记录')
        return '验证三服务父子链、终态、慢库存和支付重试；错误 trace 与错误窗口为空'

    def regions(self):
        ddl = self.sql('SHOW CREATE TABLE demo_checkout_requests_total', 'demo_checkout_requests_total-create')
        require(len(ddl) == 1, '指标表缺 SHOW CREATE TABLE')
        text = ' '.join(str(v) for v in ddl[0].values())
        physical = re.search(r'\bon_physical_table["`]?\s*=\s*[\'"]([a-zA-Z0-9_]+)[\'"]', text, re.I)
        metric_table = physical[1] if physical else 'demo_checkout_requests_total'
        if not physical:
            require(not re.search(r'ENGINE\s*=\s*metric\b', text, re.I), '未解析指标逻辑表对应的物理表')
        target = {'demo_traces', 'demo_logs', metric_table}
        listed = ','.join(f"'{table}'" for table in sorted(target))
        regions = self.sql('SELECT table_name, region_id, peer_id, is_leader, status FROM information_schema.region_peers '
                           f"WHERE table_schema = 'public' AND table_name IN ({listed}) ORDER BY table_name, region_id", 'business-regions')
        require(target == {r['table_name'] for r in regions if r['is_leader'] == 'Yes' and r['peer_id'] is not None},
                '未发现三信号的全部物理表 Region leader')

    def verify_buckets(self, traces, bounds):
        def check():
            buckets = self.sql(render('buckets', **bounds), 'three-signals')
            require(all(any(b['scenario'] == s and (b['known_requests'] or 0) > 0 for b in buckets)
                        for s in traces), '等待窗口内各场景出现新的已知累计差分')
            joined = [b for b in buckets if b['scenario'] == 'payment_fail' and
                      (b['known_errors'] or 0) > 0 and (b['failed_logs'] or 0) > 0 and (b['checkout_spans'] or 0) > 0]
            for row in joined:
                if time.time() < row['bucket_utc'] + 30:
                    continue
                selection = dict(bucket_utc_s=row['bucket_utc'], service=row['service'], scenario=row['scenario'])
                matches = self.sql(render('bucket_traces', **selection, **bounds), 'bucket-traces')
                if any(r['trace_id'] == traces['payment_fail'] for r in matches):
                    self.independent_bucket_counts(row, bounds)
                    return selection
            raise CheckError('未在已关闭的同一 UTC 桶看到 payment_fail 的错误差分、终态日志和本次 trace；检查 15s 导出间隔与时钟')
        selection = self.poll(check)
        for key, value in [('service', 'wrong-service'), ('scenario', 'wrong_scenario'),
                           ('bucket_utc_s', bounds['to_utc_s'])]:
            require(not self.sql(render('bucket_traces', **(selection | {key: value}), **bounds), f'bucket-wrong-{key}'),
                    f'错误关联键 {key} 返回 trace')
        return '失败桶三信号非空；SQL 独立聚合核对、错 service/scenario/时段均通过'

    def independent_bucket_counts(self, row, bounds):
        start, end = bounds['from_utc_s'], bounds['to_utc_s']
        bucket = row['bucket_utc']
        service, scenario = row['service'], row['scenario']
        require(service == 'gateway-service' and scenario == 'payment_fail', '独立核对仅适用于验收失败场景')
        # Independently fetch raw rows and replay the same half-open UTC rules without a SQL JOIN or window functions.
        def samples(table, ts, select, filters, lower):
            time_filter = f'{ts} < CAST({end} AS TIMESTAMPSECOND)'
            if lower is not None:
                time_filter += f' AND {ts} >= CAST({lower} AS TIMESTAMPSECOND)'
            return self.sql(f'SELECT {select} FROM {table} WHERE {time_filter} AND {filters} ORDER BY {ts}, 2',
                            'bucket-input-' + table)
        metrics = samples('demo_checkout_requests_total', 'greptime_timestamp',
                          'to_unixtime(greptime_timestamp) AS sec, instance_id, result, greptime_value AS value',
                          "service = 'gateway-service' AND scenario = 'payment_fail' AND result IN ('success','error') AND instance_id <> '' AND greptime_value >= 0", None)
        trace = samples('demo_traces', 'timestamp',
                        'to_unixtime(timestamp) AS sec, span_id, trace_id, `span_attributes.scenario` AS scenario, duration_nano',
                        "service_name = 'gateway-service' AND span_name = 'checkout orchestration' AND `span_attributes.scenario` <> ''", start)
        logs = samples('demo_logs', 'timestamp',
                       "to_unixtime(timestamp) AS sec, span_id, trace_id, json_get_string(log_attributes, '$.scenario') AS scenario, body",
                       "service_name = 'gateway-service' AND body IN ('checkout.completed','checkout.failed') AND json_get_string(log_attributes, '$.scenario') <> ''", start)
        metric_counts, deltas, errors, previous = 0, [], [], {}
        for point in metrics:
            key = point['instance_id'], point['result']
            value, last = point['value'], previous.get(key)
            previous[key] = value
            if max(bucket, start) <= point['sec'] < min(bucket + 30, end):
                metric_counts += 1
                if last is not None:
                    delta = value if value < last else value - last
                    deltas.append(delta)
                    if point['result'] == 'error':
                        errors.append(delta)

        def in_bucket(events):
            dedup = {}
            for event in events:
                for key, length in [('trace_id', 32), ('span_id', 16)]:
                    if len(event[key] or '') != length or event[key] == '0' * length:
                        break
                else:
                    dedup.setdefault(event['trace_id'], event)
            return [e for e in dedup.values() if e['scenario'] == scenario and bucket <= e['sec'] < bucket + 30]
        spans, terminal = in_bucket(trace), in_bucket(logs)
        expected = {'metric_samples': metric_counts, 'known_deltas': len(deltas),
                    'known_requests': sum(deltas), 'known_errors': sum(errors), 'checkout_spans': len(spans),
                    'max_checkout_ms': max((r['duration_nano'] / 1_000_000.0 for r in spans), default=None),
                    'terminal_logs': len(terminal), 'failed_logs': sum(r['body'] == 'checkout.failed' for r in terminal)}
        self.save('bucket-independent-counts', expected)
        require(all(row[key] == value for key, value in expected.items()), f'独立计算与时间桶不匹配: {expected}')

    def grafana_check(self, traces, bounds):
        _, _, health = request(self.grafana + '/api/health')
        self.save('grafana-health', health)
        require(health.get('database') == 'ok', 'Grafana 数据库未就绪')
        require(self.grafana_auth, '需 GRAFANA_TOKEN 或 GRAFANA_ADMIN_PASSWORD 才能验实际数据源和仪表板')
        for uid in DASHBOARDS:
            _, _, body = request(self.grafana + '/api/dashboards/uid/' + uid, auth=self.grafana_auth)
            require(body['dashboard']['uid'] == uid, f'Grafana 未配置仪表板 {uid}')
        for uid, source_type, url in [('greptime-prom-public', 'prometheus', 'http://greptime-frontend:4000/v1/prometheus'),
                                      ('greptime-prom-ops', 'prometheus', 'http://greptime-frontend:4000/v1/prometheus'),
                                      ('greptime-sql-public', 'mysql', 'greptime-frontend:4002')]:
            _, _, config = request(self.grafana + '/api/datasources/uid/' + uid, auth=self.grafana_auth)
            require(config.get('type') == source_type and config.get('url') == url, f'{uid} 未指向预期 Frontend')
        for db, expr in {'public': 'demo_checkout_requests_total{service="gateway-service"}',
                         'ops': 'etcd_server_has_leader'}.items():
            path = f'/api/datasources/proxy/uid/greptime-prom-{db}/api/v1/query'
            _, _, body = request(self.grafana + path, params={'query': expr}, auth=self.grafana_auth)
            self.save(f'grafana-promql-{db}', body)
            require(body.get('status') == 'success' and body['data']['result'], f'Grafana {db} 缺实际 PromQL 数据')
        trace_id = traces['payment_fail']
        datasource = {'type': 'mysql', 'uid': 'greptime-sql-public'}
        queries = [{'refId': ref, 'datasource': datasource, 'rawSql': render(name, **params),
                    'format': 'table', 'rawQuery': True}
                   for ref, name, params in [('A', 'exact', bounds | {'trace_id': trace_id}),
                                              ('B', 'buckets', bounds)]]
        _, _, body = request(self.grafana + '/api/ds/query', body={'queries': queries,
                             'from': str(bounds['from_utc_s'] * 1000), 'to': str(bounds['to_utc_s'] * 1000)},
                             auth=self.grafana_auth)
        self.save('grafana-sql-check', body)
        for ref, column, expected in [('A', 'trace_id', trace_id), ('B', 'scenario', 'payment_fail')]:
            result = body['results'][ref]
            require(not result.get('error'), f'Grafana MySQL SQL {ref} 执行错误')
            require(any(expected in values for frame in result.get('frames', [])
                        for field, values in zip(frame['schema']['fields'], frame['data']['values'])
                        if field['name'] == column), f'Grafana MySQL SQL {ref} 缺预期 {column}')
        return '实际查询两个 PromQL 数据源及 MySQL 两份 JOIN，确认仪表板配置；交互点击需人工确认'

    def ops(self):
        metrics = {
            'frontend': 'greptime_servers_http_sql_elapsed_count',
            'wal_append': 'greptime_logstore_op_elapsed_count{logstore="raft-engine",optype="append_batch"}',
            'collector': '{__name__=~"otelcol_exporter_sent_(metric_points|log_records|spans)(_total)?"}',
            'etcd': 'etcd_server_has_leader',
        }
        missing = []
        for name, metric in metrics.items():
            result = self.prom(metric, db='ops')
            self.save('ops-' + name, result)
            if result.get('status') != 'success' or not result['data']['result']:
                missing.append(name)
        require(not missing, f'ops 缺核心样本 {missing}；核对目标版本实际指标、scrape 与授权')
        return 'frontend/WAL append/Collector/etcd 核心样本非空；PVC、S3 错误与回放不由此判定'

    def run(self, first_slice):
        if not self.check('集群拓扑', self.topology):
            return
        scenarios = SCENARIOS[:2] if first_slice else SCENARIOS
        if first_slice:
            start = int(time.time()) - 1
        else:
            warmup_start = int(time.time()) - 1

            def warmup():
                require(request(self.gateway + '/actuator/health')[2].get('status') == 'UP', 'gateway 健康检查未通过')
                for name in scenarios:
                    self.traffic(name, 'baseline')

            if not self.check('业务响应', warmup):
                return

            def preflight_signals():
                self.schema()
                self.metric_baseline(scenarios, warmup_start)
                return '已锁定 schema 和指标基线'

            if not self.check('三信号入库', preflight_signals):
                self.check('自监控', self.ops)
                return
            # A full UTC bucket lets a 15s exporter land increments in the same bucket as the events.
            start = (int(time.time()) // 30 + 1) * 30
            time.sleep(max(0, start + 1 - time.time()))
        traces = {}

        def checkout():
            if first_slice:
                require(request(self.gateway + '/actuator/health')[2].get('status') == 'UP', 'gateway 健康检查未通过')
            for name in scenarios:
                traces[name] = self.traffic(name, 'measured')
            require(len(set(traces.values())) == len(scenarios), '不同请求返回重复 trace_id')
            return f'受控业务响应与独立 X-Trace-Id: {", ".join(scenarios)}'
        if not self.check('业务响应', checkout):
            return
        bounds = dict(from_utc_s=start, to_utc_s=start + max(30, ((self.wait + 29) // 30) * 30))
        self.save('utc-window', bounds)
        def ingestion():
            def check_prom():
                metric = self.prom('sum by (scenario, result) (demo_checkout_requests_total{service="gateway-service"})')
                self.save('business-promql', metric)
                for scenario in traces:
                    positive_samples(metric, {scenario})
                    require(any(s.get('metric', {}).get('scenario') == scenario and
                                s['metric'].get('result') == RESULT[scenario] and float(s['value'][1]) > 0
                                for s in metric['data']['result']), f'{scenario} 缺预期 result 的正样本')
                    for table in ['demo_traces', 'demo_logs']:
                        rows = self.sql(f"SELECT trace_id FROM {table} WHERE trace_id = '{traces[scenario]}' LIMIT 1")
                        require(rows, f'{table} 未收到 {scenario} 的 trace_id')
            if first_slice:
                self.schema()
            self.poll(check_prom)
            if not first_slice:
                self.regions()
            return '实际 schema、三信号样本与 PromQL 非空' + ('' if first_slice else '，已记录物理业务 Region')
        self.check('三信号入库', ingestion)
        self.check('精确 JOIN', lambda: self.exact(traces, bounds))
        if first_slice:
            self.mark('时间桶 JOIN', '未运行', '首切只发两条请求，不用未知基线推断累计差分')
            return
        self.check('时间桶 JOIN', lambda: self.verify_buckets(traces, bounds))
        if self.grafana_auth:
            self.check('Grafana 数据源与仪表板', lambda: self.grafana_check(traces, bounds))
        else:
            self.mark('Grafana 数据源与仪表板', '前置阻塞', '需 GRAFANA_TOKEN 或 GRAFANA_ADMIN_PASSWORD')
        self.check('自监控', self.ops)


WAL_STEPS = (
    '先确认企业镜像、运行时 raft_engine + sync_write、独立 /wal PVC 和两项 failover 禁用；记录稳定 node ID / Region / PVC UID。',
    '在隔离且低负载的同 node 新探针 Region 记录 raft 日志、REGION_STATISTICS 和 RustFS 该 Region 的对象基线。',
    '经 Frontend SQL 插入唯一 marker 并记录成功；确认 local WAL 已写入，且 Region 统计与对象清单证明未生成 SST（若已刷盘则作废）。',
    '由操作者非优雅终止指定 Datanode 进程；不要删除 Pod/PVC、改路由或触发接管。恢复后核对原 node ID、原 Region、原 PVC UID。',
    '查询 marker 值并断言恰好一行；留存容器重启前后与回放日志/指标、耗时。缺任一证据都不能算 PASS。',
)
RUSTFS_STEPS = (
    '读取实际 SHOW CREATE TABLE 与 REGION_PEERS，解析 Trace/Logs/Metrics 物理表、Region、RustFS bucket/root。',
    '留存 Region 对象基线；显式执行目标版本的 ADMIN FLUSH_TABLE（指标刷物理表）。',
    '按对应 Region 记录新增的 Parquet/SST 与 manifest，再单独记录保留 WAL 后重启查询和可选冷读证据。',
    '未执行 flush 或只有空桶、探针和 Pod Ready，均不能算业务表落桶通过。',
)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        '先以 rancher-desktop / greptime-allinone-demo 对 svc/gateway-service、svc/grafana、'
        'svc/greptime-frontend 建立回环 port-forward 18080:8080、13000:3000、14000:4000；'
        '环境变量可覆盖 GATEWAY_URL/GRAFANA_URL/GREPTIME_URL 和凭据。'))
    parser.add_argument('report_dir', nargs='?', type=Path, help='证据目录；默认新建独立临时目录')
    parser.add_argument('--wait-seconds', default=120, type=int, help='各项遥测等待上限，默认 120 秒')
    switches = parser.add_mutually_exclusive_group()
    switches.add_argument('--first-slice', action='store_true', help='只触发 normal 和 payment_fail')
    switches.add_argument('--verify-local-wal-recovery', action='store_true', help='单独列出 WAL 回放的人工严格验收，不自动终止进程')
    switches.add_argument('--verify-rustfs', action='store_true', help='单独列出 RustFS 落桶的人工严格验收，不自动 flush')
    args = parser.parse_args()
    if not 30 <= args.wait_seconds <= 600:
        parser.error('--wait-seconds 必须在 30–600 之间')
    try:
        check = Verification(args.report_dir or Path(tempfile.mkdtemp(prefix='greptime-demo-')), args.wait_seconds)
        if args.verify_local_wal_recovery or args.verify_rustfs:
            for i, step in enumerate(WAL_STEPS if args.verify_local_wal_recovery else RUSTFS_STEPS, 1):
                print(f'{i}. {step}')
            for category in CATEGORIES[7:9] if args.verify_local_wal_recovery else CATEGORIES[6:7]:
                check.mark(category, '前置阻塞', '未运行；需在实际 GreptimeDB 集群执行并人工核对证据，脚本不做集群变更')
        else:
            check.run(args.first_slice)
        return check.summarize()
    except (CheckError, OSError, ValueError) as exc:
        print(f'验收未运行: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
