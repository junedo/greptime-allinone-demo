package com.jeffyue.greptimedbdemo.common.context;

public record RequestContextSnapshot(
        String requestId,
        String scenario,
        String failureMode,
        String userId,
        String serviceCallChain
) {
}
