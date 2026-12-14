package com.jeffyue.greptimedbdemo.gateway.client;

import com.jeffyue.greptimedbdemo.common.exception.DemoScenarioException;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeRequest;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeResponse;
import io.micrometer.observation.Observation;
import io.micrometer.observation.ObservationRegistry;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.MediaType;
import org.springframework.retry.annotation.Backoff;
import org.springframework.retry.annotation.Recover;
import org.springframework.retry.annotation.Retryable;
import org.springframework.stereotype.Component;
import org.springframework.web.client.HttpServerErrorException;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestClient;

@Component
public class PaymentServiceClient {

    private static final Logger log = LoggerFactory.getLogger(PaymentServiceClient.class);

    private final RestClient restClient;
    private final ObservationRegistry observationRegistry;

    public PaymentServiceClient(@Qualifier("paymentRestClient") RestClient restClient,
                                ObservationRegistry observationRegistry) {
        this.restClient = restClient;
        this.observationRegistry = observationRegistry;
    }

    @Retryable(
            retryFor = {HttpServerErrorException.BadGateway.class, ResourceAccessException.class},
            maxAttempts = 3,
            backoff = @Backoff(delay = 300, multiplier = 2.0)
    )
    public PaymentChargeResponse charge(PaymentChargeRequest request) {
        var observation = Observation.createNotStarted("demo.downstream.payment", observationRegistry)
                .contextualName("payment http call")
                .lowCardinalityKeyValue("peer.service", "payment-service")
                .lowCardinalityKeyValue("http.method", "POST")
                .highCardinalityKeyValue("http.route", "/api/payment/charge")
                .highCardinalityKeyValue("order.id", request.orderId())
                .highCardinalityKeyValue("request.id", request.requestId());

        return observation.observe(() -> {
            observation.event(Observation.Event.of("payment.http.request"));
            var response = restClient.post()
                    .uri("/api/payment/charge")
                    .contentType(MediaType.APPLICATION_JSON)
                    .body(request)
                    .retrieve()
                    .body(PaymentChargeResponse.class);
            observation.event(Observation.Event.of("payment.http.response"));
            return response;
        });
    }

    @Recover
    public PaymentChargeResponse recover(HttpServerErrorException.BadGateway ex, PaymentChargeRequest request) {
        log.warn("Payment service retries exhausted, orderId={}, error={}", request.orderId(), ex.getMessage());
        throw new DemoScenarioException(
                "payment_bad_gateway", "Payment service retries exhausted", ex);
    }

    @Recover
    public PaymentChargeResponse recover(ResourceAccessException ex, PaymentChargeRequest request) {
        log.warn("Could not reach the payment service after all retries, orderId={}, error={}", request.orderId(), ex.getMessage());
        throw ex;
    }
}
