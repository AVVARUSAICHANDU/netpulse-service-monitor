import http.server
import socket
import threading
import pytest
from fastapi.testclient import TestClient

from app.database import compute_percentile
from app.main import create_app


class _SwitchableHandler(http.server.BaseHTTPRequestHandler):
    status_code = 200

    def do_GET(self):
        self.send_response(self.__class__.status_code)
        self.end_headers()
        self.wfile.write(b"ok" if self.__class__.status_code == 200 else b"error")

    def log_message(self, format, *args):
        return


@pytest.fixture
def local_http_server():
    _SwitchableHandler.status_code = 200
    server = http.server.HTTPServer(("127.0.0.1", 0), _SwitchableHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}", _SwitchableHandler
    server.shutdown()
    server.server_close()


@pytest.fixture
def client(tmp_path):
    app = create_app(db_path=str(tmp_path / "test_netpulse.db"))
    return TestClient(app)


def test_dashboard_and_health(client):
    assert client.get("/health").status_code == 200
    dash = client.get("/")
    assert dash.status_code == 200
    assert "NetPulse" in dash.text


def test_percentile_calculation():
    assert compute_percentile([], 95) == 0.0
    assert compute_percentile([10.0, 20.0, 30.0, 40.0, 50.0], 50) == 30.0
    assert compute_percentile([10.0, 20.0, 30.0, 40.0, 100.0], 95) == 100.0


def test_create_list_and_delete_http_target(client):
    r = client.post("/api/targets", json={"name": "Payments API", "protocol": "http", "address": "http://127.0.0.1:9999/health"})
    assert r.status_code == 201
    tid = r.json()["id"]

    targets = client.get("/api/targets").json()
    assert len(targets) == 1
    assert targets[0]["stats"]["last_status"] == "pending"

    d = client.delete(f"/api/targets/{tid}")
    assert d.status_code == 204
    assert client.get("/api/targets").json() == []


def test_rejects_duplicate_target(client):
    payload = {"name": "Auth API", "protocol": "http", "address": "http://127.0.0.1:9999/health"}
    assert client.post("/api/targets", json=payload).status_code == 201
    assert client.post("/api/targets", json=payload).status_code == 409


def test_rejects_invalid_http_url(client):
    r = client.post("/api/targets", json={"name": "Bad URL", "protocol": "http", "address": "ftp://example.com"})
    assert r.status_code == 422


def test_rejects_tcp_target_without_port(client):
    r = client.post("/api/targets", json={"name": "DB Socket", "protocol": "tcp", "address": "127.0.0.1"})
    assert r.status_code == 422


def test_delete_missing_target_returns_404(client):
    assert client.delete("/api/targets/999").status_code == 404


def test_probe_missing_target_returns_404(client):
    assert client.post("/api/targets/999/probe").status_code == 404


def test_http_probe_healthy_target(client, local_http_server):
    url, _ = local_http_server
    tid = client.post("/api/targets", json={"name": "Local HTTP", "protocol": "http", "address": url}).json()["id"]
    res = client.post(f"/api/targets/{tid}/probe")
    assert res.status_code == 200
    body = res.json()
    assert body["probe"]["is_up"] == 1
    assert body["probe"]["status_code"] == 200
    assert body["stats"]["uptime_pct"] == 100.0
    assert body["stats"]["last_status"] == "up"


def test_http_probe_failure_creates_and_resolves_incident(client, local_http_server):
    url, handler = local_http_server
    tid = client.post("/api/targets", json={"name": "Flaky API", "protocol": "http", "address": url}).json()["id"]

    # Simulate outage (HTTP 503)
    handler.status_code = 503
    fail_res = client.post(f"/api/targets/{tid}/probe").json()
    assert fail_res["probe"]["is_up"] == 0
    assert fail_res["stats"]["last_status"] == "down"

    open_incidents = client.get("/api/incidents?status=open").json()
    assert len(open_incidents) == 1
    assert open_incidents[0]["status"] == "open"
    assert "503" in open_incidents[0]["reason"]

    # Simulate recovery (HTTP 200)
    handler.status_code = 200
    ok_res = client.post(f"/api/targets/{tid}/probe").json()
    assert ok_res["probe"]["is_up"] == 1
    assert ok_res["stats"]["uptime_pct"] == 50.0

    assert client.get("/api/incidents?status=open").json() == []
    resolved = client.get("/api/incidents?status=resolved").json()
    assert len(resolved) == 1
    assert resolved[0]["resolved_at"] is not None


def test_tcp_probe_open_port_succeeds(client, local_http_server):
    url, _ = local_http_server
    port = int(url.rsplit(":", 1)[1])
    tid = client.post("/api/targets", json={"name": "Local TCP", "protocol": "tcp", "address": "127.0.0.1", "port": port}).json()["id"]
    res = client.post(f"/api/targets/{tid}/probe")
    assert res.status_code == 200
    assert res.json()["probe"]["is_up"] == 1


def test_tcp_probe_closed_port_records_down_and_incident(client):
    # Bind an ephemeral socket and close it to get an unused port
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    closed_port = sock.getsockname()[1]
    sock.close()

    tid = client.post("/api/targets", json={"name": "Closed Port", "protocol": "tcp", "address": "127.0.0.1", "port": closed_port, "timeout_sec": 0.5}).json()["id"]
    res = client.post(f"/api/targets/{tid}/probe")
    assert res.status_code == 200
    assert res.json()["probe"]["is_up"] == 0
    assert len(client.get("/api/incidents?status=open").json()) == 1


def test_probe_all_and_summary_metrics(client, local_http_server):
    url, _ = local_http_server
    port = int(url.rsplit(":", 1)[1])
    client.post("/api/targets", json={"name": "HTTP OK", "protocol": "http", "address": url})
    client.post("/api/targets", json={"name": "TCP OK", "protocol": "tcp", "address": "127.0.0.1", "port": port})

    res = client.post("/api/probe-all")
    assert res.status_code == 200
    assert res.json()["probed_count"] == 2

    summary = client.get("/api/summary").json()
    assert summary["total_targets"] == 2
    assert summary["targets_up"] == 2
    assert summary["targets_down"] == 0
    assert summary["open_incidents"] == 0


def test_target_history_returns_ordered_checks(client, local_http_server):
    url, _ = local_http_server
    tid = client.post("/api/targets", json={"name": "History API", "protocol": "http", "address": url}).json()["id"]
    for _ in range(3):
        client.post(f"/api/targets/{tid}/probe")

    hist = client.get(f"/api/targets/{tid}/history").json()
    assert len(hist["history"]) == 3
    assert hist["stats"]["total_checks"] == 3
    assert hist["stats"]["p95_latency_ms"] >= 0.0
