package com.jeffyue.greptimedbdemo.gateway;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.json.JsonMapper;
import com.google.protobuf.ByteString;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationRequest;
import com.jeffyue.greptimedbdemo.common.model.InventoryReservationResponse;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeRequest;
import com.jeffyue.greptimedbdemo.common.model.PaymentChargeResponse;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import io.opentelemetry.proto.collector.logs.v1.ExportLogsServiceRequest;
import io.opentelemetry.proto.collector.metrics.v1.ExportMetricsServiceRequest;
import io.opentelemetry.proto.collector.trace.v1.ExportTraceServiceRequest;
import io.opentelemetry.proto.common.v1.AnyValue;
import io.opentelemetry.proto.common.v1.KeyValue;
import io.opentelemetry.proto.logs.v1.LogRecord;
import io.opentelemetry.proto.metrics.v1.AggregationTemporality;
import io.opentelemetry.proto.metrics.v1.Metric;
import io.opentelemetry.proto.trace.v1.Span;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.actuate.observability.AutoConfigureObservability;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.client.TestRestTemplate;
import org.springframework.http.HttpStatus;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

import java.io.IOException;
import java.io.InputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.HexFormat;
import java.util.List;
import java.util.Objects;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.zip.GZIPInputStream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

@AutoConfigureObservability
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT, properties = {
        "management.otlp.metrics.export.step=1s", "POD_NAME=gateway-wire-pod", "server.address=127.0.0.1"
})
class GatewayOtlpWireTest {

    private static final JsonMapper JSON = JsonMapper.builder().findAndAddModules().build();
    private static final ConcurrentLinkedQueue<ExportLogsServiceRequest> LOGS = new ConcurrentLinkedQueue<>();
    private static final ConcurrentLinkedQueue<ExportTraceServiceRequest> TRACES = new ConcurrentLinkedQueue<>();
    private static final ConcurrentLinkedQueue<ExportMetricsServiceRequest> METRICS = new ConcurrentLinkedQueue<>();
    private static final ConcurrentLinkedQueue<String> PAYMENT_TRACEPARENTS = new ConcurrentLinkedQueue<>();
    private static final HttpServer RECEIVER = startReceiver();

    @Autowired
    private TestRestTemplate http;

    @DynamicPropertySource
    static void destinations(DynamicPropertyRegistry properties) {
        var base = "http://127.0.0.1:" + RECEIVER.getAddress().getPort();
        properties.add("OTEL_EXPORTER_OTLP_ENDPOINT", () -> base);
        properties.add("INVENTORY_BASE_URL", () -> base);
        properties.add("PAYMENT_BASE_URL", () -> base);
    }

    @AfterAll
    static void stopReceiver() {
        RECEIVER.stop(0);
    }

    @Test
    void exportsCheckoutLogsSpansAndCumulativeCountersOverOtlpHttp() {
        var successTrace = checkout("normal", HttpStatus.OK);
        var failedTrace = checkout("payment_fail", HttpStatus.BAD_GATEWAY);
        assertThat(failedTrace).isNotEqualTo(successTrace);
        var inventoryFailedTrace = checkout("inventory_fail", HttpStatus.BAD_GATEWAY);

        await().atMost(Duration.ofSeconds(15)).untilAsserted(() -> {
            assertTerminal(successTrace, "normal", "checkout.completed");
            assertTerminal(failedTrace, "payment_fail", "checkout.failed");
            assertTerminal(inventoryFailedTrace, "inventory_fail", "checkout.failed");
            assertCounter("normal", "success", 1);
            assertCounter("payment_fail", "error", 1);
            assertCounter("inventory_fail", "error", 1);
        });
        assertThat(PAYMENT_TRACEPARENTS).hasSize(4).doesNotHaveDuplicates()
                .filteredOn(value -> value.startsWith("00-" + HexFormat.of().formatHex(failedTrace.toByteArray()) + "-"))
                .hasSize(3).allMatch(value -> value.endsWith("-01"));

        checkout("normal", HttpStatus.OK);
        await().atMost(Duration.ofSeconds(10)).untilAsserted(() -> assertCounter("normal", "success", 2));
    }

