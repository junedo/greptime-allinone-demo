package com.jeffyue.greptimedbdemo.common.model;

import com.fasterxml.jackson.annotation.JsonCreator;
import com.fasterxml.jackson.annotation.JsonValue;

import java.util.Arrays;
import java.util.Locale;

public enum DemoScenario {
    NORMAL,
    SLOW_INVENTORY,
    SLOW_PAYMENT,
    INVENTORY_FAIL,
    PAYMENT_FAIL,
    PAYMENT_RETRY,
    RANDOM_FAILURE;

    @JsonCreator
    public static DemoScenario from(String value) {
        if (value == null || value.isBlank()) {
            return NORMAL;
        }
        return Arrays.stream(values())
                .filter(candidate -> candidate.name().equalsIgnoreCase(value.replace('-', '_')))
                .findFirst()
                .orElse(NORMAL);
    }

    @JsonValue
    public String toJson() {
        return name().toLowerCase(Locale.ROOT);
    }
}
