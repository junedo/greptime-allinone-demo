package com.jeffyue.greptimedbdemo.common.model;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;

import java.math.BigDecimal;

public record PaymentChargeRequest(
        @NotBlank String requestId,
        @NotBlank String orderId,
        @NotBlank String productId,
        @Positive int quantity,
        @NotNull @Positive BigDecimal totalAmount,
        @NotBlank String currency,
        @NotNull DemoScenario scenario,
        @NotBlank String userId
) {
}
