package com.jeffyue.greptimedbdemo.common.web;

import com.jeffyue.greptimedbdemo.common.context.CorrelationHeaders;
import com.jeffyue.greptimedbdemo.common.context.RequestContextHolder;
import org.springframework.http.HttpRequest;
import org.springframework.http.client.ClientHttpRequestExecution;
import org.springframework.http.client.ClientHttpRequestInterceptor;
import org.springframework.http.client.ClientHttpResponse;

import java.io.IOException;

public class DownstreamRequestInterceptor implements ClientHttpRequestInterceptor {

    private final String currentService;

    public DownstreamRequestInterceptor(String currentService) {
        this.currentService = currentService;
    }

    @Override
    public ClientHttpResponse intercept(HttpRequest request,
                                        byte[] body,
                                        ClientHttpRequestExecution execution) throws IOException {
        RequestContextHolder.get().ifPresent(snapshot -> {
            request.getHeaders().set(CorrelationHeaders.REQUEST_ID, snapshot.requestId());
            request.getHeaders().set(CorrelationHeaders.DEMO_SCENARIO, snapshot.scenario());
            request.getHeaders().set(CorrelationHeaders.FAILURE_MODE, snapshot.failureMode());
            request.getHeaders().set(CorrelationHeaders.USER_ID, snapshot.userId());
            request.getHeaders().set(CorrelationHeaders.SERVICE_CALL_CHAIN, appendService(snapshot.serviceCallChain()));
        });

        // Trace propagation is handled by Boot's observed RestClient.
        return execution.execute(request, body);
    }

    private String appendService(String existing) {
        if (existing == null || existing.isBlank()) {
            return currentService;
        }
        return existing + "->" + currentService;
    }
}
