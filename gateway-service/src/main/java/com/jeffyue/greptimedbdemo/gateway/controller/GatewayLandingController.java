package com.jeffyue.greptimedbdemo.gateway.controller;

import jakarta.servlet.http.HttpServletRequest;
import org.springframework.core.env.Environment;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.ResponseBody;
import org.springframework.web.util.HtmlUtils;
import org.springframework.web.util.UriComponentsBuilder;

import java.util.Map;

@Controller
public class GatewayLandingController {

    private static final String SECRET_COMMAND = "kubectl --context rancher-desktop -n greptime-allinone-demo get secret ";
    private final Environment environment;

    public GatewayLandingController(Environment environment) {
        this.environment = environment;
    }

    @GetMapping(value = {"/", "/index.html"}, produces = MediaType.TEXT_HTML_VALUE)
    @ResponseBody
    public ResponseEntity<String> landingPage(HttpServletRequest request, @RequestParam Map<String, String> ports) {
        var gatewayBase = UriComponentsBuilder.newInstance().scheme(request.getScheme()).host(request.getServerName())
                .port(request.getServerPort()).build().toUriString();
        var localHost = "127.0.0.1".equals(request.getServerName()) || "localhost".equalsIgnoreCase(request.getServerName());
        var overrides = localHost ? ports : Map.<String, String>of();
        var noLogin = "此入口无需登录。";
        var cards = new StringBuilder();
        cards.append(card("Grafana", "仪表板与集群自监控。", "用户名：admin；密码从本机 Secret 获取。",
                link("打开 Grafana", url(Endpoint.GRAFANA, overrides, "/")),
                credential("复制 Grafana 密码到剪贴板", "greptime-grafana", "admin-password")));
        cards.append(card("GreptimeDB", "原生 Dashboard；数据库选 public。", "初始化用户名：greptime_demo；实际用户名与密码以 Secret 为准。",
                link("打开 GreptimeDB Dashboard", url(Endpoint.GREPTIME, overrides, "/dashboard/")),
                credential("复制 GreptimeDB 用户名到剪贴板", "greptime-client", "username"),
                credential("复制 GreptimeDB 密码到剪贴板", "greptime-client", "password")));
        cards.append(card("RustFS", "对象存储控制台与 S3 健康检查。", "使用 Key Login：Account 填 Access Key ID，Key 填 Secret Access Key。",
                link("打开 RustFS 控制台", url(Endpoint.RUSTFS_CONSOLE, overrides, "/rustfs/console/")),
                link("S3 健康检查", url(Endpoint.RUSTFS_API, overrides, "/health/ready")),
                credential("复制 RustFS Access Key ID 到剪贴板", "rustfs-admin", "access-key-id"),
                credential("复制 RustFS Secret Access Key 到剪贴板", "rustfs-admin", "secret-access-key")));
        cards.append(card("Spring Boot / JDK 21", "订单网关、库存和支付；JDK 是运行时，没有独立控制台。", noLogin,
                link("网关健康检查", gatewayBase + "/actuator/health"),
                link("库存健康检查", url(Endpoint.INVENTORY, overrides, "/actuator/health")),
                link("支付健康检查", url(Endpoint.PAYMENT, overrides, "/actuator/health")),
                link("触发正常下单", gatewayBase + "/api/checkout/scenario?scenario=normal&productId=demo-product&quantity=2")));
        cards.append(card("OpenTelemetry Collector", "当前没有独立 Web 控制台；OTLP/HTTP 为采集协议，不是网页。", noLogin,
                link("健康检查", url(Endpoint.COLLECTOR_HEALTH, overrides, "/")),
                link("Collector 指标", url(Endpoint.COLLECTOR_METRICS, overrides, "/metrics")),
                "<p>OTLP/HTTP：<code>" + escape(url(Endpoint.COLLECTOR_OTLP, overrides, "")) + "</code></p>"));
        cards.append(card("etcd / Rancher Desktop", "etcd 无独立 Web 控制台；Rancher Desktop 使用本机桌面应用管理。", "etcd 健康接口无需登录。",
                link("etcd 健康检查", url(Endpoint.ETCD, overrides, "/health"))));

        var html = """
                <!doctype html>
                <html lang="zh-CN"><head>
                <meta charset="UTF-8">
                <meta name="viewport" content="width=device-width,initial-scale=1">
                <title>GreptimeDB Demo 入口</title>
                <style>
                :root { color-scheme:dark }
                body { margin:0; font:16px/1.6 system-ui,sans-serif; background:#0f172a; color:#e2e8f0 }
                main { max-width:1100px; margin:auto; padding:42px 20px }
                h1,h2,p { margin:0 0 10px }
                .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(290px,100%%),1fr)); gap:16px; margin-top:20px }
                article { min-width:0; padding:18px; border:1px solid #334155; border-radius:14px; background:#172337 }
                h2 { font-size:19px }
                a, code { color:#93c5fd; overflow-wrap:anywhere }
                a { display:block; margin:6px 0 }
                details { margin-top:8px }
                summary { cursor:pointer }
                details code { display:block; margin:6px 0; padding:8px; background:#0f172a }
                .muted { color:#bac9dc }
                </style></head><body><main>
                <h1>GreptimeDB Demo 入口</h1>
                <p>本机控制台、诊断地址与登录方式。</p>
                <p class="muted">密码和访问密钥不随网页发送。展开对应命令，在本机终端运行后粘贴到登录框。端口若变化，请使用转发脚本最新输出。</p>
                <section class="grid" aria-label="组件入口">%s</section>
                </main></body></html>
                """.formatted(cards);
        return ResponseEntity.ok().contentType(MediaType.parseMediaType("text/html;charset=UTF-8")).body(html);
    }

