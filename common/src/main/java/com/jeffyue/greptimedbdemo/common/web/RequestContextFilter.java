package com.jeffyue.greptimedbdemo.common.web;

import com.jeffyue.greptimedbdemo.common.context.CorrelationHeaders;
import com.jeffyue.greptimedbdemo.common.context.RequestContextHolder;
import com.jeffyue.greptimedbdemo.common.context.RequestContextSnapshot;
import io.opentelemetry.api.trace.Span;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.util.StringUtils;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.util.UUID;

public class RequestContextFilter extends OncePerRequestFilter {

    private static final Logger log = LoggerFactory.getLogger(RequestContextFilter.class);

    @Override
    protected void doFilterInternal(HttpServletRequest request,
                                    HttpServletResponse response,
                                    FilterChain filterChain) throws ServletException, IOException {
        var requestId = resolveOrCreate(request.getHeader(CorrelationHeaders.REQUEST_ID));
        var scenario = defaultIfBlank(request.getHeader(CorrelationHeaders.DEMO_SCENARIO), "normal");
        var failureMode = defaultIfBlank(request.getHeader(CorrelationHeaders.FAILURE_MODE), "none");
        var userId = defaultIfBlank(request.getHeader(CorrelationHeaders.USER_ID), "demo-user");
        var callChain = defaultIfBlank(request.getHeader(CorrelationHeaders.SERVICE_CALL_CHAIN), "incoming");
        var startNanos = System.nanoTime();

        var snapshot = new RequestContextSnapshot(requestId, scenario, failureMode, userId, callChain);
        RequestContextHolder.set(snapshot);
        MDC.put("request_id", requestId);
        MDC.put("demo_scenario", scenario);
        MDC.put("failure_mode", failureMode);
        MDC.put("user_id", userId);
        MDC.put("service_call_chain", callChain);
        var spanContext = Span.current().getSpanContext();
        if (spanContext.isValid()) {
            response.setHeader(CorrelationHeaders.TRACE_ID, spanContext.getTraceId());
        }
        response.setHeader(CorrelationHeaders.REQUEST_ID, requestId);
        response.setHeader(CorrelationHeaders.DEMO_SCENARIO, scenario);
        response.setHeader(CorrelationHeaders.FAILURE_MODE, failureMode);
        response.setHeader(CorrelationHeaders.USER_ID, userId);
        response.setHeader(CorrelationHeaders.SERVICE_CALL_CHAIN, callChain);

        try {
            filterChain.doFilter(request, response);
        } finally {
            var durationMs = (System.nanoTime() - startNanos) / 1_000_000;
            log.info("Request completed, method={}, path={}, status={}, duration_ms={}",
                    request.getMethod(), request.getRequestURI(), response.getStatus(), durationMs);
            RequestContextHolder.clear();
            MDC.remove("request_id");
            MDC.remove("demo_scenario");
            MDC.remove("failure_mode");
            MDC.remove("user_id");
            MDC.remove("service_call_chain");
        }
    }

    private String resolveOrCreate(String requestId) {
        return StringUtils.hasText(requestId) ? requestId : UUID.randomUUID().toString();
    }

    private String defaultIfBlank(String value, String fallback) {
        return StringUtils.hasText(value) ? value : fallback;
    }
}