    private ByteString checkout(String scenario, HttpStatus expected) {
        var response = http.getForEntity("/api/checkout/scenario?scenario={scenario}", JsonNode.class, scenario);
        assertThat(response.getStatusCode()).isEqualTo(expected);
        var body = Objects.requireNonNull(response.getBody());
        assertThat(body.path("requestId").asText()).isNotBlank();
        if (expected == HttpStatus.OK) {
            assertThat(body.path("scenario").asText()).isEqualTo(scenario);
            assertThat(body.path("inventoryStatus").asText()).isEqualTo("RESERVED");
            assertThat(body.path("paymentStatus").asText()).isEqualTo("CHARGED");
        } else {
            assertThat(body.path("code").asText()).isEqualTo(
                    scenario.equals("inventory_fail") ? "inventory_bad_gateway" : "payment_bad_gateway");
        }
        var traceId = response.getHeaders().getFirst("X-Trace-Id");
        assertThat(traceId).matches("[0-9a-f]{32}").isNotEqualTo("0".repeat(32));
        return ByteString.copyFrom(HexFormat.of().parseHex(traceId));
    }

    private static void assertTerminal(ByteString traceId, String scenario, String body) {
        var spans = TRACES.stream().flatMap(request -> request.getResourceSpansList().stream())
                .filter(resource -> stringAttribute(resource.getResource().getAttributesList(), "service.name").equals("gateway-service"))
                .flatMap(resource -> resource.getScopeSpansList().stream())
                .flatMap(scope -> scope.getSpansList().stream())
                .filter(span -> span.getTraceId().equals(traceId)).toList();
        var checkout = spans.stream().filter(span -> span.getName().equals("checkout orchestration")).toList();
        assertThat(checkout).hasSize(1);
        var span = checkout.getFirst();
        assertThat(stringAttribute(span.getAttributesList(), "scenario")).isEqualTo(scenario);
        assertThat(spans).anyMatch(parent -> parent.getKind() == Span.SpanKind.SPAN_KIND_SERVER
                && parent.getSpanId().equals(span.getParentSpanId()));

        var terminals = LOGS.stream().flatMap(request -> request.getResourceLogsList().stream())
                .filter(resource -> stringAttribute(resource.getResource().getAttributesList(), "service.name").equals("gateway-service"))
                .flatMap(resource -> resource.getScopeLogsList().stream())
                .flatMap(scope -> scope.getLogRecordsList().stream())
                .filter(log -> log.getTraceId().equals(traceId)).toList();
        assertThat(terminals).singleElement().satisfies(log -> assertTerminalLog(log, span, body, scenario));
    }

    private static void assertTerminalLog(LogRecord log, Span span, String body, String scenario) {
        assertThat(log.getBody().getStringValue()).isEqualTo(body);
        assertThat(log.getSpanId()).isEqualTo(span.getSpanId());
        assertThat(stringAttribute(log.getAttributesList(), "scenario")).isEqualTo(scenario);
    }

    private static void assertCounter(String scenario, String result, int count) {
        var latest = METRICS.stream().flatMap(request -> request.getResourceMetricsList().stream())
                .flatMap(resource -> resource.getScopeMetricsList().stream())
                .flatMap(scope -> scope.getMetricsList().stream())
                .filter(metric -> metric.getName().equals("demo.checkout.requests"))
                .reduce((previous, next) -> next).orElse(Metric.getDefaultInstance());
        assertThat(latest.getSum().getIsMonotonic()).isTrue();
        assertThat(latest.getSum().getAggregationTemporality()).isEqualTo(AggregationTemporality.AGGREGATION_TEMPORALITY_CUMULATIVE);
        assertThat(latest.getSum().getDataPointsList()).anySatisfy(point -> {
            var attrs = point.getAttributesList();
            assertThat(stringAttribute(attrs, "service")).isEqualTo("gateway-service");
            assertThat(stringAttribute(attrs, "scenario")).isEqualTo(scenario);
            assertThat(stringAttribute(attrs, "result")).isEqualTo(result);
            assertThat(stringAttribute(attrs, "instance_id")).isEqualTo("gateway-wire-pod");
            assertThat(point.getAsDouble()).isEqualTo(count);
        });
    }

