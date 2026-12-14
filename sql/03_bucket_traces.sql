-- Appended after the shared CTEs in 02_three_signals.sql by demo_queries.py.
-- Match the exact clicked bucket + service + scenario, then use 01_trace_logs.sql for the trace.
SELECT c.bucket_utc, c.service, c.scenario, c.trace_id, c.span_id, c.span_time,
       c.duration_nano / 1000000.0 AS checkout_ms
FROM checkouts c
JOIN buckets b ON c.bucket_utc = b.bucket_utc AND c.service = b.service AND c.scenario = b.scenario
WHERE b.bucket_utc = TRY_CAST(:bucket_utc_s AS BIGINT)
  AND b.service = :service AND b.scenario = :scenario
ORDER BY c.span_time, c.trace_id;
