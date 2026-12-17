import re
import sqlite3
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, model_validator

from app.database import MonitorDatabase
from app.prober import run_probe


HTTP_URL_RE = re.compile(r"^https?://[A-Za-z0-9._:-]+(/.*)?$")
HOST_RE = re.compile(r"^[A-Za-z0-9.-]+$")


class TargetCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    protocol: Literal["http", "tcp"]
    address: str = Field(..., min_length=3, max_length=255)
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    timeout_sec: float = Field(default=3.0, ge=0.2, le=15.0)

    @model_validator(mode="after")
    def validate_protocol_fields(self):
        addr = self.address.strip()
        if self.protocol == "http":
            if not HTTP_URL_RE.match(addr):
                raise ValueError("HTTP target address must start with http:// or https://")
            self.port = None
        else:
            if not HOST_RE.match(addr):
                raise ValueError("TCP target address must be a valid hostname or IP")
            if self.port is None:
                raise ValueError("TCP target requires a port between 1 and 65535")
        self.address = addr
        return self


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>NetPulse — Service Health & Latency Monitor</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; margin: 0; background: #f4f6f9; color: #1f2937; }
    header { background: #14365d; color: #fff; padding: 16px 24px; display: flex; justify-content: space-between; align-items: center; }
    main { max-width: 1040px; margin: 24px auto; padding: 0 16px; }
    .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 20px; }
    .card { background: #fff; border-radius: 8px; padding: 16px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }
    .kpi-label { font-size: 12px; color: #6b7280; text-transform: uppercase; }
    .kpi-val { font-size: 26px; font-weight: 700; margin-top: 4px; color: #14365d; }
    .badge { padding: 3px 8px; border-radius: 12px; font-size: 12px; font-weight: 600; text-transform: uppercase; }
    .up { background: #dcfce7; color: #166534; }
    .down { background: #fee2e2; color: #991b1b; }
    .pending { background: #e5e7eb; color: #374151; }
    table { width: 100%; border-collapse: collapse; margin-top: 10px; }
    th, td { text-align: left; padding: 10px 8px; border-bottom: 1px solid #e5e7eb; font-size: 14px; }
    button { background: #14365d; color: #fff; border: none; border-radius: 6px; padding: 8px 14px; cursor: pointer; font-size: 13px; }
    button:hover { background: #1d4ed8; }
    form { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
    input, select { padding: 8px; border: 1px solid #d1d5db; border-radius: 6px; font-size: 13px; }
  </style>
</head>
<body>
  <header>
    <div><strong>NetPulse</strong> — Service Health &amp; Latency Monitor</div>
    <button onclick="probeAll()">Probe All Targets</button>
  </header>
  <main>
    <div class="kpis" id="kpis"></div>
    <div class="card" style="margin-bottom:16px;">
      <strong>Add Endpoint Target</strong>
      <form id="addForm">
        <input id="name" placeholder="Service Name (e.g. Auth API)" required />
        <select id="protocol">
          <option value="http">HTTP</option>
          <option value="tcp">TCP</option>
        </select>
        <input id="address" placeholder="https://example.com or 127.0.0.1" required style="flex:1;min-width:220px;" />
        <input id="port" type="number" placeholder="Port (TCP only)" style="width:120px;" />
        <button type="submit">Add Target</button>
      </form>
    </div>
    <div class="card" style="margin-bottom:16px;">
      <strong>Monitored Targets</strong>
      <table>
        <thead><tr><th>Service</th><th>Target</th><th>Status</th><th>Uptime</th><th>Avg / P95 Latency</th><th>Action</th></tr></thead>
        <tbody id="targetsBody"></tbody>
      </table>
    </div>
    <div class="card">
      <strong>Recent Incidents</strong>
      <table>
        <thead><tr><th>Service</th><th>Status</th><th>Reason</th><th>Started</th><th>Resolved</th></tr></thead>
        <tbody id="incidentsBody"></tbody>
      </table>
    </div>
  </main>
  <script>
    async function loadAll() {
      const [sum, targets, incidents] = await Promise.all([
        fetch('/api/summary').then(r => r.json()),
        fetch('/api/targets').then(r => r.json()),
        fetch('/api/incidents').then(r => r.json())
      ]);
      document.getElementById('kpis').innerHTML = `
        <div class="card"><div class="kpi-label">Total Targets</div><div class="kpi-val">${sum.total_targets}</div></div>
        <div class="card"><div class="kpi-label">Healthy (Up)</div><div class="kpi-val">${sum.targets_up}</div></div>
        <div class="card"><div class="kpi-label">Down</div><div class="kpi-val">${sum.targets_down}</div></div>
        <div class="card"><div class="kpi-label">Open Incidents</div><div class="kpi-val">${sum.open_incidents}</div></div>`;
      document.getElementById('targetsBody').innerHTML = targets.map(t => `
        <tr>
          <td><strong>${t.name}</strong></td>
          <td>${t.protocol.toUpperCase()} ${t.address}${t.port ? ':' + t.port : ''}</td>
          <td><span class="badge ${t.stats.last_status}">${t.stats.last_status}</span></td>
          <td>${t.stats.uptime_pct !== null ? t.stats.uptime_pct + '%' : '—'}</td>
          <td>${t.stats.avg_latency_ms !== null ? t.stats.avg_latency_ms + ' ms / ' + t.stats.p95_latency_ms + ' ms' : '—'}</td>
          <td><button onclick="probeOne(${t.id})">Probe</button></td>
        </tr>`).join('') || '<tr><td colspan="6">No targets added yet.</td></tr>';
      document.getElementById('incidentsBody').innerHTML = incidents.map(i => `
        <tr>
          <td>${i.target_name}</td>
          <td><span class="badge ${i.status === 'open' ? 'down' : 'up'}">${i.status}</span></td>
          <td>${i.reason}</td>
          <td>${i.started_at}</td>
          <td>${i.resolved_at || 'Ongoing'}</td>
        </tr>`).join('') || '<tr><td colspan="5">No incidents recorded.</td></tr>';
    }
    async function probeOne(id) { await fetch('/api/targets/' + id + '/probe', { method: 'POST' }); loadAll(); }
    async function probeAll() { await fetch('/api/probe-all', { method: 'POST' }); loadAll(); }
    document.getElementById('addForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const protocol = document.getElementById('protocol').value;
      const portVal = document.getElementById('port').value;
      await fetch('/api/targets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: document.getElementById('name').value,
          protocol,
          address: document.getElementById('address').value,
          port: protocol === 'tcp' && portVal ? Number(portVal) : null
        })
      });
      e.target.reset();
      loadAll();
    });
    loadAll();
  </script>
</body>
</html>
"""


def create_app(db_path: Optional[str] = None) -> FastAPI:
    app = FastAPI(
        title="NetPulse — Service Health & Latency Monitor",
        version="1.0.0",
        description="Endpoint health monitoring service supporting HTTP/TCP probes, uptime & p95 latency metrics, incident lifecycle tracking, and a live status dashboard.",
    )
    db = MonitorDatabase(db_path=db_path)
    app.state.db = db

    @app.get("/", response_class=HTMLResponse)
    def dashboard():
        return DASHBOARD_HTML

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "netpulse-service-monitor"}

    @app.post("/api/targets", status_code=status.HTTP_201_CREATED)
    def create_target(body: TargetCreate):
        try:
            return db.create_target(
                name=body.name,
                protocol=body.protocol,
                address=body.address,
                port=body.port,
                timeout_sec=body.timeout_sec,
            )
        except sqlite3.IntegrityError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This target endpoint is already registered",
            )

    @app.get("/api/targets")
    def list_targets():
        return db.list_targets()

    @app.delete("/api/targets/{target_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_target(target_id: int):
        if not db.delete_target(target_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target not found")

    @app.post("/api/targets/{target_id}/probe")
    def probe_target(target_id: int):
        target = db.get_target(target_id)
        if not target:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target not found")
        outcome = run_probe(
            protocol=target["protocol"],
            address=target["address"],
            port=target["port"],
            timeout_sec=target["timeout_sec"],
        )
        record = db.record_probe(
            target_id=target_id,
            is_up=outcome.is_up,
            latency_ms=outcome.latency_ms,
            status_code=outcome.status_code,
            error_message=outcome.error_message,
        )
        return {"probe": record, "stats": db.get_target_stats(target_id)}

    @app.post("/api/probe-all")
    def probe_all():
        results = []
        for target in db.list_targets():
            outcome = run_probe(
                protocol=target["protocol"],
                address=target["address"],
                port=target["port"],
                timeout_sec=target["timeout_sec"],
            )
            record = db.record_probe(
                target_id=target["id"],
                is_up=outcome.is_up,
                latency_ms=outcome.latency_ms,
                status_code=outcome.status_code,
                error_message=outcome.error_message,
            )
            results.append({"target_id": target["id"], "name": target["name"], "probe": record})
        return {"probed_count": len(results), "results": results}

    @app.get("/api/targets/{target_id}/history")
    def target_history(target_id: int, limit: int = Query(default=25, ge=1, le=200)):
        if not db.get_target(target_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target not found")
        return {
            "target_id": target_id,
            "stats": db.get_target_stats(target_id),
            "history": db.get_probe_history(target_id, limit=limit),
        }

    @app.get("/api/incidents")
    def list_incidents(status_filter: Optional[Literal["open", "resolved"]] = Query(default=None, alias="status")):
        return db.list_incidents(status_filter=status_filter)

    @app.get("/api/summary")
    def summary():
        return db.get_summary()

    return app


app = create_app()
