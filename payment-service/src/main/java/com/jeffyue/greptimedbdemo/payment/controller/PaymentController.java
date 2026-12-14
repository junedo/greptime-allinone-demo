package com.jeffyue.greptimedbdemo.payment.controller;

import com.jeffyue.greptimedbdemo.common.context.RequestContextHolder;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeRequest;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeResponse;
import com.jeffyue.greptimedbdemo.payment.service.PaymentChargeService;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.time.Instant;
import java.util.Map;

@RestController
@RequestMapping("/api/payment")
public class PaymentController {

    private final PaymentChargeService paymentChargeService;

    public PaymentController(PaymentChargeService paymentChargeService) {
        this.paymentChargeService = paymentChargeService;
    }

    @PostMapping("/charge")
    public PaymentChargeResponse charge(@Valid @RequestBody PaymentChargeRequest request) {
        return paymentChargeService.charge(request);
    }

    @GetMapping("/healthz")
    public Map<String, Object> health() {
        var requestId = RequestContextHolder.get().map(it -> it.requestId()).orElse("unknown");
        return Map.of(
                "service", "payment-service",
                "requestId", requestId,
                "status", "UP",
                "time", Instant.now().toString()
        );
    }
}
