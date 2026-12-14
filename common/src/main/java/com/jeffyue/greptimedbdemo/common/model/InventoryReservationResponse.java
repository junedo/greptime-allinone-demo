package com.jeffyue.greptimedbdemo.common.model;

import java.time.Instant;

public record InventoryReservationResponse(
        String requestId,
        String reservationId,
        String productId,
        int reservedQuantity,
        int remainingStock,
        String status,
        DemoScenario scenario,
        Instant reservedAt
) {
}
