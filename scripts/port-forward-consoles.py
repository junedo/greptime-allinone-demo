#!/usr/bin/env python3
"""Forward Demo console and diagnostics ports on localhost; stop them with Ctrl-C."""
import queue
import socket
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from urllib.parse import urlencode

CONTEXT = 'rancher-desktop'
NAMESPACE = 'greptime-allinone-demo'
KUBECTL = ['kubectl', '--context', CONTEXT, '-n', NAMESPACE]

CONSOLE_PARAMS = {
    'Grafana': 'grafanaPort', 'GreptimeDB Dashboard': 'greptimePort', 'Spring Boot Inventory': 'inventoryPort',
    'Spring Boot Payment': 'paymentPort', 'RustFS Console': 'rustfsConsolePort', 'RustFS S3 API': 'rustfsApiPort',
    'Collector OTLP/HTTP': 'collectorOtlpPort', 'Collector Health': 'collectorHealthPort',
    'Collector Metrics': 'collectorMetricsPort', 'etcd Health': 'etcdPort',
}

ENDPOINTS = (
    ('Grafana', 'svc/grafana', 3000, 13000, '/login'),
    ('GreptimeDB Dashboard', 'svc/greptime-frontend', 4000, 14000, '/dashboard/'),
    ('Spring Boot Gateway', 'svc/gateway-service', 8080, 18080, '/'),
    ('Spring Boot Inventory', 'svc/inventory-service', 8081, 18081, '/actuator/health'),
    ('Spring Boot Payment', 'svc/payment-service', 8082, 18082, '/actuator/health'),
    ('RustFS Console', 'deploy/rustfs', 9001, 19001, '/rustfs/console/'),
    ('RustFS S3 API', 'svc/rustfs', 9000, 19000, '/health/ready'),
    ('Collector OTLP/HTTP', 'svc/otel-collector', 4318, 14318, '/v1/traces'),
    ('Collector Health', 'deploy/otel-collector', 13133, 13133, '/'),
    ('Collector Metrics', 'deploy/otel-collector', 8888, 18888, '/metrics'),
    ('etcd Health', 'svc/etcd', 2379, 12379, '/health'),
    ('etcdkeeper (read-only)', 'svc/etcdkeeper', 8080, 12380, '/etcdkeeper/'),
)


def is_available(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('127.0.0.1', port))
        except OSError:
            return False
    return True


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    proc.stdout.close()


def forward(target, remote, preferred):
    for port in range(preferred, preferred + 50):
        if not is_available(port):
            continue
        proc = subprocess.Popen(
            [*KUBECTL, 'port-forward', '--address', '127.0.0.1', target, f'{port}:{remote}'],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )

        def read_output(process, result):
            for line in process.stdout:
                if not result.full():
                    try:
                        result.put_nowait(line.strip())
                    except queue.Full:
                        pass
            try:
                result.put_nowait(None)
            except queue.Full:
                pass

        # Bound captured output. Requests may continue producing log messages after startup.
        messages = queue.Queue(maxsize=64)
        threading.Thread(target=read_output, args=(proc, messages), daemon=True).start()
        deadline = time.monotonic() + 15
        error = 'Timed out starting port forwarding'
        keep = False
        try:
            while time.monotonic() < deadline:
                try:
                    line = messages.get(timeout=max(0.01, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if line is None:
                    break
                if line.startswith(f'Forwarding from 127.0.0.1:{port} '):
                    keep = True
                    return port, proc
                error = line
                if 'address already in use' in line:
                    break
        finally:
            if not keep:
                stop(proc)
        if 'address already in use' not in error:
            raise RuntimeError(f'{target}: {error}')
    raise RuntimeError(f'{target}: None of the 50 local ports starting at {preferred} are available')


def main():
    if sys.argv[1:] == ['--help']:
        print('Usage: python3 -B scripts/port-forward-consoles.py. Binds only to 127.0.0.1 and skips ports already in use.')
        return 0
    if sys.argv[1:]:
        print('Use --help for usage information.', file=sys.stderr)
        return 2
    try:
        subprocess.run([*KUBECTL, '--request-timeout=8s', 'get', '--raw=/readyz'],
                       check=True, timeout=12, stdout=subprocess.DEVNULL)
        with ExitStack() as stack:
            processes = []
            local_ports = {}
            for name, target, remote, preferred, path in ENDPOINTS:
                port, proc = forward(target, remote, preferred)
                stack.callback(stop, proc)
                processes.append((name, proc))
                local_ports[name] = port
                change = f'(preferred port {preferred} is in use)' if preferred != port else ''
                print(f'{name}\t http://127.0.0.1:{port}{path} {change}', flush=True)
            gateway = local_ports['Spring Boot Gateway']
            query = urlencode({param: local_ports[name] for name, param in CONSOLE_PARAMS.items()})
            print(f'Gateway home page (with assigned ports)\t http://127.0.0.1:{gateway}/?{query}', flush=True)
            print('All port forwards are ready. Press Ctrl-C to stop them.', flush=True)
            while True:
                for name, proc in processes:
                    if proc.poll() is not None:
                        raise RuntimeError(f'Port forwarding for {name} stopped. Rerun this script.')
                time.sleep(1)
    except KeyboardInterrupt:
        return 0
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'Port forwarding failed: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
