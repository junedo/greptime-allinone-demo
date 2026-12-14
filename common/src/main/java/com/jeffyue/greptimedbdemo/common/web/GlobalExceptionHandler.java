package com.jeffyue.greptimedbdemo.common.web;

import com.jeffyue.greptimedbdemo.common.context.RequestContextHolder;
import com.jeffyue.greptimedbdemo.common.exception.DemoScenarioException;
import com.jeffyue.greptimedbdemo.common.model.ErrorResponse;
import jakarta.validation.ConstraintViolationException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.servlet.resource.NoResourceFoundException;

import java.time.Instant;

@RestControllerAdvice
public class GlobalExceptionHandler {

    private static final Logger log = LoggerFactory.getLogger(GlobalExceptionHandler.class);

    @ExceptionHandler(DemoScenarioException.class)
    public ResponseEntity<ErrorResponse> handleScenario(DemoScenarioException ex) {
        log.warn("Demo scenario failed, code={}, message={}", ex.getCode(), ex.getMessage());
        return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                .body(build(ex.getCode(), ex.getMessage(), "demo-scenario"));
    }

    @ExceptionHandler({MethodArgumentNotValidException.class, ConstraintViolationException.class, IllegalArgumentException.class})
    public ResponseEntity<ErrorResponse> handleBadRequest(Exception ex) {
        log.warn("Request validation failed, message={}", ex.getMessage());
        return ResponseEntity.badRequest()
                .body(build("bad_request", ex.getMessage(), "validation"));
    }

    @ExceptionHandler(NoResourceFoundException.class)
    public ResponseEntity<ErrorResponse> handleNotFound(NoResourceFoundException ex) {
        log.warn("Requested resource not found, message={}", ex.getMessage());
        return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(build("not_found", ex.getMessage(), "resource"));
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<ErrorResponse> handleUnexpected(Exception ex) {
        log.error("Unexpected exception", ex);
        return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(build("internal_error", ex.getMessage(), "unexpected"));
    }

    private ErrorResponse build(String code, String message, String service) {
        var requestId = RequestContextHolder.get().map(it -> it.requestId()).orElse("unknown");
        return new ErrorResponse(code, message, requestId, service, Instant.now());
    }
}