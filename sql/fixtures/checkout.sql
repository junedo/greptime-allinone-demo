-- SQLite fixture; timestamps are synthetic UTC epoch seconds (not live Greptime schemas).
CREATE TABLE demo_traces (
    timestamp INTEGER, trace_id TEXT, span_id TEXT, parent_span_id TEXT,
    service_name TEXT, span_name TEXT, duration_nano INTEGER, `span_attributes.scenario` TEXT
);
CREATE TABLE demo_logs (
    timestamp INTEGER, trace_id TEXT, span_id TEXT, service_name TEXT, body TEXT, log_attributes TEXT
);
CREATE TABLE demo_checkout_requests_total (
    greptime_timestamp INTEGER, service TEXT, scenario TEXT, result TEXT, instance_id TEXT, greptime_value REAL
);

INSERT INTO demo_traces VALUES
    (30, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '1111111111111111', NULL, 'gateway-service', 'checkout orchestration', 10000000, 'payment_fail'),
    (30, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '1111111111111111', NULL, 'gateway-service', 'checkout orchestration', 10000000, 'payment_fail'),
    (31, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '2222222222222222', '1111111111111111', 'payment-service', 'payment charge', 5000000, 'payment_fail'),
    (32, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '3333333333333333', '1111111111111111', 'inventory-service', 'inventory reservation', 4000000, 'payment_fail'),
    (59, 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', '2222222222222222', NULL, 'gateway-service', 'checkout orchestration', 1400000000, 'payment_fail'),
    (60, 'cccccccccccccccccccccccccccccccc', '3333333333333333', NULL, 'gateway-service', 'checkout orchestration', 10000000, 'payment_fail'),
    (60, 'dddddddddddddddddddddddddddddddd', '4444444444444444', NULL, 'gateway-service', 'checkout orchestration', 10000000, 'normal'),
    (34, 'eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee', '5555555555555555', NULL, 'other-service', 'checkout orchestration', 10000000, 'payment_fail'),
    (35, 'ffffffffffffffffffffffffffffffff', '6666666666666666', NULL, 'gateway-service', 'not checkout', 10000000, 'payment_fail'),
    (90, '99999999999999999999999999999999', '9999999999999999', NULL, 'gateway-service', 'checkout orchestration', 10000000, 'payment_fail');

INSERT INTO demo_logs VALUES
    (30, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '1111111111111111', 'gateway-service', 'checkout.failed', '{"scenario":"payment_fail"}'),
    (31, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '1111111111111111', 'gateway-service', 'checkout.failed', '{"scenario":"payment_fail"}'),
    (31, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '2222222222222222', 'payment-service', 'payment.attempt.failed', '{"scenario":"payment_fail"}'),
    (32, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '9999999999999999', 'payment-service', 'wrong span', '{"scenario":"payment_fail"}'),
    (32, 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', '2222222222222222', 'payment-service', 'wrong trace', '{"scenario":"payment_fail"}'),
    (32, '', '2222222222222222', 'payment-service', 'no context', '{}'),
    (32, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '', 'gateway-service', 'checkout.failed', '{"scenario":"payment_fail"}'),
    (60, 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', '2222222222222222', 'gateway-service', 'checkout.failed', '{"scenario":"payment_fail"}'),
    (61, 'cccccccccccccccccccccccccccccccc', '3333333333333333', 'gateway-service', 'checkout.failed', '{"scenario":"payment_fail"}'),
    (33, 'eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee', '5555555555555555', 'other-service', 'checkout.failed', '{"scenario":"payment_fail"}'),
    (65, 'ffffffffffffffffffffffffffffffff', '6666666666666666', 'gateway-service', 'checkout.completed', '{"scenario":"log_only"}'),
    (70, '00000000000000000000000000000000', '2222222222222222', 'gateway-service', 'checkout.failed', '{"scenario":"payment_fail"}'),
    (90, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '2222222222222222', 'payment-service', 'out of window', '{}');

INSERT INTO demo_checkout_requests_total VALUES
    (0,  'gateway-service', 'payment_fail', 'error', 'a', 4),
    (29, 'gateway-service', 'payment_fail', 'error', 'a', 10),
    (29, 'gateway-service', 'payment_fail', 'error', 'b', 100),
    (30, 'gateway-service', 'payment_fail', 'error', 'a', 13),
    (32, 'gateway-service', 'payment_fail', 'error', 'b', 1),
    (33, 'gateway-service', 'payment_fail', 'error', 'c', 7),
    (45, 'gateway-service', 'payment_fail', 'error', 'b', 1),
    (60, 'gateway-service', 'payment_fail', 'error', 'a', 13),
    (66, 'gateway-service', 'payment_fail', 'error', 'c', 7),
    (90, 'gateway-service', 'payment_fail', 'error', 'a', 99),
    (34, 'other-service', 'payment_fail', 'error', 'o', 300),
    (34, 'gateway-service', 'payment_fail', 'error', '', 300),
    (34, 'gateway-service', 'payment_fail', 'error', 'b', NULL),
    (28, 'gateway-service', 'payment_fail', 'success', 'b', 20),
    (55, 'gateway-service', 'payment_fail', 'success', 'b', 22),
    (32, 'gateway-service', 'first_sample', 'success', 'a', 5),
    (38, 'gateway-service', 'payment_fail', 'unexpected_result', 'b', 999);
