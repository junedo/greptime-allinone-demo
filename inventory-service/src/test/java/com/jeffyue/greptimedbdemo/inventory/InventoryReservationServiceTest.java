package com.jeffyue.greptimedbdemo.inventory;

import com.jeffyue.greptimedbdemo.common.exception.DemoScenarioException;
import com.jeffyue.greptimedbdemo.common.model.DemoScenario;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationRequest;
import com.jeffyue.greptimedbdemo.inventory.service.InventoryReservationService;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import io.micrometer.observation.ObservationRegistry;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class InventoryReservationServiceTest {

    private final SimpleMeterRegistry meterRegistry = new SimpleMeterRegistry();
    private final InventoryReservationService service = new InventoryReservationService(meterRegistry, ObservationRegistry.create());

    @Test
    void shouldReserveInventoryInNormalScenario() {
        var response = service.reserve(new InventoryReservationRequest(
                "req-1", "order-1", "product-1", 2, DemoScenario.NORMAL, "demo-user"
        ));

        assertThat(response.status()).isEqualTo("RESERVED");
        assertThat(response.remainingStock()).isEqualTo(98);
        assertThat(meterRegistry.get("demo.inventory.requests").tag("scenario", "normal").tag("result", "success").counter().count())
                .isEqualTo(1.0d);
        assertThat(meterRegistry.get("demo.inventory.duration").tag("scenario", "normal").timer().count())
                .isEqualTo(1L);
        assertThat(meterRegistry.get("demo.inventory.remaining.stock").tag("product", "product-1").gauge().value())
                .isEqualTo(98.0d);
    }

    @Test
    void shouldFailWhenScenarioRequestsInventoryFailure() {
        assertThatThrownBy(() -> service.reserve(new InventoryReservationRequest(
                "req-2", "order-2", "product-2", 1, DemoScenario.INVENTORY_FAIL, "demo-user"
        )))
                .isInstanceOf(DemoScenarioException.class)
                .hasMessageContaining("The demo scenario triggered an inventory service failure");

        assertThat(meterRegistry.get("demo.inventory.requests").tag("scenario", "inventory_fail").tag("result", "error").counter().count())
                .isEqualTo(1.0d);
    }
}
