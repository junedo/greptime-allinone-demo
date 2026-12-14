package com.jeffyue.greptimedbdemo.gateway;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.web.servlet.MockMvc;

import static org.hamcrest.Matchers.containsString;
import static org.hamcrest.Matchers.not;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@SpringBootTest
@AutoConfigureMockMvc
class GatewayServiceApplicationTests {

    @Autowired
    private MockMvc mockMvc;

    @Test
    void contextLoads() {
    }

    @Test
    void rootPathShouldReturnLandingPage() throws Exception {
        mockMvc.perform(get("/")
                        .header("Host", "127.0.0.1:18080")
                        .header("Accept-Language", "ja")
                        .with(request -> {
                            request.setScheme("http");
                            request.setServerName("127.0.0.1");
                            request.setServerPort(18080);
                            return request;
                        }))
                .andExpect(status().isOk())
                .andExpect(content().contentType("text/html;charset=UTF-8"))
                .andExpect(header().string("Content-Language", "en"))
                .andExpect(content().string(containsString("lang=\"en\" hreflang=\"en\" aria-current=\"page\">English</a>")))
                .andExpect(content().string(containsString("<html lang=\"en\">")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("<h1>GreptimeDB Demo Consoles</h1>")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("Spring Boot / JDK 21")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("greptime-grafana -o jsonpath")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("greptime-client -o jsonpath")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("rustfs-admin -o jsonpath")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("OpenTelemetry Collector")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("http://127.0.0.1:12379/health")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("http://127.0.0.1:13000/")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("http://127.0.0.1:14000/dashboard/")));
    }

    @Test
    void landingPageRendersChineseAndRetainsForwardedPortsInLanguageLinks() throws Exception {
        mockMvc.perform(get("/").param("lang", "zh-CN").param("grafanaPort", "13001")
                        .param("greptimePort", "14003").param("extra", "ignored")
                        .with(request -> {
                            request.setServerName("127.0.0.1");
                            request.setServerPort(18080);
                            return request;
                        }))
                .andExpect(status().isOk())
                .andExpect(header().string("Content-Language", "zh-CN"))
                .andExpect(content().string(containsString("<html lang=\"zh-CN\">")))
                .andExpect(content().string(containsString("<h1>GreptimeDB Demo 控制台</h1>")))
                .andExpect(content().string(containsString("打开 Grafana")))
                .andExpect(content().string(containsString("复制 Grafana 密码到剪贴板")))
                .andExpect(content().string(containsString("hreflang=\"zh-CN\" aria-current=\"page\">简体中文</a>")))
                .andExpect(content().string(containsString("href=\"?lang=ja&amp;grafanaPort=13001&amp;greptimePort=14003\"")))
                .andExpect(content().string(containsString("href=\"?lang=en&amp;grafanaPort=13001&amp;greptimePort=14003\"")))
                .andExpect(content().string(containsString("href=\"http://127.0.0.1:13001/\"")))
                .andExpect(content().string(not(containsString("extra="))));
    }

    @Test
    void indexHtmlRendersJapanese() throws Exception {
        mockMvc.perform(get("/index.html").param("lang", "ja"))
                .andExpect(status().isOk())
                .andExpect(header().string("Content-Language", "ja"))
                .andExpect(content().string(containsString("<html lang=\"ja\">")))
                .andExpect(content().string(containsString("<title>GreptimeDB デモコンソール</title>")))
                .andExpect(content().string(containsString("通常の注文シナリオを実行")))
                .andExpect(content().string(containsString("hreflang=\"ja\" aria-current=\"page\">日本語</a>")))
                .andExpect(content().string(containsString("href=\"?lang=zh-CN\"")));
    }

    @Test
    void unsupportedLanguageFallsBackToEnglish() throws Exception {
        mockMvc.perform(get("/").param("lang", "fr"))
                .andExpect(status().isOk())
                .andExpect(header().string("Content-Language", "en"))
                .andExpect(content().string(containsString("<h1>GreptimeDB Demo Consoles</h1>")));
    }

    @Test
    void landingPageUsesResolvedConsolePorts() throws Exception {
        mockMvc.perform(get("/").param("grafanaPort", "13001").param("greptimePort", "14003")
                        .with(request -> {
                            request.setServerName("127.0.0.1");
                            request.setServerPort(18080);
                            return request;
                        }))
                .andExpect(status().isOk())
                .andExpect(content().string(org.hamcrest.Matchers.containsString("href=\"http://127.0.0.1:13001/\"")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("href=\"http://127.0.0.1:14003/dashboard/\"")));
    }

    @Test
    void landingPageIgnoresPortsOutsideTheForwardingRange() throws Exception {
        mockMvc.perform(get("/").param("grafanaPort", "20000").param("greptimePort", "14050")
                        .with(request -> {
                            request.setServerName("127.0.0.1");
                            request.setServerPort(18080);
                            return request;
                        }))
                .andExpect(status().isOk())
                .andExpect(content().string(org.hamcrest.Matchers.containsString("href=\"http://127.0.0.1:13000/\"")))
                .andExpect(content().string(org.hamcrest.Matchers.containsString("href=\"http://127.0.0.1:14000/dashboard/\"")));
    }
}
