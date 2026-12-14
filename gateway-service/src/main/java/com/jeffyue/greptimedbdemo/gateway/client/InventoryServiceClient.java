package com.jeffyue.greptimedbdemo.gateway.client;

import com.jeffyue.greptimedbdemo.common.exception.DemoScenarioException;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationRequest;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationResponse;
import io.micrometer.observation.Observation;
import io.micrometer.observation.ObservationRegistry;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class InventoryServiceClient {

    private final RestClient restClient;
    private final ObservationRegistry observationRegistry;

    public InventoryServiceClient(@Qualifier("inventoryRestClient") RestClient restClient,
                                  ObservationRegistry observationRegistry) {
        this.restClient = restClient;
        this.observationRegistry = observationRegistry;
    }

    public InventoryReservationResponse reserve(InventoryReservationRequest request) {
        var observation = Observation.createNotStarted("demo.downstream.inventory", observationRegistry)
                .contextualName("inventory http call")
                .lowCardinalityKeyValue("peer.service", "inventory-service")
                .lowCardinalityKeyValue("http.method", "POST")
                .highCardinalityKeyValue("http.route", "/api/inventory/reserve")
                .highCardinalityKeyValue("order.id", request.orderId())
                .highCardinalityKeyValue("product.id", request.productId());

        return observation.observe(() -> {
            observation.event(Observation.Event.of("inventory.http.request"));
            var response = restClient.post()
                    .uri("/api/inventory/reserve")
                    .contentType(MediaType.APPLICATION_JSON)
                    .body(request)
                    .retrieve()
                    .onStatus(status -> status.value() == 502, (httpRequest, httpResponse) -> {
                        throw new DemoScenarioException("inventory_bad_gateway", "The inventory service could not complete the reservation");
                    })
                    .body(InventoryReservationResponse.class);
            observation.event(Observation.Event.of("inventory.http.response"));
            return response;
        });
    }
}
