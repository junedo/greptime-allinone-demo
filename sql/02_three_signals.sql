-- UTC [from, to); 30-second Unix-aligned buckets, represented as epoch seconds.
-- Metrics belong to their *export* bucket; spans/logs use their own event times.
-- The join correlates time/service/scenario, not individual metric increments with requests.
WITH metric_samples AS (
    SELECT greptime_timestamp AS sample_time, service, scenario, result, instance_id,
           greptime_value AS sample_value
    FROM demo_checkout_requests_total
    WHERE greptime_timestamp < CAST(:to_utc_s AS TIMESTAMPSECOND)
      AND service = 'gateway-service' AND scenario <> '' AND instance_id <> ''
      AND result IN ('success', 'error') AND greptime_value >= 0
), metric_baselines AS (
    SELECT *, ROW_NUMBER() OVER (
        PARTITION BY service, scenario, result, instance_id ORDER BY sample_time DESC
    ) AS rn
    FROM metric_samples WHERE sample_time < CAST(:from_utc_s AS TIMESTAMPSECOND)
), metric_input AS (
    SELECT sample_time, service, scenario, result, instance_id, sample_value
    FROM metric_baselines WHERE rn = 1
    UNION ALL
    SELECT sample_time, service, scenario, result, instance_id, sample_value
    FROM metric_samples WHERE sample_time >= CAST(:from_utc_s AS TIMESTAMPSECOND)
), metric_previous AS (
    SELECT *, LAG(sample_value) OVER (
        PARTITION BY service, scenario, result, instance_id ORDER BY sample_time
    ) AS previous_value
    FROM metric_input
), metric_deltas AS (
    SELECT to_unixtime(date_bin(INTERVAL '30' SECOND, sample_time)) AS bucket_utc,
           service, scenario, result,
           CASE WHEN previous_value IS NULL THEN NULL
                WHEN sample_value < previous_value THEN sample_value
                ELSE sample_value - previous_value END AS delta
    FROM metric_previous WHERE sample_time >= CAST(:from_utc_s AS TIMESTAMPSECOND)
), metric_buckets AS (
    SELECT bucket_utc, service, scenario, COUNT(*) AS metric_samples,
           COUNT(delta) AS known_deltas, SUM(delta) AS known_requests,
           SUM(CASE WHEN result = 'error' THEN delta END) AS known_errors
    FROM metric_deltas GROUP BY bucket_utc, service, scenario
), checkout_ranked AS (
    SELECT timestamp AS span_time, service_name AS service, `span_attributes.scenario` AS scenario,
           trace_id, span_id, duration_nano,
           ROW_NUMBER() OVER (PARTITION BY trace_id ORDER BY timestamp, span_id) AS rn
    FROM demo_traces
    WHERE timestamp >= CAST(:from_utc_s AS TIMESTAMPSECOND)
      AND timestamp < CAST(:to_utc_s AS TIMESTAMPSECOND)
      AND service_name = 'gateway-service' AND span_name = 'checkout orchestration'
      AND `span_attributes.scenario` <> ''
      AND length(trace_id) = 32 AND length(span_id) = 16
      AND trace_id <> '00000000000000000000000000000000' AND span_id <> '0000000000000000'
), checkouts AS (
    SELECT to_unixtime(date_bin(INTERVAL '30' SECOND, span_time)) AS bucket_utc,
           trace_id, span_id, span_time, service, scenario, duration_nano
    FROM checkout_ranked WHERE rn = 1
), trace_buckets AS (
    SELECT bucket_utc, service, scenario, COUNT(*) AS checkout_spans,
           MAX(duration_nano) / 1000000.0 AS max_checkout_ms
    FROM checkouts GROUP BY bucket_utc, service, scenario
), terminal_ranked AS (
    SELECT timestamp AS log_time, service_name AS service, body,
           json_get_string(log_attributes, '$.scenario') AS scenario,
           ROW_NUMBER() OVER (PARTITION BY trace_id ORDER BY timestamp, span_id, body) AS rn
    FROM demo_logs
    WHERE timestamp >= CAST(:from_utc_s AS TIMESTAMPSECOND)
      AND timestamp < CAST(:to_utc_s AS TIMESTAMPSECOND)
      AND service_name = 'gateway-service' AND body IN ('checkout.completed', 'checkout.failed')
      AND json_get_string(log_attributes, '$.scenario') <> ''
      AND length(trace_id) = 32 AND length(span_id) = 16
      AND trace_id <> '00000000000000000000000000000000' AND span_id <> '0000000000000000'
), terminal AS (
    SELECT to_unixtime(date_bin(INTERVAL '30' SECOND, log_time)) AS bucket_utc,
           service, scenario, body
    FROM terminal_ranked WHERE rn = 1
), log_buckets AS (
    SELECT bucket_utc, service, scenario, COUNT(*) AS terminal_logs,
           SUM(CASE WHEN body = 'checkout.failed' THEN 1 ELSE 0 END) AS failed_logs
    FROM terminal GROUP BY bucket_utc, service, scenario
), bucket_keys AS (
    SELECT bucket_utc, service, scenario FROM metric_buckets
    UNION
    SELECT bucket_utc, service, scenario FROM trace_buckets
    UNION
    SELECT bucket_utc, service, scenario FROM log_buckets
), buckets AS (
    SELECT k.bucket_utc, k.service, k.scenario, m.metric_samples, m.known_deltas,
           m.known_requests, m.known_errors, t.checkout_spans, t.max_checkout_ms,
           l.terminal_logs, l.failed_logs
    FROM bucket_keys k
    LEFT JOIN metric_buckets m ON k.bucket_utc = m.bucket_utc AND k.service = m.service AND k.scenario = m.scenario
    LEFT JOIN trace_buckets t ON k.bucket_utc = t.bucket_utc AND k.service = t.service AND k.scenario = t.scenario
    LEFT JOIN log_buckets l ON k.bucket_utc = l.bucket_utc AND k.service = l.service AND k.scenario = l.scenario
)
-- @bucket-output
SELECT * FROM buckets ORDER BY bucket_utc DESC, service, scenario;
