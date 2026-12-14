-- Render :trace_id as a quoted trace ID and the bounds as epoch seconds (UTC, [from, to)).
-- Keep spans without logs; only show logs with both IDs matching the emitting span.
WITH spans AS (
    SELECT DISTINCT trace_id, span_id, parent_span_id, service_name, span_name,
           timestamp AS span_time_utc, duration_nano
    FROM demo_traces
    WHERE trace_id = :trace_id
      AND trace_id <> '00000000000000000000000000000000'
      AND length(trace_id) = 32
      AND length(span_id) = 16 AND span_id <> '0000000000000000'
      AND timestamp >= CAST(:from_utc_s AS TIMESTAMPSECOND)
      AND timestamp < CAST(:to_utc_s AS TIMESTAMPSECOND)
), logs AS (
    SELECT trace_id, span_id, service_name, timestamp AS log_time_utc, body,
           json_get_string(log_attributes, '$.scenario') AS log_scenario
    FROM demo_logs
    WHERE trace_id = :trace_id
      AND length(trace_id) = 32 AND length(span_id) = 16
      AND trace_id <> '00000000000000000000000000000000'
      AND span_id <> '0000000000000000'
      AND timestamp >= CAST(:from_utc_s AS TIMESTAMPSECOND)
      AND timestamp < CAST(:to_utc_s AS TIMESTAMPSECOND)
)
SELECT s.trace_id, s.span_id, s.parent_span_id, s.service_name, s.span_name,
       s.span_time_utc, s.duration_nano, l.log_time_utc, l.service_name AS log_service,
       l.body AS log_body, l.log_scenario
FROM spans s LEFT JOIN logs l ON s.trace_id = l.trace_id AND s.span_id = l.span_id
ORDER BY s.span_time_utc, s.span_id, l.log_time_utc;
