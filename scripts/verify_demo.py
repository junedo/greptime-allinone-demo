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
CATEGORIES = ('Cluster Topology', 'Business Responses', 'Three-Signal Ingestion', 'Exact JOIN',
              'Time Bucket JOIN', 'Grafana Data Sources and Dashboards', 'RustFS SST/manifest',
              'Same Datanode Local WAL Persistence', 'Same Datanode Local WAL Replay', 'Self-Monitoring')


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
            f'{key} must be a host loopback port-forward URL')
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
            raise CheckError(f'{urlsplit(url).path} did not return valid JSON') from exc


def sql_rows(payload):
    require(payload.get('code', 0) == 0 and not payload.get('error'),
            f'GreptimeDB SQL error: {payload.get("error", payload.get("code"))}')
    output = payload.get('output', [])
    require(len(output) == 1 and 'records' in output[0], 'SQL did not return exactly one result set')
    records = output[0]['records']
    columns = [column['name'] for column in records['schema']['column_schemas']]
    return [dict(zip(columns, row, strict=True)) for row in records['rows']]


def positive_samples(payload, scenarios):
    require(payload.get('status') == 'success', f'PromQL error: {payload.get("error", "unknown")}')
    samples = payload['data']['result']
    require(any(s.get('metric', {}).get('scenario') in scenarios and float(s['value'][1]) > 0
                for s in samples), 'PromQL did not return the expected nonzero samples')


def exact_evidence(rows, scenario):
    spans = {row['span_id']: row for row in rows}
    terminal = 'checkout.failed' if scenario == 'payment_fail' else 'checkout.completed'
    orch = [r for r in spans.values() if r['span_name'] == 'checkout orchestration'
            and r['service_name'] == 'gateway-service']
    require(len(orch) == 1, f'{scenario}: Expected exactly one gateway checkout span')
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
            f'{scenario}: Checkout span has no gateway parent span')
    for name, service, client in (('inventory reservation', 'inventory-service', 'inventory http call'),
                                  ('payment charge', 'payment-service', 'payment http call')):
        children = [r for r in spans.values() if r['span_name'] == name and r['service_name'] == service]
        require(children and all(checkout in chain(r) and any(
            spans[parent]['service_name'] == 'gateway-service' and spans[parent]['span_name'] == client
            for parent in chain(r)) for r in children), f'{scenario}: Incomplete parent-child span chain for {name}')
        if scenario == 'slow_inventory' and service == 'inventory-service':
            require(max(r['duration_nano'] for r in children) >= 1_000_000_000 and
                    checkout_duration >= 1_000_000_000, 'slow_inventory: Did not observe at least 1 second of latency')

    def events(service, span_name, body):
        return [r for r in rows if r['service_name'] == service == r['log_service']
                and r['span_name'] == span_name and r['log_body'] == body]

    terminals = [r for r in rows if r['log_service'] == 'gateway-service'
                 and r['log_body'] in {'checkout.completed', 'checkout.failed'}]
    require(len(terminals) == 1 and terminals[0]['span_id'] == checkout and terminals[0]['log_body'] == terminal
            and terminals[0]['log_scenario'] == scenario, f'{scenario}: Gateway terminal log did not match the checkout span exactly')
    failures = events('payment-service', 'payment charge', 'payment.attempt.failed')
    completions = events('payment-service', 'payment charge', 'payment.attempt.completed')
    if scenario in {'payment_fail', 'payment_retry'}:
        require(failures, f'{scenario}: No exact match for a payment failure log')
    if scenario != 'payment_fail':
        require(completions, f'{scenario}: No exact match for a successful payment log')
    else:
        require(not completions, 'payment_fail: Unexpected successful payment log')
    if scenario == 'payment_retry':
        require(any(f['span_id'] != c['span_id'] and f['log_time_utc'] < c['log_time_utc']
                    for f in failures for c in completions), 'No evidence of a failed payment attempt followed by a successful one')


