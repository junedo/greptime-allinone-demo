package com.jeffyue.greptimedbdemo.common.model;

import java.time.Instant;

public record ErrorResponse(
        String code,
        String message,
        String requestId,
        String service,
        Instant timestamp
) {
}
