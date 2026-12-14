package com.jeffyue.greptimedbdemo.payment;

import com.jeffyue.greptimedbdemo.common.exception.DemoScenarioException;
import com.jeffyue.greptimedbdemo.common.model.DemoScenario;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeRequest;
import com.jeffyue.greptimedbdemo.payment.service.PaymentChargeService;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import io.micrometer.observation.ObservationRegistry;
import io.micrometer.tracing.handler.DefaultTracingObservationHandler;
import io.micrometer.tracing.otel.bridge.OtelCurrentTraceContext;
import io.micrometer.tracing.otel.bridge.OtelTracer;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.logs.LoggerProvider;
import io.opentelemetry.sdk.logs.SdkLoggerProvider;
import io.opentelemetry.sdk.logs.data.LogRecordData;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.util.ArrayList;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class PaymentChargeServiceTest {

    private final SimpleMeterRegistry meterRegistry = new SimpleMeterRegistry();
    private final PaymentChargeService service = new PaymentChargeService(meterRegistry, ObservationRegistry.create(),
            LoggerProvider.noop().get("test"));

    @Test
    void shouldChargePaymentInNormalScenario() {
        var response = service.charge(request("order-1", DemoScenario.NORMAL));
        assertThat(response.status()).isEqualTo("CHARGED");
        assertThat(meterRegistry.get("demo.payment.requests").tag("scenario", "normal").tag("result", "success").counter().count())
                .isEqualTo(1.0d);
        assertThat(meterRegistry.get("demo.payment.duration").tag("scenario", "normal").timer().count())
                .isEqualTo(1L);
    }

    @Test
    void shouldFailWhenScenarioRequestsPaymentFailure() {
        assertThatThrownBy(() -> service.charge(request("order-2", DemoScenario.PAYMENT_FAIL)))
                .isInstanceOf(DemoScenarioException.class)
                .hasMessageContaining("The demo scenario triggered a payment service failure");

        assertThat(meterRegistry.get("demo.payment.requests").tag("scenario", "payment_fail").tag("result", "error").counter().count())
                .isEqualTo(1.0d);
    }

    @Test
    void shouldSucceedOnSecondAttemptWhenScenarioRequestsRetry() {
        assertThatThrownBy(() -> service.charge(request("order-3", DemoScenario.PAYMENT_RETRY)))
                .isInstanceOf(DemoScenarioException.class)
                .hasMessageContaining("The first payment attempt failed");

        var response = service.charge(request("order-3", DemoScenario.PAYMENT_RETRY));
        assertThat(response.status()).isEqualTo("CHARGED");
        assertThat(meterRegistry.get("demo.payment.requests").tag("scenario", "payment_retry").tag("result", "error").counter().count())
                .isEqualTo(1.0d);
        assertThat(meterRegistry.get("demo.payment.requests").tag("scenario", "payment_retry").tag("result", "success").counter().count())
                .isEqualTo(1.0d);
    }

    @Test
    void retryEmitsEachAttemptWithinItsOwnPaymentSpan() {
        var logs = new ArrayList<LogRecordData>();
        try (var loggerProvider = SdkLoggerProvider.builder()
                     .addLogRecordProcessor((context, record) -> logs.add(record.toLogRecordData())).build();
             var tracerProvider = SdkTracerProvider.builder().build()) {
            var sdkTracer = tracerProvider.get("test");
            var tracer = new OtelTracer(sdkTracer, new OtelCurrentTraceContext(), event -> {});
            var registry = ObservationRegistry.create();
            registry.observationConfig().observationHandler(new DefaultTracingObservationHandler(tracer));
            var payment = new PaymentChargeService(meterRegistry, registry, loggerProvider.get("test"));
            var request = request("order-with-retry", DemoScenario.PAYMENT_RETRY);
            var parent = sdkTracer.spanBuilder("incoming payment request").startSpan();
            try (var scope = parent.makeCurrent()) {
                assertThatThrownBy(() -> payment.charge(request)).isInstanceOf(DemoScenarioException.class);
                assertThat(payment.charge(request).status()).isEqualTo("CHARGED");
            } finally {
                parent.end();
            }

            assertThat(logs).extracting(log -> log.getBody().asString())
                    .containsExactly("payment.attempt.failed", "payment.attempt.completed");
            assertThat(logs).allSatisfy(log -> {
                assertThat(log.getSpanContext().getTraceId()).isEqualTo(parent.getSpanContext().getTraceId());
                assertThat(log.getSpanContext().getSpanId()).isNotEqualTo(parent.getSpanContext().getSpanId());
                assertThat(log.getAttributes().get(AttributeKey.stringKey("scenario"))).isEqualTo("payment_retry");
            });
            assertThat(logs).extracting(log -> log.getSpanContext().getSpanId()).doesNotHaveDuplicates();
            assertThat(logs.getFirst().getTimestampEpochNanos()).isLessThan(logs.getLast().getTimestampEpochNanos());
        }
    }

    private PaymentChargeRequest request(String orderId, DemoScenario scenario) {
        return new PaymentChargeRequest("req-1", orderId, "product-1", 2, BigDecimal.valueOf(199.8), "CNY", scenario, "demo-user");
    }
}
