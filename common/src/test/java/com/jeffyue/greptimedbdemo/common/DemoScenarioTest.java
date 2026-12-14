package com.jeffyue.greptimedbdemo.common;

import com.jeffyue.greptimedbdemo.common.model.DemoScenario;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

class DemoScenarioTest {

    @Test
    void shouldFallbackToNormalWhenValueIsBlank() {
        assertThat(DemoScenario.from(null)).isEqualTo(DemoScenario.NORMAL);
        assertThat(DemoScenario.from(" ")).isEqualTo(DemoScenario.NORMAL);
    }

    @Test
    void shouldParseDashedValues() {
        assertThat(DemoScenario.from("payment-retry")).isEqualTo(DemoScenario.PAYMENT_RETRY);
    }
}