    private static String stringAttribute(List<KeyValue> attributes, String key) {
        return attributes.stream().filter(attribute -> attribute.getKey().equals(key))
                .map(KeyValue::getValue).map(AnyValue::getStringValue).findFirst().orElse("");
    }

    private static HttpServer startReceiver() {
        try {
            var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            server.createContext("/v1/logs", exchange -> {
                try (exchange; var body = protobufBody(exchange)) {
                    LOGS.add(ExportLogsServiceRequest.parseFrom(body));
                    respond(exchange, 200, "application/x-protobuf", new byte[0]);
                }
            });
            server.createContext("/v1/traces", exchange -> {
                try (exchange; var body = protobufBody(exchange)) {
                    TRACES.add(ExportTraceServiceRequest.parseFrom(body));
                    respond(exchange, 200, "application/x-protobuf", new byte[0]);
                }
            });
            server.createContext("/v1/metrics", exchange -> {
                try (exchange; var body = protobufBody(exchange)) {
                    METRICS.add(ExportMetricsServiceRequest.parseFrom(body));
                    respond(exchange, 200, "application/x-protobuf", new byte[0]);
                }
            });
            server.createContext("/api/inventory/reserve", exchange -> {
                try (exchange) {
                    var request = JSON.readValue(exchange.getRequestBody(), InventoryReservationRequest.class);
                    if (request.scenario().toJson().equals("inventory_fail")) {
                        respond(exchange, 502, "application/json", "{}".getBytes(StandardCharsets.UTF_8));
                        return;
                    }
                    var response = new InventoryReservationResponse(request.requestId(), "inv-test", request.productId(),
                            request.quantity(), 10, "RESERVED", request.scenario(), Instant.now());
                    respond(exchange, 200, "application/json", JSON.writeValueAsBytes(response));
                }
            });
            server.createContext("/api/payment/charge", exchange -> {
                try (exchange) {
                    var request = JSON.readValue(exchange.getRequestBody(), PaymentChargeRequest.class);
                    PAYMENT_TRACEPARENTS.add(exchange.getRequestHeaders().getFirst("traceparent"));
                    if (request.scenario().toJson().equals("payment_fail")) {
                        respond(exchange, 502, "application/json", "{}".getBytes(StandardCharsets.UTF_8));
                    } else {
                        var response = new PaymentChargeResponse(request.requestId(), "pay-test", request.orderId(),
                                request.totalAmount(), request.currency(), "CHARGED", request.scenario(), Instant.now());
                        respond(exchange, 200, "application/json", JSON.writeValueAsBytes(response));
                    }
                }
            });
            server.start();
            return server;
        } catch (IOException ex) {
            throw new IllegalStateException("Cannot start the loopback OTLP test receiver", ex);
        }
    }

    private static InputStream protobufBody(HttpExchange exchange) throws IOException {
        var body = exchange.getRequestBody();
        return "gzip".equals(exchange.getRequestHeaders().getFirst("Content-Encoding")) ? new GZIPInputStream(body) : body;
    }

    private static void respond(HttpExchange exchange, int status, String contentType, byte[] response) throws IOException {
        exchange.getResponseHeaders().set("Content-Type", contentType);
        exchange.sendResponseHeaders(status, response.length == 0 ? -1 : response.length);
        if (response.length != 0) {
            exchange.getResponseBody().write(response);
        }
    }
}
