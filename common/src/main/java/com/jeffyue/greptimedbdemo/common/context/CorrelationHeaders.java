package com.jeffyue.greptimedbdemo.common.context;

public final class CorrelationHeaders {

    public static final String REQUEST_ID = "X-Request-Id";
    public static final String TRACE_ID = "X-Trace-Id";
    public static final String DEMO_SCENARIO = "X-Demo-Scenario";
    public static final String FAILURE_MODE = "X-Failure-Mode";
    public static final String USER_ID = "X-User-Id";
    public static final String SERVICE_CALL_CHAIN = "X-Service-Call-Chain";

    private CorrelationHeaders() {
    }
}
