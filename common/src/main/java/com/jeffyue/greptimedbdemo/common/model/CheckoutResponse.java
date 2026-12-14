package com.jeffyue.greptimedbdemo.common.model;

import java.time.Instant;

public record CheckoutResponse(
        boolean success,
        String requestId,
        String orderId,
        DemoScenario scenario,
        String reservationId,
        String paymentId,
        String inventoryStatus,
        String paymentStatus,
        String callChain,
        Instant completedAt
) {
}
