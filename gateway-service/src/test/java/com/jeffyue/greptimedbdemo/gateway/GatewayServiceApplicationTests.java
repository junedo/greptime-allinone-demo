package com.jeffyue.greptimedbdemo.gateway;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.web.servlet.MockMvc;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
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
                        .with(request -> {
                            request.setScheme("http");
                            request.setServerName("127.0.0.1");
                            request.setServerPort(18080);
                            return request;
                        }))
                .andExpect(status().isOk())
                .andExpect(content().contentTypeCompatibleWith("text/html"))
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
