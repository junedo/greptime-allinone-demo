package com.jeffyue.greptimedbdemo.common.config;

import com.jeffyue.greptimedbdemo.common.web.RequestContextFilter;
import org.springframework.boot.web.servlet.FilterRegistrationBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.Ordered;

@Configuration
public class CommonWebConfiguration {

    @Bean
    public FilterRegistrationBean<RequestContextFilter> requestContextFilterRegistration() {
        var registration = new FilterRegistrationBean<>(new RequestContextFilter());
        // Boot 3.3 registers ServerHttpObservationFilter at HIGHEST_PRECEDENCE + 1.
        registration.setOrder(Ordered.HIGHEST_PRECEDENCE + 2);
        registration.addUrlPatterns("/*");
        return registration;
    }
}