    private String url(Endpoint endpoint, Map<String, String> overrides, String path) {
        var configured = environment.getProperty("DEMO_CONSOLE_" + endpoint.name() + "_PORT");
        int fallback = validPort(configured, endpoint.preferred(), endpoint.preferred());
        int port = validPort(overrides.get(endpoint.parameter()), endpoint.preferred(), fallback);
        return "http://127.0.0.1:" + port + path;
    }

    private static int validPort(String raw, int preferred, int fallback) {
        if (raw != null && raw.matches("[0-9]{1,5}")) {
            int value = Integer.parseInt(raw);
            if (value >= preferred && value < preferred + 50) {
                return value;
            }
        }
        return fallback;
    }

    private static String credential(String label, String secret, String key) {
        var command = "set -o pipefail; " + SECRET_COMMAND + secret + " -o jsonpath='{.data." + key + "}' | base64 -D | pbcopy";
        return "<details><summary>" + escape(label) + "</summary><code>" + escape(command) + "</code></details>";
    }

    private static String card(String name, String description, String login, String... items) {
        return "<article><h2>" + escape(name) + "</h2><p>" + escape(description) + "</p><p class=\"muted\">"
                + escape(login) + "</p>" + String.join("", items) + "</article>";
    }

    private static String link(String label, String url) {
        return "<a href=\"" + escape(url) + "\">" + escape(label) + " · <code>" + escape(url) + "</code></a>";
    }

    private static String escape(String value) {
        return HtmlUtils.htmlEscape(value);
    }

    private enum Endpoint {
        GRAFANA("grafanaPort", 13000), GREPTIME("greptimePort", 14000),
        INVENTORY("inventoryPort", 18081), PAYMENT("paymentPort", 18082),
        RUSTFS_CONSOLE("rustfsConsolePort", 19001), RUSTFS_API("rustfsApiPort", 19000),
        COLLECTOR_OTLP("collectorOtlpPort", 14318), COLLECTOR_HEALTH("collectorHealthPort", 13133),
        COLLECTOR_METRICS("collectorMetricsPort", 18888), ETCD("etcdPort", 12379);

        private final String parameter;
        private final int preferred;

        Endpoint(String parameter, int preferred) {
            this.parameter = parameter;
            this.preferred = preferred;
        }

        String parameter() { return parameter; }
        int preferred() { return preferred; }
    }
}
