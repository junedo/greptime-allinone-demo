"""Canonical query composition for Grafana, acceptance and offline fixtures."""
from pathlib import Path
import re

SQL = Path(__file__).resolve().parent
BUCKET_OUTPUT = '-- @bucket-output'
QUERY_TOKEN = re.compile(r'(?<!:):([a-z][a-z0-9_]*)\b')


def template(name):
    if name == 'exact':
        return (SQL / '01_trace_logs.sql').read_text(encoding='utf-8')
    buckets = (SQL / '02_three_signals.sql').read_text(encoding='utf-8')
    if name == 'buckets':
        return buckets
    if name == 'bucket_traces':
        return buckets.split(BUCKET_OUTPUT, 1)[0] + (SQL / '03_bucket_traces.sql').read_text(encoding='utf-8')
    raise ValueError(f'Unknown query: {name}')


def substitute(query, **expressions):
    return QUERY_TOKEN.sub(lambda match: expressions[match[1]], query)


def render(name, **params):
    expressions = {}
    for key, value in params.items():
        if key in {'from_utc_s', 'to_utc_s', 'bucket_utc_s'} and type(value) is int and value >= 0:
            expressions[key] = str(value)
        elif key == 'trace_id' and re.fullmatch(r'[0-9a-f]{32}', value):
            expressions[key] = f"'{value}'"
        elif key in {'service', 'scenario'} and re.fullmatch(r'[a-z0-9_-]+', value):
            expressions[key] = f"'{value}'"
        else:
            raise ValueError(f'Invalid SQL parameter: {key}')
    return substitute(template(name), **expressions)
