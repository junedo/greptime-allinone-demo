package com.jeffyue.greptimedbdemo.gateway.service;

import com.jeffyue.greptimedbdemo.common.context.RequestContextHolder;
import com.jeffyue.greptimedbdemo.common.context.RequestContextSnapshot;
import com.jeffyue.greptimedbdemo.common.model.CheckoutRequest;
import com.jeffyue.greptimedbdemo.common.model.CheckoutResponse;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationRequest;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeRequest;
import com.jeffyue.greptimedbdemo.gateway.client.InventoryServiceClient;
import com.jeffyue.greptimedbdemo.gateway.client.PaymentServiceClient;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Timer;
import io.micrometer.observation.Observation;
import io.micrometer.observation.ObservationRegistry;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.logs.Logger;
import io.opentelemetry.api.logs.Severity;
import io.opentelemetry.context.Context;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

import java.math.BigDecimal;
import java.time.Instant;

@Service
public class CheckoutOrchestrator {

    private static final org.slf4j.Logger log = LoggerFactory.getLogger(CheckoutOrchestrator.class);

    private final InventoryServiceClient inventoryServiceClient;
    private final PaymentServiceClient paymentServiceClient;
    private final MeterRegistry meterRegistry;
    private final ObservationRegistry observationRegistry;
    private final Logger eventLogger;

    public CheckoutOrchestrator(InventoryServiceClient inventoryServiceClient,
                                PaymentServiceClient paymentServiceClient,
                                MeterRegistry meterRegistry,
                                ObservationRegistry observationRegistry,
                                Logger eventLogger) {
        this.inventoryServiceClient = inventoryServiceClient;
        this.paymentServiceClient = paymentServiceClient;
        this.meterRegistry = meterRegistry;
        this.observationRegistry = observationRegistry;
        this.eventLogger = eventLogger;
    }

    public CheckoutResponse checkout(CheckoutRequest request) {
        var context = RequestContextHolder.get().orElseThrow();
        var scenario = request.scenario().toJson();
        var durationSample = Timer.start(meterRegistry);
        var observation = Observation.createNotStarted("demo.checkout", observationRegistry)
                .contextualName("checkout orchestration")
                .lowCardinalityKeyValue("service", "gateway-service")
                .lowCardinalityKeyValue("scenario", scenario)
                .highCardinalityKeyValue("order.id", request.orderId())
                .highCardinalityKeyValue("request.id", context.requestId());

        try {
            return observation.observe(() -> {
                CheckoutResponse response;
                try {
                    response = performCheckout(request, context, observation);
                } catch (RuntimeException ex) {
                    incrementRequestCounter(scenario, "error");
                    emitEvent("checkout.failed", scenario, Severity.WARN);
                    log.warn("Checkout request failed, orderId={}, scenario={}, error={}", request.orderId(), scenario, ex.getMessage());
                    throw ex;
                }
                incrementRequestCounter(scenario, "success");
                emitEvent("checkout.completed", scenario, Severity.INFO);
                log.info("Checkout request completed, orderId={}, reservationId={}, paymentId={}",
                        request.orderId(), response.reservationId(), response.paymentId());
                return response;
            });
        } finally {
            durationSample.stop(checkoutTimer(scenario));
        }
    }

    private CheckoutResponse performCheckout(CheckoutRequest request, RequestContextSnapshot context, Observation observation) {
        log.info("Processing checkout request, orderId={}, scenario={}", request.orderId(), request.scenario());
        observation.event(Observation.Event.of("inventory.reserve.start"));
        var inventoryResponse = inventoryServiceClient.reserve(new InventoryReservationRequest(
                context.requestId(),
                request.orderId(),
                request.productId(),
                request.quantity(),
                request.scenario(),
                request.userId()
        ));

        observation.event(Observation.Event.of("payment.charge.start"));
        var paymentResponse = paymentServiceClient.charge(new PaymentChargeRequest(
                context.requestId(),
                request.orderId(),
                request.productId(),
                request.quantity(),
                request.unitPrice().multiply(BigDecimal.valueOf(request.quantity())),
                request.currency(),
                request.scenario(),
                request.userId()
        ));

        var callChain = context.serviceCallChain() + "->gateway-service->inventory-service->payment-service";
        return new CheckoutResponse(
                true,
                context.requestId(),
                request.orderId(),
                request.scenario(),
                inventoryResponse.reservationId(),
                paymentResponse.paymentId(),
                inventoryResponse.status(),
                paymentResponse.status(),
                callChain,
                Instant.now()
        );
    }

    private void emitEvent(String body, String scenario, Severity severity) {
        eventLogger.logRecordBuilder()
                .setTimestamp(Instant.now())
                .setContext(Context.current())
                .setSeverity(severity)
                .setBody(body)
                .setAttribute(AttributeKey.stringKey("scenario"), scenario)
                .emit();
    }

    private void incrementRequestCounter(String scenario, String result) {
        Counter.builder("demo.checkout.requests")
                .description("Total gateway checkout requests")
                .tag("scenario", scenario)
                .tag("result", result)
                .register(meterRegistry)
                .increment();
    }

    private Timer checkoutTimer(String scenario) {
        return Timer.builder("demo.checkout.duration")
                .description("Gateway checkout request duration")
                .publishPercentileHistogram()
                .tag("scenario", scenario)
                .register(meterRegistry);
    }
}
