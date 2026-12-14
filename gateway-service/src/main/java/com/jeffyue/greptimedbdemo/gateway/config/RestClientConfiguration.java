package com.jeffyue.greptimedbdemo.gateway.config;

import com.jeffyue.greptimedbdemo.common.web.DownstreamRequestInterceptor;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.web.client.RestClient;

@Configuration
@EnableConfigurationProperties(DownstreamProperties.class)
public class RestClientConfiguration {

    @Bean
    @Qualifier("inventoryRestClient")
    public RestClient inventoryRestClient(RestClient.Builder builder, DownstreamProperties properties) {
        return builder
                .baseUrl(properties.inventoryBaseUrl())
                .requestInterceptor(new DownstreamRequestInterceptor("gateway-service"))
                .build();
    }

    @Bean
    @Qualifier("paymentRestClient")
    public RestClient paymentRestClient(RestClient.Builder builder, DownstreamProperties properties) {
        return builder
                .baseUrl(properties.paymentBaseUrl())
                .requestInterceptor(new DownstreamRequestInterceptor("gateway-service"))
                .build();
    }
}
