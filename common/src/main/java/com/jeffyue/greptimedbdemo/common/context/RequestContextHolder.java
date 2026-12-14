package com.jeffyue.greptimedbdemo.common.context;

import java.util.Optional;

public final class RequestContextHolder {

    private static final ThreadLocal<RequestContextSnapshot> CONTEXT = new ThreadLocal<>();

    private RequestContextHolder() {
    }

    public static void set(RequestContextSnapshot snapshot) {
        CONTEXT.set(snapshot);
    }

    public static Optional<RequestContextSnapshot> get() {
        return Optional.ofNullable(CONTEXT.get());
    }

    public static void clear() {
        CONTEXT.remove();
    }
}