class Verification:
    def __init__(self, report, wait):
        self.report = report
        self.report.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.wait = wait
        self.status = dict.fromkeys(CATEGORIES, ('NOT RUN', ''))
        self.gateway = get_endpoint('GATEWAY_URL', 18080)
        self.greptime = get_endpoint('GREPTIME_URL', 14000)
        self.grafana = get_endpoint('GRAFANA_URL', 13000)
        user, password = os.environ.get('GREPTIME_USERNAME', ''), os.environ.get('GREPTIME_PASSWORD', '')
        require(bool(user) == bool(password), 'Set both Greptime credentials or leave both empty')
        self.auth = basic(user, password) if user else None
        token, admin = os.environ.get('GRAFANA_TOKEN'), os.environ.get('GRAFANA_ADMIN_PASSWORD')
        self.grafana_auth = 'Bearer ' + token if token else basic('admin', admin) if admin else None

    def save(self, name, body):
        (self.report / (name + '.json')).write_text(json.dumps(body, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def mark(self, category, result, message=''):
        self.status[category] = result, message

    def summarize(self):
        lines = [f'{key}: {state}' + (f' — {note}' if note else '') for key, (state, note) in self.status.items()]
        lines.append('Cross-node failover, host failure, and full database recovery from S3 alone were not verified.')
        report = '\n'.join(lines) + '\n'
        (self.report / 'verification-report.txt').write_text(report, encoding='utf-8')
        print(report, end='')
        print(f'Evidence directory: {self.report}')
        return int(any(state in {'FAIL', 'BLOCKED'} for state, _ in self.status.values()))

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
                    raise CheckError(f'Timed out. Most recent error: {exc}') from exc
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
        require({svc['metadata']['name'] for svc in services} == targets.keys(), 'Service names do not match')
        for svc in services:
            name, spec = svc['metadata']['name'], svc['spec']
            require(svc['metadata']['namespace'] == NAMESPACE and spec['type'] == 'ClusterIP' and
                    targets[name] <= {p['port'] for p in spec['ports']}, f'{name}: Namespace, Service type, or ports do not match')
        cluster = self.sql('SELECT * FROM information_schema.cluster_info', 'cluster-info')
        require(Counter(r['peer_type'] for r in cluster) == {'DATANODE': 2, 'FRONTEND': 1, 'METASRV': 1}
                and len({r['peer_id'] for r in cluster if r['peer_type'] == 'DATANODE'}) == 2,
                'Could not confirm the expected topology: 2 Datanodes, 1 Frontend, and 1 Metasrv')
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
                            and claim['spec']['accessModes'] == ['ReadWriteOnce'],
                            'Datanode /wal lacks a bound ReadWriteOnce PVC on a StatefulSet pod')
                    wallets.append({'pod': pod['metadata']['name'], 'image': container['image'],
                                    'node': spec['nodeName'], 'claim': claim['metadata']['name'],
                                    'uid': claim['metadata']['uid'], 'volume': claim['spec']['volumeName']})
        self.save('wal-pvc-attachments', wallets)
        require(all(len({item[k] for item in wallets}) == 2 for k in ('pod', 'uid', 'volume'))
                and len(wallets) == 2, 'Could not confirm two distinct Datanode WAL PVCs and PVs')
        return ('Verified Services, database roles, and two /wal PVCs. '
                'This does not verify the effective WAL configuration, failover, or a probe region.')

    def traffic(self, scenario, phase):
        expected = 502 if scenario == 'payment_fail' else 200
        status, headers, body = request(self.gateway + '/api/checkout/scenario',
                                        params={'scenario': scenario, 'productId': 'demo-product', 'quantity': 2},
                                        acceptable=(200, 502))
        trace = (headers.get('X-Trace-Id') or '').strip()
        self.save(f'{phase}-{scenario}-response', {'status': status, 'trace_id': trace, 'body': body})
        require(status == expected and isinstance(body, dict) and isinstance(body.get('requestId'), str)
                and bool(body['requestId']), f'{scenario}: Unexpected HTTP status or response body')
        require(re.fullmatch(r'[0-9a-f]{32}', trace) and trace != '0' * 32, f'{scenario}: Missing a valid X-Trace-Id')
        if expected == 200:
            require(body.get('success') is True and body.get('scenario') == scenario and
                    body.get('inventoryStatus') == 'RESERVED' and body.get('paymentStatus') == 'CHARGED',
                    f'{scenario}: Inventory reservation or payment did not succeed')
        else:
            require(body.get('success') is not True and bool(body.get('code')), 'payment_fail: Missing the controlled error response')
        return trace

    def schema(self):
        def check():
            for table, expected in TABLES.items():
                rows = self.sql(f'DESCRIBE {table}', f'{table}-describe')
                columns = {str(next(iter(row.values()))) for row in rows}
                require(not (expected - columns), f'{table}: Missing columns {sorted(expected - columns)}')
                self.sql(f'SHOW CREATE TABLE {table}', f'{table}-create')
        self.poll(check)

    def metric_baseline(self, scenarios, since):
        def check():
            active = self.sql('SELECT scenario, result, instance_id, greptime_timestamp FROM demo_checkout_requests_total '
                              f"WHERE service = 'gateway-service' AND greptime_timestamp >= CAST({since} AS TIMESTAMPSECOND) "
                              'AND greptime_value > 0', 'metric-baseline')
            require(all(any(row['scenario'] == s and row['result'] == RESULT[s] and row['instance_id']
                            for row in active) for s in scenarios), 'Missing pre-window cumulative counter baselines for one or more scenarios')
        self.poll(check)

    def exact(self, traces, bounds):
        for scenario, trace in traces.items():
            def check():
                rows = self.sql(render('exact', trace_id=trace, **bounds), f'exact-{scenario}')
                exact_evidence(rows, scenario)
            self.poll(check)
        wrong = ('b' if next(iter(traces.values())).startswith('a') else 'a') + next(iter(traces.values()))[1:]
        require(not self.sql(render('exact', trace_id=wrong, **bounds), 'exact-wrong-trace'), 'An incorrect trace_id returned records')
        cutoff = dict(from_utc_s=bounds['from_utc_s'] - 300, to_utc_s=bounds['from_utc_s'] - 1)
        require(not self.sql(render('exact', trace_id=next(iter(traces.values())), **cutoff), 'exact-wrong-time'),
                'The correct trace_id returned records in the wrong time window')
        return ('Verified parent-child span chains across three services, terminal events, slow inventory, and payment retries. '
                'The wrong trace ID and wrong time window returned no records.')

    def regions(self):
        ddl = self.sql('SHOW CREATE TABLE demo_checkout_requests_total', 'demo_checkout_requests_total-create')
        require(len(ddl) == 1, 'Missing SHOW CREATE TABLE result for the metrics table')
        text = ' '.join(str(v) for v in ddl[0].values())
        physical = re.search(r'\bon_physical_table["`]?\s*=\s*[\'"]([a-zA-Z0-9_]+)[\'"]', text, re.I)
        metric_table = physical[1] if physical else 'demo_checkout_requests_total'
        if not physical:
            require(not re.search(r'ENGINE\s*=\s*metric\b', text, re.I), 'Could not resolve the physical table for the logical metrics table')
        target = {'demo_traces', 'demo_logs', metric_table}
        listed = ','.join(f"'{table}'" for table in sorted(target))
        regions = self.sql('SELECT table_name, region_id, peer_id, is_leader, status FROM information_schema.region_peers '
                           f"WHERE table_schema = 'public' AND table_name IN ({listed}) ORDER BY table_name, region_id", 'business-regions')
        require(target == {r['table_name'] for r in regions if r['is_leader'] == 'Yes' and r['peer_id'] is not None},
                'Could not find region leaders for all three signal types in their physical tables')

    def verify_buckets(self, traces, bounds):
        def check():
            buckets = self.sql(render('buckets', **bounds), 'three-signals')
            require(all(any(b['scenario'] == s and (b['known_requests'] or 0) > 0 for b in buckets)
                        for s in traces), 'Waiting for new known cumulative counter deltas for each scenario in the time window')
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
            raise CheckError('No completed UTC bucket contained the payment_fail error delta, terminal log, and current trace. '
                             'Check the 15-second export interval and the clock.')
        selection = self.poll(check)
        for key, value in [('service', 'wrong-service'), ('scenario', 'wrong_scenario'),
                           ('bucket_utc_s', bounds['to_utc_s'])]:
            require(not self.sql(render('bucket_traces', **(selection | {key: value}), **bounds), f'bucket-wrong-{key}'),
                    f'An incorrect {key} correlation key returned a trace')
        return ('The failure bucket contained all three signals. Independent aggregation matched the SQL result, '
                'and no traces matched an incorrect service, scenario, or time bucket.')

    def independent_bucket_counts(self, row, bounds):
        start, end = bounds['from_utc_s'], bounds['to_utc_s']
        bucket = row['bucket_utc']
        service, scenario = row['service'], row['scenario']
        require(service == 'gateway-service' and scenario == 'payment_fail', 'Independent aggregation only supports the verification failure scenario')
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
        require(all(row[key] == value for key, value in expected.items()),
                f'Independent counts did not match the time bucket: {expected}')

    def grafana_check(self, traces, bounds):
        _, _, health = request(self.grafana + '/api/health')
        self.save('grafana-health', health)
        require(health.get('database') == 'ok', 'The Grafana database is not ready')
        require(self.grafana_auth, 'Set GRAFANA_TOKEN or GRAFANA_ADMIN_PASSWORD to verify live data sources and dashboards')
        for uid in DASHBOARDS:
            _, _, body = request(self.grafana + '/api/dashboards/uid/' + uid, auth=self.grafana_auth)
            require(body['dashboard']['uid'] == uid, f'Grafana dashboard {uid} is not provisioned')
        for uid, source_type, url in [('greptime-prom-public', 'prometheus', 'http://greptime-frontend:4000/v1/prometheus'),
                                      ('greptime-prom-ops', 'prometheus', 'http://greptime-frontend:4000/v1/prometheus'),
                                      ('greptime-sql-public', 'mysql', 'greptime-frontend:4002')]:
            _, _, config = request(self.grafana + '/api/datasources/uid/' + uid, auth=self.grafana_auth)
            require(config.get('type') == source_type and config.get('url') == url, f'{uid} does not point to the expected Frontend')
        for db, expr in {'public': 'demo_checkout_requests_total{service="gateway-service"}',
                         'ops': 'etcd_server_has_leader'}.items():
            path = f'/api/datasources/proxy/uid/greptime-prom-{db}/api/v1/query'
            _, _, body = request(self.grafana + path, params={'query': expr}, auth=self.grafana_auth)
            self.save(f'grafana-promql-{db}', body)
            require(body.get('status') == 'success' and body['data']['result'], f'Grafana {db} did not return live PromQL data')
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
            require(not result.get('error'), f'Grafana MySQL query {ref} failed')
            require(any(expected in values for frame in result.get('frames', [])
                        for field, values in zip(frame['schema']['fields'], frame['data']['values'])
                        if field['name'] == column), f'Grafana MySQL query {ref} did not return the expected {column} value')
        return ('Verified dashboard provisioning, queried both PromQL data sources, and ran both MySQL JOIN queries. '
                'Verify dashboard clicks manually.')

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
        require(not missing, f'ops is missing core samples {missing}. Check the metrics in the deployed version, scraping, and permissions.')
        return ('Found core samples for Frontend, WAL appends, Collector, and etcd. '
                'This does not verify PVCs, S3 errors, or WAL replay.')

    def run(self, first_slice):
        if not self.check('Cluster Topology', self.topology):
            return
        scenarios = SCENARIOS[:2] if first_slice else SCENARIOS
        if first_slice:
            start = int(time.time()) - 1
        else:
            warmup_start = int(time.time()) - 1

            def warmup():
                require(request(self.gateway + '/actuator/health')[2].get('status') == 'UP', 'Gateway health check failed')
                for name in scenarios:
                    self.traffic(name, 'baseline')

            if not self.check('Business Responses', warmup):
                return

            def preflight_signals():
                self.schema()
                self.metric_baseline(scenarios, warmup_start)
                return 'Confirmed the schema and metric baselines'

            if not self.check('Three-Signal Ingestion', preflight_signals):
                self.check('Self-Monitoring', self.ops)
                return
            # A full UTC bucket lets a 15s exporter land increments in the same bucket as the events.
            start = (int(time.time()) // 30 + 1) * 30
            time.sleep(max(0, start + 1 - time.time()))
        traces = {}

        def checkout():
            if first_slice:
                require(request(self.gateway + '/actuator/health')[2].get('status') == 'UP', 'Gateway health check failed')
            for name in scenarios:
                traces[name] = self.traffic(name, 'measured')
            require(len(set(traces.values())) == len(scenarios), 'Different requests returned duplicate trace IDs')
            return f'Controlled checkout responses with distinct X-Trace-Id values: {", ".join(scenarios)}'
        if not self.check('Business Responses', checkout):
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
                                for s in metric['data']['result']), f'{scenario}: No positive sample with the expected result label')
                    for table in ['demo_traces', 'demo_logs']:
                        rows = self.sql(f"SELECT trace_id FROM {table} WHERE trace_id = '{traces[scenario]}' LIMIT 1")
                        require(rows, f'{table} did not contain the trace_id for {scenario}')
            if first_slice:
                self.schema()
            self.poll(check_prom)
            if not first_slice:
                self.regions()
            return ('Verified the live schema and found samples for all three signals and PromQL results.'
                    + ('' if first_slice else ' Recorded the physical regions for business tables.'))
        self.check('Three-Signal Ingestion', ingestion)
        self.check('Exact JOIN', lambda: self.exact(traces, bounds))
        if first_slice:
            self.mark('Time Bucket JOIN', 'NOT RUN',
                      'First-slice mode sends only two requests and does not infer counter deltas from unknown baselines')
            return
        self.check('Time Bucket JOIN', lambda: self.verify_buckets(traces, bounds))
        if self.grafana_auth:
            self.check('Grafana Data Sources and Dashboards', lambda: self.grafana_check(traces, bounds))
        else:
            self.mark('Grafana Data Sources and Dashboards', 'BLOCKED', 'Set GRAFANA_TOKEN or GRAFANA_ADMIN_PASSWORD')
        self.check('Self-Monitoring', self.ops)


