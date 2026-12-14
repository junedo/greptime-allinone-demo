package com.jeffyue.greptimedbdemo.gateway;

import com.jeffyue.greptimedbdemo.common.context.RequestContextHolder;
import com.jeffyue.greptimedbdemo.common.context.RequestContextSnapshot;
import com.jeffyue.greptimedbdemo.common.model.CheckoutRequest;
import com.jeffyue.greptimedbdemo.common.model.DemoScenario;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationRequest;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationResponse;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeRequest;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeResponse;
import com.jeffyue.greptimedbdemo.gateway.client.InventoryServiceClient;
import com.jeffyue.greptimedbdemo.gateway.client.PaymentServiceClient;
import com.jeffyue.greptimedbdemo.gateway.service.CheckoutOrchestrator;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import io.micrometer.observation.ObservationRegistry;
import io.opentelemetry.api.logs.LoggerProvider;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.time.Instant;

import static org.assertj.core.api.Assertions.assertThat;

class CheckoutOrchestratorTest {

    @AfterEach
    void tearDown() {
        RequestContextHolder.clear();
    }

    @Test
    void shouldAggregateInventoryAndPaymentResponses() {
        var clientObservationRegistry = ObservationRegistry.create();
        var inventoryClient = new InventoryServiceClient(null, clientObservationRegistry) {
            @Override
            public InventoryReservationResponse reserve(InventoryReservationRequest request) {
                return new InventoryReservationResponse(
                        request.requestId(), "inv-" + request.orderId(), request.productId(), request.quantity(), 98,
                        "RESERVED", request.scenario(), Instant.now()
                );
            }
        };
        var paymentClient = new PaymentServiceClient(null, clientObservationRegistry) {
            @Override
            public PaymentChargeResponse charge(PaymentChargeRequest request) {
                return new PaymentChargeResponse(
                        request.requestId(), "pay-" + request.orderId(), request.orderId(), request.totalAmount(), request.currency(),
                        "CHARGED", request.scenario(), Instant.now()
                );
            }
        };
        var meterRegistry = new SimpleMeterRegistry();
        var observationRegistry = ObservationRegistry.create();
        var orchestrator = new CheckoutOrchestrator(inventoryClient, paymentClient, meterRegistry, observationRegistry,
                LoggerProvider.noop().get("test"));

        RequestContextHolder.set(new RequestContextSnapshot("req-1", "normal", "none", "demo-user", "incoming"));

        var response = orchestrator.checkout(new CheckoutRequest(
                "order-1", "product-1", 2, BigDecimal.valueOf(99.9), "CNY", DemoScenario.NORMAL, "demo-user"
        ));

        assertThat(response.success()).isTrue();
        assertThat(response.reservationId()).isEqualTo("inv-order-1");
        assertThat(response.paymentId()).isEqualTo("pay-order-1");
        assertThat(response.callChain()).isEqualTo("incoming->gateway-service->inventory-service->payment-service");
        assertThat(meterRegistry.get("demo.checkout.requests").tag("scenario", "normal").tag("result", "success").counter().count())
                .isEqualTo(1.0d);
        assertThat(meterRegistry.get("demo.checkout.duration").tag("scenario", "normal").timer().count())
                .isEqualTo(1L);
    }
}
