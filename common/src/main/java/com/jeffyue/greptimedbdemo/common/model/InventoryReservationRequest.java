package com.jeffyue.greptimedbdemo.common.model;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;

public record InventoryReservationRequest(
        @NotBlank String requestId,
        @NotBlank String orderId,
        @NotBlank String productId,
        @Positive int quantity,
        @NotNull DemoScenario scenario,
        @NotBlank String userId
) {
}
