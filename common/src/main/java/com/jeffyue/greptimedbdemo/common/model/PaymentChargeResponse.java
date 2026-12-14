package com.jeffyue.greptimedbdemo.common.model;

import java.math.BigDecimal;
import java.time.Instant;

public record PaymentChargeResponse(
        String requestId,
        String paymentId,
        String orderId,
        BigDecimal chargedAmount,
        String currency,
        String status,
        DemoScenario scenario,
        Instant chargedAt
) {
}
