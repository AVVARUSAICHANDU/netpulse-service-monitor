# NetPulse — Service Health & Latency Monitor

A lightweight Python/FastAPI service monitor for tracking HTTP and TCP endpoint availability, latency (average and p95), uptime percentages, and automatic outage incident lifecycles through a clean single-page status dashboard.

## Key Features
- **HTTP & TCP Probing:** Checks HTTP endpoints (2xx/3xx health validation, timeout handling) and TCP sockets with millisecond latency tracking.
- **Uptime & Latency Metrics:** Persists probe history in SQLite and computes rolling uptime %, average latency, and p95 latency per target.
- **Automatic Incident Lifecycle:** Opens an incident automatically on endpoint failure and resolves it with a timestamp when the service recovers.
- **Simple Status Dashboard:** Responsive web UI at `/` for adding targets, triggering on-demand probes, and inspecting open or resolved incidents.

## Quick Start (Local)
```bash
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8001
```
Open the dashboard at `http://localhost:8001` or Swagger UI at `http://localhost:8001/docs`.

## Run with Docker
```bash
docker compose up --build
```

## Run Automated Tests
```bash
pytest -v
```
