"""Expose namespace-scoped business Pod metrics without external dependencies."""

import datetime
import http.client
import json
import logging
import re
import ssl
from collections import defaultdict
from decimal import Decimal, DecimalException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

SERVICE_LABEL = "app.kubernetes.io/name"
SERVICES = ("gateway-service", "inventory-service", "payment-service")
SELECTOR = urlencode({"labelSelector": f"{SERVICE_LABEL} in ({','.join(SERVICES)})"})
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
PHASES = ("Pending", "Running", "Succeeded", "Failed", "Unknown")
METRICS = {
    "ready": ("gauge", "Whether the Pod Ready condition is true."),
    "phase": ("gauge", "Pod phase, with a value of 1 for the active phase."),
    "start_time_seconds": ("gauge", "Pod start time in Unix seconds."),
    "container_ready": ("gauge", "Whether the container is ready."),
    "restarts_total": ("counter", "Kubernetes restart count for the container."),
    "cpu_usage_cores": ("gauge", "Container CPU usage in cores from the Metrics API."),
    "memory_working_set_bytes": ("gauge", "Container memory working set in bytes from the Metrics API."),
    "cpu_request_cores": ("gauge", "Container CPU request in cores, when configured."),
    "cpu_limit_cores": ("gauge", "Container CPU limit in cores, when configured."),
    "memory_request_bytes": ("gauge", "Container memory request in bytes, when configured."),
    "memory_limit_bytes": ("gauge", "Container memory limit in bytes, when configured."),
    "source_up": ("gauge", "Whether the latest list request for this Kubernetes source succeeded."),
}

QUANTITY = re.compile(r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))([eE][+-]?[0-9]+|[numkMGTPE]|[KMGTPE]i)?")
DECIMAL_EXPONENTS = dict(zip(("n", "u", "m", "", "k", "M", "G", "T", "P", "E"), (-9, -6, -3, 0, 3, 6, 9, 12, 15, 18)))
BINARY_FACTORS = {f"{unit}i": 1024**power for power, unit in enumerate("KMGTPE", 1)}


def quantity(value):
    if not isinstance(value, str) or not (match := QUANTITY.fullmatch(value)):
        return None
    number, suffix = Decimal(match[1]), match[2] or ""
    try:
        if suffix in BINARY_FACTORS:
            number *= BINARY_FACTORS[suffix]
        else:
            exponent = DECIMAL_EXPONENTS[suffix] if suffix in DECIMAL_EXPONENTS else int(suffix[1:])
            number = number.scaleb(exponent)
    except (DecimalException, ValueError):
        return None
    return number if number.is_finite() and number >= 0 else None


def label_value(value):
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def collect(namespace, pods, pod_metrics):
    samples = defaultdict(list)
    usage = {
        (pod["metadata"]["name"], container["name"]): container.get("usage", {})
        for pod in pod_metrics or []
        if pod["metadata"].get("namespace") == namespace
        for container in pod.get("containers", [])
    }
    for pod in pods or []:
        metadata = pod["metadata"]
        service = metadata.get("labels", {}).get(SERVICE_LABEL)
        if metadata.get("namespace") != namespace or service not in SERVICES:
            continue
        name = metadata["name"]
        labels = {"namespace": namespace, "service": service, "pod": name}
        status = pod.get("status", {})
        ready = any(c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", []))
        samples["ready"].append((labels, int(ready)))
        phase = status.get("phase")
        for option in PHASES:
            active = option == (phase if phase in PHASES else "Unknown")
            samples["phase"].append((dict(labels, phase=option), int(active)))
        if start := status.get("startTime"):
            timestamp = datetime.datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp()
            samples["start_time_seconds"].append((labels, timestamp))

        statuses = {c["name"]: c for c in status.get("containerStatuses", [])}
        for container in pod.get("spec", {}).get("containers", []):
            container_name = container["name"]
            container_labels = dict(labels, container=container_name)
            container_status = statuses.get(container_name, {})
            samples["container_ready"].append((container_labels, int(container_status.get("ready", False))))
            if (restarts := container_status.get("restartCount")) is not None:
                samples["restarts_total"].append((container_labels, restarts))

            measured = usage.get((name, container_name), {})
            resources = container.get("resources", {})
            for resource, metric in (("cpu", "cpu_usage_cores"), ("memory", "memory_working_set_bytes")):
                if (value := quantity(measured.get(resource))) is not None:
                    samples[metric].append((container_labels, value))
            for kind, field in (("request", "requests"), ("limit", "limits")):
                for resource, unit in (("cpu", "cores"), ("memory", "bytes")):
                    if (value := quantity(resources.get(field, {}).get(resource))) is not None:
                        samples[f"{resource}_{kind}_{unit}"].append((container_labels, value))

    for source, items in (("pods", pods), ("metrics_api", pod_metrics)):
        samples["source_up"].append(({"namespace": namespace, "source": source}, int(items is not None)))

    lines = []
    for suffix, (metric_type, help_text) in METRICS.items():
        if suffix not in samples:
            continue
        metric = f"demo_business_pod_{suffix}"
        lines.extend((f"# HELP {metric} {help_text}", f"# TYPE {metric} {metric_type}"))
        for labels, value in samples[suffix]:
            label_set = ",".join(f'{key}="{label_value(label)}"' for key, label in labels.items())
            lines.append(f"{metric}{{{label_set}}} {value}")
    return ("\n".join(lines) + "\n").encode()


class KubernetesAPI:
    def __init__(self):
        self.namespace = (SERVICE_ACCOUNT / "namespace").read_text().strip()
        self.context = ssl.create_default_context(cafile=SERVICE_ACCOUNT / "ca.crt")

    def list_pods(self, api):
        connection = http.client.HTTPSConnection("kubernetes.default.svc", timeout=1.5, context=self.context)
        try:
            token = (SERVICE_ACCOUNT / "token").read_text().strip()
            connection.request("GET", f"{api}/namespaces/{self.namespace}/pods?{SELECTOR}", headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
            })
            response = connection.getresponse()
            if response.status != 200:
                logging.warning("Kubernetes API %s: HTTP %s", api, response.status)
                return None
            items = json.load(response).get("items")
            if not isinstance(items, list):
                logging.warning("Kubernetes API %s: no items list in response", api)
                return None
            return items
        except (OSError, http.client.HTTPException, ValueError) as exc:
            logging.warning("Kubernetes API %s: %s", api, exc)
            return None
        finally:
            connection.close()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            content, content_type = b"ok\n", "text/plain; charset=utf-8"
        elif self.path == "/metrics":
            api = self.server.api
            pods = api.list_pods("/api/v1")
            pod_metrics = api.list_pods("/apis/metrics.k8s.io/v1beta1")
            content = collect(api.namespace, pods, pod_metrics)
            content_type = "text/plain; version=0.0.4; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format, *args):
        pass


def main():
    with ThreadingHTTPServer(("", 9108), Handler) as server:
        server.api = KubernetesAPI()
        server.serve_forever()


if __name__ == "__main__":
    main()
