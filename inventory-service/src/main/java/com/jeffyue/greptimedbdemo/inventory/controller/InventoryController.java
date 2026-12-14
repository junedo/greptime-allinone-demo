package com.jeffyue.greptimedbdemo.inventory.controller;

import com.jeffyue.greptimedbdemo.common.context.RequestContextHolder;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationRequest;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationResponse;
import com.jeffyue.greptimedbdemo.inventory.service.InventoryReservationService;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.time.Instant;
import java.util.Map;

@RestController
@RequestMapping("/api/inventory")
public class InventoryController {

    private final InventoryReservationService inventoryReservationService;

    public InventoryController(InventoryReservationService inventoryReservationService) {
        this.inventoryReservationService = inventoryReservationService;
    }

    @PostMapping("/reserve")
    public InventoryReservationResponse reserve(@Valid @RequestBody InventoryReservationRequest request) {
        return inventoryReservationService.reserve(request);
    }

    @GetMapping("/healthz")
    public Map<String, Object> health() {
        var requestId = RequestContextHolder.get().map(it -> it.requestId()).orElse("unknown");
        return Map.of(
                "service", "inventory-service",
                "requestId", requestId,
                "status", "UP",
                "time", Instant.now().toString()
        );
    }
}
