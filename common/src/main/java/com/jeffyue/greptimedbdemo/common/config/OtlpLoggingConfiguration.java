package com.jeffyue.greptimedbdemo.common.config;

import io.opentelemetry.api.OpenTelemetry;
import io.opentelemetry.api.logs.Logger;
import io.opentelemetry.exporter.otlp.http.logs.OtlpHttpLogRecordExporter;
import io.opentelemetry.sdk.logs.SdkLoggerProvider;
import io.opentelemetry.sdk.logs.export.BatchLogRecordProcessor;
import io.opentelemetry.sdk.resources.Resource;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration(proxyBeanMethods = false)
public class OtlpLoggingConfiguration {

    @Bean(destroyMethod = "close")
    public SdkLoggerProvider otlpLoggerProvider(Resource resource,
                                              @Value("${demo.otlp.logs.endpoint}") String endpoint) {
        var exporter = OtlpHttpLogRecordExporter.builder().setEndpoint(endpoint).build();
        return SdkLoggerProvider.builder()
                .setResource(resource)
                .addLogRecordProcessor(BatchLogRecordProcessor.builder(exporter).build())
                .build();
    }

    @Bean
    public Logger demoEventLogger(OpenTelemetry openTelemetry) {
        return openTelemetry.getLogsBridge().get("com.jeffyue.greptimedbdemo.events");
    }
}
