package com.jeffyue.greptimedbdemo.gateway.controller;

import com.jeffyue.greptimedbdemo.common.context.RequestContextHolder;
import com.jeffyue.greptimedbdemo.common.model.CheckoutRequest;
import com.jeffyue.greptimedbdemo.common.model.CheckoutResponse;
import com.jeffyue.greptimedbdemo.common.model.DemoScenario;
import com.jeffyue.greptimedbdemo.gateway.service.CheckoutOrchestrator;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.math.BigDecimal;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;

@RestController
@RequestMapping("/api/checkout")
public class CheckoutController {

    private final CheckoutOrchestrator checkoutOrchestrator;

    public CheckoutController(CheckoutOrchestrator checkoutOrchestrator) {
        this.checkoutOrchestrator = checkoutOrchestrator;
    }

    @PostMapping
    public CheckoutResponse checkout(@Valid @RequestBody CheckoutRequest request) {
        return checkoutOrchestrator.checkout(request);
    }

    @GetMapping("/scenario")
    public CheckoutResponse runScenario(@RequestParam(defaultValue = "normal") String scenario,
                                        @RequestParam(defaultValue = "demo-product") String productId,
                                        @RequestParam(defaultValue = "2") int quantity) {
        return checkoutOrchestrator.checkout(new CheckoutRequest(
                "order-" + UUID.randomUUID(),
                productId,
                quantity,
                BigDecimal.valueOf(99.9),
                "CNY",
                DemoScenario.from(scenario),
                "demo-user"
        ));
    }

    @GetMapping("/healthz")
    public Map<String, Object> health() {
        var requestId = RequestContextHolder.get().map(it -> it.requestId()).orElse("unknown");
        return Map.of(
                "service", "gateway-service",
                "requestId", requestId,
                "status", "UP",
                "time", Instant.now().toString()
        );
    }
}
