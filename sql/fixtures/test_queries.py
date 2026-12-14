"""Exercise the real query templates with isolated SQLite dialect adapters (not a GreptimeDB test)."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / directory) for directory in ('sql', 'scripts', 'grafana')]
from demo_queries import render, substitute, template
from generate import (BOUNDS, GREPTIME_CLUSTER, OPS, OUT, RUSTFS, RUSTFS_GROUPS, SQL,
                      dashboards, generate, rustfs_dashboard, selector)
from verify_demo import exact_evidence, positive_samples, sql_rows, CheckError, Verification

BOUNDS_TEST = dict(from_utc_s=30, to_utc_s=90)
TRACE = 'a' * 32
BUCKET_TEST = dict(bucket_utc_s=30, service='gateway-service', scenario='payment_fail')


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.create_function('date_bin', 2, lambda seconds, instant: instant // seconds * seconds)
        self.db.create_function('to_unixtime', 1, lambda seconds: seconds)
        self.db.create_function('json_get_string', 2, lambda data, path: json.loads(data).get(path[2:]) if data else None)
        self.db.executescript(Path(__file__).with_name('checkout.sql').read_text(encoding='utf-8'))

    def query(self, name, **values):
        sql = render(name, **(BOUNDS_TEST | values))
        sql = sql.replace("INTERVAL '30' SECOND", '30').replace('TIMESTAMPSECOND', 'INTEGER').replace('TRY_CAST(', 'CAST(')
        return [dict(row) for row in self.db.execute(sql)]

    def test_exact_join(self):
        rows = self.query('exact', trace_id=TRACE)
        self.assertEqual([r['log_body'] for r in rows], ['checkout.failed', 'checkout.failed', 'payment.attempt.failed', None])
        self.assertEqual({r['trace_id'] for r in rows}, {TRACE})
        self.assertEqual([], self.query('exact', trace_id='0' * 32))
        self.assertEqual([], self.query('exact', trace_id='a0' * 16))
        self.assertEqual([], self.query('exact', trace_id=TRACE, from_utc_s=0, to_utc_s=30))

    def test_utc_buckets_and_missing_deltas(self):
        rows = self.query('buckets')
        index = {(r['bucket_utc'], r['scenario']): r for r in rows}
        self.assertEqual(set(index), {(30, 'payment_fail'), (60, 'payment_fail'), (30, 'first_sample'), (60, 'normal'), (60, 'log_only')})
        keys = ['metric_samples', 'known_deltas', 'known_requests', 'known_errors', 'checkout_spans', 'max_checkout_ms', 'terminal_logs', 'failed_logs']
        expected = {
            (30, 'payment_fail'): [5, 4, 6, 4, 2, 1400, 1, 1],
            (60, 'payment_fail'): [2, 2, 0, 0, 1, 10, 2, 2],
            (30, 'first_sample'): [1, 0, None, None, None, None, None, None],
            (60, 'normal'): [None, None, None, None, 1, 10, None, None],
            (60, 'log_only'): [None, None, None, None, None, None, 1, 0],
        }
        for key, values in expected.items():
            self.assertEqual([index[key][col] for col in keys], values, key)
        partial = self.query('buckets', from_utc_s=31, to_utc_s=60)
        self.assertEqual(next(row['known_requests'] for row in partial if row['scenario'] == 'payment_fail'), 3)
        self.assertTrue(all(row['bucket_utc'] == 30 for row in partial))

    def test_bucket_traces_use_all_keys_and_exact_join_follows(self):
        selected = self.query('bucket_traces', **BUCKET_TEST)
        self.assertEqual([r['trace_id'] for r in selected], ['a' * 32, 'b' * 32])
        self.assertEqual([r['trace_id'] for r in self.query('bucket_traces', **(BUCKET_TEST | {'bucket_utc_s': 60}))], ['c' * 32])
        for change in [{'bucket_utc_s': 90}, {'service': 'other-service'}, {'scenario': 'normal'}, {'to_utc_s': 30}]:
            self.assertEqual([], self.query('bucket_traces', **(BUCKET_TEST | change)))
        self.assertTrue(any(r['log_body'] == 'payment.attempt.failed' for r in self.query('exact', trace_id=selected[0]['trace_id'])))
        with self.assertRaises(ValueError):
            render('exact', **BOUNDS_TEST, trace_id="' OR 1 = 1 --")


class ProvisioningTests(unittest.TestCase):
    def test_generated_file_and_dashboard_query_sources(self):
        self.assertEqual(OUT.read_text(encoding='utf-8'), generate())
        by_uid = {d['uid']: d for d in dashboards()}
        buckets = by_uid['greptime-demo-buckets']['panels']
        ctes, _ = template('buckets').split('-- @bucket-output', 1)
        sql = lambda panel: panel['targets'][0]['rawSql']
        self.assertTrue(sql(buckets[0]).startswith(substitute(ctes, **BOUNDS)))
        self.assertEqual(sql(buckets[1]), substitute(template('buckets'), **BOUNDS))
        self.assertEqual(sql(buckets[2]), substitute(template('bucket_traces'), **BOUNDS, bucket_utc_s=selector('bucket'),
                                                       service=selector('service'), scenario=selector('scenario')))
        data_link = buckets[0]['fieldConfig']['overrides'][0]['properties'][0]['value'][0]['url']
        self.assertIn('from=${__from}&to=${__to}&var-bucket=', data_link)
        self.assertIn('&var-service=', data_link)
        self.assertIn('&var-scenario=', data_link)
        trace_link = buckets[2]['fieldConfig']['overrides'][0]['properties'][0]['value'][0]['url']
        self.assertIn('from=${__from}&to=${__to}&var-trace=${__value.raw}', trace_link)
        self.assertEqual(sql(by_uid['greptime-demo-trace']['panels'][0]), substitute(template('exact'), **BOUNDS, trace_id=selector('trace')))
        for variable in ('bucket', 'service', 'scenario', 'trace'):
            self.assertEqual(selector(variable), "'${" + variable + ":percentencode}'")

    def test_greptime_preserves_official_panels_and_binds_local_queries(self):
        official = json.loads(GREPTIME_CLUSTER.read_text(encoding='utf-8'))
        local = next(d for d in dashboards() if d['uid'] == 'greptime-demo-ops')

        def flatten(panels):
            return {p['id']: p for p in panels + [child for p in panels for child in p.get('panels', [])]}

        source, bound = flatten(official['panels']), flatten(local['panels'])
        self.assertEqual(sum(p['type'] != 'row' for p in source.values()), 161)
        self.assertEqual(len(bound) - len(source), 10)
        for identifier, panel in source.items():
            adapted = bound[identifier]
            self.assertEqual(adapted['title'], panel['title'])
            self.assertEqual(len(adapted.get('targets', [])), len(panel.get('targets', [])))
            for item, target in zip(panel.get('targets', []), adapted.get('targets', [])):
                if 'rawSql' in item:
                    self.assertEqual(target['rawSql'], item['rawSql'])
                    self.assertEqual(target['datasource'], SQL)
                elif 'expr' in item:
                    self.assertEqual(target['datasource'], OPS)
                if panel['title'] == 'Total Query Rate':
                    self.assertIn('or vector(0)', target['expr'])
                    self.assertIn('and on()', target['expr'])
        self.assertEqual({v['name'] for v in local['templating']['list']},
                         {'frontend', 'datanode', 'metasrv', 'flownode'})
        self.assertTrue(all(v['datasource'] == OPS for v in local['templating']['list']))
        ingestion = next(p for p in bound.values() if p['title'] == 'Total Ingestion Rate')
        self.assertIn('greptime_table_operator_ingest_rows_total', ingestion['targets'][0]['expr'])

    def test_business_runtime_dashboard_has_separate_sources_and_folder(self):
        d = next(item for item in dashboards() if item['uid'] == 'greptime-demo-business-runtime')
        panels = [p for p in d['panels'] if p['type'] != 'row']
        self.assertGreaterEqual(len(panels), 60)
        self.assertEqual(len({p['id'] for p in d['panels']}), len(d['panels']))
        groups = [p['title'] for p in d['panels'] if p['type'] == 'row']
        for prefix in ('Business Overview', 'Spring Boot', 'JDK', 'Kubernetes'):
            self.assertTrue(any(title.startswith(prefix) for title in groups))
        for p in panels:
            for target in p['targets']:
                if target['datasource'] == OPS:
                    self.assertIn('job="business-pods"', target['expr'])
                else:
                    self.assertEqual(target['datasource']['uid'], 'greptime-prom-public')
                    self.assertIn('${module:regex}', target['expr'])
        manifest, = [doc for doc in generate().split('\n---\n') if 'greptime-demo-business-runtime.json:' in doc]
        self.assertIn('name: grafana-business-runtime-dashboard', manifest)
        self.assertIn('folderUid: business-runtime', generate())

    def test_etcd_dashboard_is_provisioned_and_scoped(self):
        etcd = next(d for d in dashboards() if d['uid'] == 'greptime-demo-etcd')
        charts = [panel for panel in etcd['panels'] if panel['type'] != 'row']
        self.assertEqual(len(etcd['panels']) - len(charts), 8)
        self.assertGreaterEqual(len(charts), 50)
        ids = [panel['id'] for panel in etcd['panels']]
        self.assertEqual(len(ids), len(set(ids)))
        variable, = etcd['templating']['list']
        self.assertEqual(variable['datasource'], OPS)
        self.assertEqual(variable['definition'], 'label_values(up{job="etcd"},instance)')
        for panel in charts:
            for target in panel['targets']:
                self.assertEqual(target['datasource'], OPS)
                self.assertIn('job="etcd",instance=~"${member:regex}"', target['expr'])
        generated = generate()
        manifests = generated.split('\n---\n')
        etcd_manifest, = [doc for doc in manifests if 'greptime-demo-etcd.json:' in doc]
        self.assertIn('name: grafana-etcd-dashboard', etcd_manifest)
        self.assertEqual(etcd_manifest.count('.json:'), 1)
        self.assertIn('folderUid: etcd', generated)
        self.assertEqual(generated.count('/var/lib/grafana/etcd-dashboards'), 2)

    def test_rustfs_preserves_official_queries_and_binds_datasource(self):
        def without_datasources(node):
            if isinstance(node, dict):
                return {key: without_datasources(value) for key, value in node.items() if key != 'datasource'}
            if isinstance(node, list):
                return [without_datasources(value) for value in node]
            return node

        def assert_panels(panels):
            for panel in panels:
                for target in panel.get('targets', []):
                    self.assertEqual(target.get('datasource', panel.get('datasource')), RUSTFS)
                assert_panels(panel.get('panels', []))

        self.assertEqual([len(paths) for _, paths in RUSTFS_GROUPS], [1, 8])
        uids = set()
        for _, paths in RUSTFS_GROUPS:
            for path in paths:
                with self.subTest(path=path.name):
                    official = json.loads(path.read_text(encoding='utf-8'))
                    provisioned = rustfs_dashboard(path)
                    self.assertNotIn(provisioned['uid'], uids)
                    uids.add(provisioned['uid'])
                    self.assertEqual(provisioned['annotations'], official['annotations'])
                    self.assertEqual(provisioned['uid'], official['uid'])
                    self.assertEqual(provisioned['title'], official['title'])
                    self.assertEqual(without_datasources(provisioned['panels']), without_datasources(official['panels']))
                    official_variables = [var for var in official['templating']['list'] if var['type'] != 'datasource']
                    variables = provisioned['templating']['list']
                    self.assertEqual(without_datasources(variables), without_datasources(official_variables))
                    for variable in variables:
                        if variable['type'] == 'query':
                            self.assertEqual(variable['datasource'], RUSTFS)
                    assert_panels(provisioned['panels'])


class VerificationTests(unittest.TestCase):
    def test_api_empty_or_invalid_is_not_evidence(self):
        for payload in ({'code': 12, 'error': 'bad SQL'}, {'output': [{'affectedrows': 1}]}):
            with self.assertRaises(CheckError):
                sql_rows(payload)
        with self.assertRaises(CheckError):
            positive_samples({'status': 'success', 'data': {'result': []}}, {'normal'})
        with self.assertRaises(CheckError):
            exact_evidence([], 'payment_retry')

    def test_first_slice_sends_exactly_two_requests_no_bucket_inference(self):
        with tempfile.TemporaryDirectory() as report, patch('verify_demo.request', return_value=(200, {}, {'status': 'UP'})):
            check = Verification(Path(report), 30)
            with patch.multiple(check, topology=lambda: None, schema=lambda: None,
                                prom=lambda *a: None, poll=lambda *a: None,
                                exact=lambda *a: None):
                with patch.object(check, 'traffic', side_effect=['a' * 32, 'b' * 32]) as traffic:
                    check.run(first_slice=True)
            self.assertEqual([entry.args for entry in traffic.call_args_list], [('normal', 'measured'), ('payment_fail', 'measured')])
            self.assertEqual(check.status['Time Bucket JOIN'][0], 'NOT RUN')

    def test_recovery_and_rustfs_never_report_pass_without_real_evidence(self):
        for flag, expected in [('--verify-local-wal-recovery', 'Same Datanode Local WAL Replay'),
                               ('--verify-rustfs', 'RustFS SST/manifest')]:
            with tempfile.TemporaryDirectory() as report:
                process = subprocess.run([str(ROOT / 'scripts/verify-e2e.sh'), report, flag], capture_output=True, text=True)
                self.assertEqual(process.returncode, 1, process.stderr)
                content = (Path(report) / 'verification-report.txt').read_text(encoding='utf-8')
                self.assertIn(f'{expected}: BLOCKED', content)
                self.assertNotIn('PASS', content)


if __name__ == '__main__':
    unittest.main()
