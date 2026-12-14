package com.jeffyue.greptimedbdemo.gateway.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties(prefix = "demo.downstream")
public record DownstreamProperties(
        String inventoryBaseUrl,
        String paymentBaseUrl
) {
}
