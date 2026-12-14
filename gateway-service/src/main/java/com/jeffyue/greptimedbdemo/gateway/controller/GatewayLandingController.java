package com.jeffyue.greptimedbdemo.gateway.controller;

import jakarta.servlet.http.HttpServletRequest;
import org.springframework.core.env.Environment;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.ResponseBody;
import org.springframework.web.util.HtmlUtils;
import org.springframework.web.util.UriComponentsBuilder;

import java.util.Locale;
import java.util.Map;
import java.util.ResourceBundle;

@Controller
public class GatewayLandingController {

    private static final String SECRET_COMMAND = "kubectl --context rancher-desktop -n greptime-allinone-demo get secret ";
    private static final String LANDING_BUNDLE = "gateway-landing";
    private final Environment environment;

    public GatewayLandingController(Environment environment) {
        this.environment = environment;
    }

    @GetMapping(value = {"/", "/index.html"}, produces = MediaType.TEXT_HTML_VALUE)
    @ResponseBody
    public ResponseEntity<String> landingPage(HttpServletRequest request, @RequestParam Map<String, String> params) {
        var language = Language.resolve(params.get("lang"));
        var text = language.messages();
        var gatewayBase = UriComponentsBuilder.newInstance().scheme(request.getScheme()).host(request.getServerName())
                .port(request.getServerPort()).build().toUriString();
        var localHost = "127.0.0.1".equals(request.getServerName()) || "localhost".equalsIgnoreCase(request.getServerName());
        var overrides = localHost ? params : Map.<String, String>of();
        var noLogin = text.getString("login.none");
        var cards = new StringBuilder();
        cards.append(card("Grafana", text.getString("grafana.description"), text.getString("grafana.login"),
                link(text.getString("grafana.open"), url(Endpoint.GRAFANA, overrides, "/")),
                credential(text.getString("grafana.copyPassword"), "greptime-grafana", "admin-password")));
        cards.append(card("GreptimeDB", text.getString("greptime.description"), text.getString("greptime.login"),
                link(text.getString("greptime.open"), url(Endpoint.GREPTIME, overrides, "/dashboard/")),
                credential(text.getString("greptime.copyUsername"), "greptime-client", "username"),
                credential(text.getString("greptime.copyPassword"), "greptime-client", "password")));
        cards.append(card("RustFS", text.getString("rustfs.description"), text.getString("rustfs.login"),
                link(text.getString("rustfs.open"), url(Endpoint.RUSTFS_CONSOLE, overrides, "/rustfs/console/")),
                link(text.getString("rustfs.health"), url(Endpoint.RUSTFS_API, overrides, "/health/ready")),
                credential(text.getString("rustfs.copyAccessKey"), "rustfs-admin", "access-key-id"),
                credential(text.getString("rustfs.copySecretKey"), "rustfs-admin", "secret-access-key")));
        cards.append(card("Spring Boot / JDK 21", text.getString("apps.description"), noLogin,
                link(text.getString("apps.gatewayHealth"), gatewayBase + "/actuator/health"),
                link(text.getString("apps.inventoryHealth"), url(Endpoint.INVENTORY, overrides, "/actuator/health")),
                link(text.getString("apps.paymentHealth"), url(Endpoint.PAYMENT, overrides, "/actuator/health")),
                link(text.getString("apps.checkout"), gatewayBase + "/api/checkout/scenario?scenario=normal&productId=demo-product&quantity=2")));
        cards.append(card("OpenTelemetry Collector", text.getString("collector.description"), noLogin,
                link(text.getString("collector.health"), url(Endpoint.COLLECTOR_HEALTH, overrides, "/")),
                link(text.getString("collector.metrics"), url(Endpoint.COLLECTOR_METRICS, overrides, "/metrics")),
                "<p>OTLP/HTTP: <code>" + escape(url(Endpoint.COLLECTOR_OTLP, overrides, "")) + "</code></p>"));
        cards.append(card("etcd / Rancher Desktop", text.getString("etcd.description"), text.getString("etcd.login"),
                link(text.getString("etcd.health"), url(Endpoint.ETCD, overrides, "/health"))));

        var html = """
                <!doctype html>
                <html lang="%1$s"><head>
                <meta charset="UTF-8">
                <meta name="viewport" content="width=device-width,initial-scale=1">
                <title>%2$s</title>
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
                .languages { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:18px }
                .languages a { display:inline-block; margin:0; padding:4px 12px; border:1px solid #475569; border-radius:7px; text-decoration:none }
                .languages a:hover { background:#263752 }
                .languages a[aria-current="page"] { background:#27436b; border-color:#93c5fd; color:#fff; font-weight:600 }
                .languages a:focus-visible { outline:2px solid #93c5fd; outline-offset:3px }
                </style></head><body><main>
                <nav class="languages" aria-label="%3$s">%4$s</nav>
                <h1>%2$s</h1>
                <p>%5$s</p>
                <p class="muted">%6$s</p>
                <section class="grid" aria-label="%7$s">%8$s</section>
                </main></body></html>
                """.formatted(language.tag, escape(text.getString("page.title")), escape(text.getString("page.language")),
                languageLinks(language, overrides), escape(text.getString("page.intro")),
                escape(text.getString("page.credentials")), escape(text.getString("page.components")), cards);
        return ResponseEntity.ok().header(HttpHeaders.CONTENT_LANGUAGE, language.tag)
                .contentType(MediaType.parseMediaType("text/html;charset=UTF-8")).body(html);
    }

    private static String languageLinks(Language current, Map<String, String> overrides) {
        var links = new StringBuilder();
        for (var language : Language.values()) {
            var target = UriComponentsBuilder.newInstance().queryParam("lang", language.tag);
            for (var endpoint : Endpoint.values()) {
                var raw = overrides.get(endpoint.parameter());
                int port = validPort(raw, endpoint.preferred(), -1);
                if (port != -1) {
                    target.queryParam(endpoint.parameter(), port);
                }
            }
            links.append("<a href=\"").append(escape(target.build().toUriString()))
                    .append("\" lang=\"").append(language.tag).append("\" hreflang=\"").append(language.tag).append("\"");
            if (language == current) {
                links.append(" aria-current=\"page\"");
            }
            links.append(">").append(escape(language.messages().getString("language.name"))).append("</a>");
        }
        return links.toString();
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

    private enum Language {
        ENGLISH("en", Locale.ROOT), CHINESE("zh-CN", Locale.SIMPLIFIED_CHINESE), JAPANESE("ja", Locale.JAPANESE);

        private final String tag;
        private final Locale locale;

        Language(String tag, Locale locale) {
            this.tag = tag;
            this.locale = locale;
        }

        ResourceBundle messages() {
            return ResourceBundle.getBundle(LANDING_BUNDLE, locale,
                    ResourceBundle.Control.getNoFallbackControl(ResourceBundle.Control.FORMAT_PROPERTIES));
        }

        static Language resolve(String tag) {
            if (tag == null) {
                return ENGLISH;
            }
            return switch (tag.toLowerCase(Locale.ROOT)) {
                case "zh", "zh-cn" -> CHINESE;
                case "ja", "ja-jp" -> JAPANESE;
                default -> ENGLISH;
            };
        }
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
