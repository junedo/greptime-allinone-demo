package com.jeffyue.greptimedbdemo.payment.service;

import com.jeffyue.greptimedbdemo.common.exception.DemoScenarioException;
import com.jeffyue.greptimedbdemo.common.model.DemoScenario;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeRequest;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeResponse;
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

import java.time.Instant;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ThreadLocalRandom;

@Service
public class PaymentChargeService {

    private static final org.slf4j.Logger log = LoggerFactory.getLogger(PaymentChargeService.class);

    private final Set<String> retriedOrders = ConcurrentHashMap.newKeySet();
    private final MeterRegistry meterRegistry;
    private final ObservationRegistry observationRegistry;
    private final Logger eventLogger;

    public PaymentChargeService(MeterRegistry meterRegistry, ObservationRegistry observationRegistry,
                                Logger eventLogger) {
        this.meterRegistry = meterRegistry;
        this.observationRegistry = observationRegistry;
        this.eventLogger = eventLogger;
    }

    public PaymentChargeResponse charge(PaymentChargeRequest request) {
        var scenario = request.scenario().toJson();
        var durationSample = Timer.start(meterRegistry);
        var observation = Observation.createNotStarted("demo.payment.charge", observationRegistry)
                .contextualName("payment charge")
                .lowCardinalityKeyValue("service", "payment-service")
                .lowCardinalityKeyValue("scenario", scenario)
                .highCardinalityKeyValue("order.id", request.orderId())
                .highCardinalityKeyValue("request.id", request.requestId());

        try {
            return observation.observe(() -> {
                try {
                    simulate(request, observation);
                } catch (RuntimeException ex) {
                    incrementRequestCounter(scenario, "error");
                    emitEvent("payment.attempt.failed", scenario, Severity.WARN);
                    log.warn("Payment charge failed, orderId={}, scenario={}, error={}", request.orderId(), scenario, ex.getMessage());
                    throw ex;
                }
                var paymentId = "pay-" + request.orderId();
                incrementRequestCounter(scenario, "success");
                emitEvent("payment.attempt.completed", scenario, Severity.INFO);
                log.info("Payment charged, paymentId={}, amount={}, currency={}", paymentId, request.totalAmount(), request.currency());
                return new PaymentChargeResponse(
                        request.requestId(),
                        paymentId,
                        request.orderId(),
                        request.totalAmount(),
                        request.currency(),
                        "CHARGED",
                        request.scenario(),
                        Instant.now()
                );
            });
        } finally {
            durationSample.stop(chargeTimer(scenario));
        }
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

    private void simulate(PaymentChargeRequest request, Observation observation) {
        DemoScenario scenario = request.scenario();
        switch (scenario) {
            case SLOW_PAYMENT -> {
                observation.event(Observation.Event.of("payment.delay.injected"));
                sleep(1400);
            }
            case PAYMENT_FAIL -> {
                observation.event(Observation.Event.of("payment.failure.injected"));
                throw new DemoScenarioException("payment_failure", "The demo scenario triggered a payment service failure");
            }
            case PAYMENT_RETRY -> {
                if (retriedOrders.add(request.orderId())) {
                    observation.event(Observation.Event.of("payment.retry.triggered"));
                    throw new DemoScenarioException("payment_retry_once", "The first payment attempt failed; retry required");
                }
            }
            case RANDOM_FAILURE -> {
                if (ThreadLocalRandom.current().nextInt(10) < 3) {
                    observation.event(Observation.Event.of("payment.random.failure"));
                    throw new DemoScenarioException("payment_random_failure", "Random payment service failure");
                }
            }
            default -> {
            }
        }
    }

    private void incrementRequestCounter(String scenario, String result) {
        Counter.builder("demo.payment.requests")
                .description("Total payment charge requests")
                .tag("scenario", scenario)
                .tag("result", result)
                .register(meterRegistry)
                .increment();
    }

    private Timer chargeTimer(String scenario) {
        return Timer.builder("demo.payment.duration")
                .description("Payment charge request duration")
                .publishPercentileHistogram()
                .tag("scenario", scenario)
                .register(meterRegistry);
    }

    private void sleep(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
            throw new DemoScenarioException("payment_interrupted", "Simulated payment service delay interrupted");
        }
    }
}
