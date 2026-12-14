package com.jeffyue.greptimedbdemo.inventory.service;

import com.jeffyue.greptimedbdemo.common.exception.DemoScenarioException;
import com.jeffyue.greptimedbdemo.common.model.DemoScenario;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationRequest;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationResponse;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Tags;
import io.micrometer.core.instrument.Timer;
import io.micrometer.observation.Observation;
import io.micrometer.observation.ObservationRegistry;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

import java.time.Instant;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ThreadLocalRandom;

@Service
public class InventoryReservationService {

    private static final Logger log = LoggerFactory.getLogger(InventoryReservationService.class);

    private final Map<String, Integer> stock = new ConcurrentHashMap<>();
    private final MeterRegistry meterRegistry;
    private final ObservationRegistry observationRegistry;

    public InventoryReservationService(MeterRegistry meterRegistry, ObservationRegistry observationRegistry) {
        this.meterRegistry = meterRegistry;
        this.observationRegistry = observationRegistry;
    }

    public InventoryReservationResponse reserve(InventoryReservationRequest request) {
        stock.putIfAbsent(request.productId(), 100);
        meterRegistry.gauge("demo.inventory.remaining.stock", Tags.of("product", request.productId()), stock,
                current -> current.getOrDefault(request.productId(), 0));

        var scenario = request.scenario().toJson();
        var durationSample = Timer.start(meterRegistry);
        var observation = Observation.createNotStarted("demo.inventory.reserve", observationRegistry)
                .contextualName("inventory reservation")
                .lowCardinalityKeyValue("service", "inventory-service")
                .lowCardinalityKeyValue("scenario", scenario)
                .highCardinalityKeyValue("product.id", request.productId())
                .highCardinalityKeyValue("order.id", request.orderId());

        try {
            return observation.observe(() -> {
                simulate(request.scenario(), observation);

                var currentStock = stock.getOrDefault(request.productId(), 0);
                if (currentStock < request.quantity()) {
                    throw new DemoScenarioException("inventory_insufficient", "Insufficient stock to complete the reservation");
                }

                var remaining = currentStock - request.quantity();
                stock.put(request.productId(), remaining);
                var reservationId = "inv-" + request.orderId();
                incrementRequestCounter(scenario, "success");
                log.info("Inventory reserved, reservationId={}, remainingStock={}, productId={}", reservationId, remaining, request.productId());

                return new InventoryReservationResponse(
                        request.requestId(),
                        reservationId,
                        request.productId(),
                        request.quantity(),
                        remaining,
                        "RESERVED",
                        request.scenario(),
                        Instant.now()
                );
            });
        } catch (RuntimeException ex) {
            incrementRequestCounter(scenario, "error");
            log.warn("Inventory reservation failed, orderId={}, productId={}, scenario={}, error={}",
                    request.orderId(), request.productId(), scenario, ex.getMessage());
            throw ex;
        } finally {
            durationSample.stop(reservationTimer(scenario));
        }
    }

    private void simulate(DemoScenario scenario, Observation observation) {
        switch (scenario) {
            case SLOW_INVENTORY -> {
                observation.event(Observation.Event.of("inventory.delay.injected"));
                sleep(1200);
            }
            case INVENTORY_FAIL -> {
                observation.event(Observation.Event.of("inventory.failure.injected"));
                throw new DemoScenarioException("inventory_failure", "The demo scenario triggered an inventory service failure");
            }
            case RANDOM_FAILURE -> {
                if (ThreadLocalRandom.current().nextBoolean()) {
                    observation.event(Observation.Event.of("inventory.random.failure"));
                    throw new DemoScenarioException("inventory_random_failure", "Random inventory service failure");
                }
            }
            default -> {
            }
        }
    }

    private void incrementRequestCounter(String scenario, String result) {
        Counter.builder("demo.inventory.requests")
                .description("Total inventory reservation requests")
                .tag("scenario", scenario)
                .tag("result", result)
                .register(meterRegistry)
                .increment();
    }

    private Timer reservationTimer(String scenario) {
        return Timer.builder("demo.inventory.duration")
                .description("Inventory reservation request duration")
                .publishPercentileHistogram()
                .tag("scenario", scenario)
                .register(meterRegistry);
    }

    private void sleep(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
            throw new DemoScenarioException("inventory_interrupted", "Simulated inventory service delay interrupted");
        }
    }
}
