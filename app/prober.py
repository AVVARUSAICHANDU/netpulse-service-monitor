import socket
import time
from dataclasses import dataclass
from typing import Optional

import httpx


@dataclass
class ProbeOutcome:
    is_up: bool
    latency_ms: float
    status_code: Optional[int] = None
    error_message: Optional[str] = None


def probe_http(url: str, timeout_sec: float = 3.0) -> ProbeOutcome:
    start = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout_sec, follow_redirects=True) as client:
            resp = client.get(url)
        latency_ms = (time.perf_counter() - start) * 1000.0
        is_up = 200 <= resp.status_code < 400
        err = None if is_up else f"Unexpected HTTP status {resp.status_code}"
        return ProbeOutcome(
            is_up=is_up,
            latency_ms=round(latency_ms, 2),
            status_code=resp.status_code,
            error_message=err,
        )
    except httpx.TimeoutException:
        latency_ms = (time.perf_counter() - start) * 1000.0
        return ProbeOutcome(is_up=False, latency_ms=round(latency_ms, 2), error_message="HTTP request timed out")
    except Exception as exc:
        latency_ms = (time.perf_counter() - start) * 1000.0
        return ProbeOutcome(is_up=False, latency_ms=round(latency_ms, 2), error_message=str(exc))


def probe_tcp(host: str, port: int, timeout_sec: float = 3.0) -> ProbeOutcome:
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout_sec):
            latency_ms = (time.perf_counter() - start) * 1000.0
            return ProbeOutcome(is_up=True, latency_ms=round(latency_ms, 2))
    except socket.timeout:
        latency_ms = (time.perf_counter() - start) * 1000.0
        return ProbeOutcome(is_up=False, latency_ms=round(latency_ms, 2), error_message="TCP connection timed out")
    except OSError as exc:
        latency_ms = (time.perf_counter() - start) * 1000.0
        return ProbeOutcome(is_up=False, latency_ms=round(latency_ms, 2), error_message=f"TCP error: {exc.strerror or exc}")


def run_probe(protocol: str, address: str, port: Optional[int], timeout_sec: float = 3.0) -> ProbeOutcome:
    if protocol == "http":
        return probe_http(address, timeout_sec=timeout_sec)
    if protocol == "tcp":
        if port is None:
            return ProbeOutcome(is_up=False, latency_ms=0.0, error_message="TCP target missing port")
        return probe_tcp(address, port, timeout_sec=timeout_sec)
    return ProbeOutcome(is_up=False, latency_ms=0.0, error_message=f"Unsupported protocol: {protocol}")
