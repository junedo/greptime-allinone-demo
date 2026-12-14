package com.jeffyue.greptimedbdemo.common.model;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;

import java.math.BigDecimal;

public record CheckoutRequest(
        @NotBlank String orderId,
        @NotBlank String productId,
        @Positive int quantity,
        @NotNull @Positive BigDecimal unitPrice,
        @NotBlank String currency,
        @NotNull DemoScenario scenario,
        @NotBlank String userId
) {
}