WAL_STEPS = (
    'Confirm the Enterprise image, runtime raft_engine and sync_write settings, a dedicated /wal PVC, and that both '
    'failover settings are disabled. Record the stable node ID, region, and PVC UID.',
    'In a new, isolated, low-load probe region on the same node, capture baseline raft logs, REGION_STATISTICS, '
    'and RustFS objects for that region.',
    'Insert a unique marker using Frontend SQL and record the successful write. Confirm that the local WAL was written '
    'and that region statistics and the object listing show no new SSTs. Discard the trial if a flush already occurred.',
    'Manually terminate the selected Datanode process without a graceful shutdown. Do not delete the Pod or PVC, '
    'change routing, or trigger failover. After recovery, verify that the node ID, region, and PVC UID are unchanged.',
    'Query the marker and confirm that exactly one row is returned. Record evidence from before and after the container '
    'restart, replay logs and metrics, and elapsed time. Mark PASS only when all evidence is present.',
)
RUSTFS_STEPS = (
    'Use live SHOW CREATE TABLE and REGION_PEERS results to identify the physical trace, log, and metrics tables, '
    'their regions, and the RustFS bucket and root.',
    'Record baseline objects for each region. Explicitly run ADMIN FLUSH_TABLE as supported by the deployed version; '
    'flush the physical table for metrics.',
    'Record new Parquet/SST and manifest objects for each relevant region. Separately record the query result after '
    'restarting with the WAL retained, and optionally capture cold-read evidence.',
    'Do not mark business-table storage as passed without a flush or based only on an empty bucket, probes, and Ready Pods.',
)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        'First run python3 -B scripts/port-forward-consoles.py to set up loopback forwarding for the gateway, Grafana, '
        'and GreptimeDB Frontend in rancher-desktop / greptime-allinone-demo. The default local ports are 18080, 13000, '
        'and 14000, respectively. Set GATEWAY_URL, GRAFANA_URL, and GREPTIME_URL if the assigned ports differ, and set '
        'credential environment variables as needed.'))
    parser.add_argument('report_dir', nargs='?', type=Path, help='Evidence directory; defaults to a new temporary directory')
    parser.add_argument('--wait-seconds', default=120, type=int, help='Maximum wait per telemetry check, in seconds (default: 120)')
    switches = parser.add_mutually_exclusive_group()
    switches.add_argument('--first-slice', action='store_true', help='Trigger only normal and payment_fail')
    switches.add_argument('--verify-local-wal-recovery', action='store_true',
                          help='Print the manual WAL replay verification steps without terminating any processes')
    switches.add_argument('--verify-rustfs', action='store_true',
                          help='Print the manual RustFS storage verification steps without flushing tables')
    args = parser.parse_args()
    if not 30 <= args.wait_seconds <= 600:
        parser.error('--wait-seconds must be between 30 and 600')
    try:
        check = Verification(args.report_dir or Path(tempfile.mkdtemp(prefix='greptime-demo-')), args.wait_seconds)
        if args.verify_local_wal_recovery or args.verify_rustfs:
            for i, step in enumerate(WAL_STEPS if args.verify_local_wal_recovery else RUSTFS_STEPS, 1):
                print(f'{i}. {step}')
            for category in CATEGORIES[7:9] if args.verify_local_wal_recovery else CATEGORIES[6:7]:
                check.mark(category, 'BLOCKED', 'Not run. Perform the steps on a live GreptimeDB cluster and review the '
                           'evidence manually. The script makes no cluster changes.')
        else:
            check.run(args.first_slice)
        return check.summarize()
    except (CheckError, OSError, ValueError) as exc:
        print(f'Verification did not run: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
