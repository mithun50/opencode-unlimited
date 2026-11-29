"""FastAPI web dashboard for opencode-unlimited."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Embedded single-page dashboard HTML
# ---------------------------------------------------------------------------

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>OpenCode Unlimited Dashboard</title>
<style>
  :root {
    --bg: #0d1117;
    --surface: #161b22;
    --surface2: #21262d;
    --border: #30363d;
    --text: #c9d1d9;
    --text-dim: #8b949e;
    --accent: #58a6ff;
    --green: #3fb950;
    --red: #f85149;
    --yellow: #d29922;
    --purple: #bc8cff;
    --radius: 8px;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, monospace;
    min-height: 100vh;
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 16px 24px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
  }
  header h1 { font-size: 1.25rem; color: var(--accent); }
  header .pill {
    font-size: 0.75rem;
    padding: 3px 10px;
    border-radius: 999px;
    background: var(--surface2);
    color: var(--text-dim);
  }
  .container { max-width: 1200px; margin: 0 auto; padding: 24px; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
  @media (max-width: 768px) { .grid { grid-template-columns: 1fr; } }
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 20px;
  }
  .card h2 {
    font-size: 0.85rem;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--text-dim);
    margin-bottom: 16px;
  }
  .stat-row { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }
  .stat-label { color: var(--text-dim); font-size: 0.875rem; }
  .stat-value { font-weight: 600; font-size: 0.875rem; }
  .badge {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 4px;
    font-size: 0.75rem;
    font-weight: 600;
  }
  .badge-green { background: rgba(63,185,80,0.15); color: var(--green); }
  .badge-red { background: rgba(248,81,73,0.15); color: var(--red); }
  .badge-yellow { background: rgba(210,153,34,0.15); color: var(--yellow); }
  .badge-blue { background: rgba(88,166,255,0.15); color: var(--accent); }
  table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
  th { text-align: left; padding: 8px 12px; color: var(--text-dim); font-weight: 500;
       border-bottom: 1px solid var(--border); }
  td { padding: 8px 12px; border-bottom: 1px solid var(--border); }
  tr:last-child td { border-bottom: none; }
  .btn {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 8px 16px; border-radius: 6px; border: 1px solid var(--border);
    background: var(--surface2); color: var(--text); cursor: pointer;
    font-size: 0.85rem; transition: background 0.15s;
  }
  .btn:hover { background: var(--border); }
  .btn-primary { background: var(--accent); border-color: var(--accent); color: #000; }
  .btn-primary:hover { opacity: 0.85; }
  .btn-danger { background: rgba(248,81,73,0.15); border-color: var(--red); color: var(--red); }
  .actions { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 16px; }
  .log-box {
    background: #000;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 12px;
    font-family: monospace;
    font-size: 0.75rem;
    color: #a3e635;
    max-height: 300px;
    overflow-y: auto;
    white-space: pre-wrap;
    word-break: break-all;
  }
  #refresh-indicator {
    font-size: 0.75rem;
    color: var(--text-dim);
  }
  .full-width { grid-column: 1 / -1; }
  .event-row { display: flex; gap: 10px; align-items: flex-start; padding: 6px 0; border-bottom: 1px solid var(--border); }
  .event-time { color: var(--text-dim); font-size: 0.75rem; white-space: nowrap; }
  .event-msg { font-size: 0.85rem; }
</style>
</head>
<body>
<header>
  <h1>OpenCode Unlimited</h1>
  <div style="display:flex;gap:12px;align-items:center">
    <span id="refresh-indicator">Refreshing...</span>
    <span class="pill" id="uptime-pill">--</span>
  </div>
</header>
<div class="container">
  <div class="grid">

    <!-- Status card -->
    <div class="card">
      <h2>Proxy Status</h2>
      <div class="stat-row">
        <span class="stat-label">Proxy Running</span>
        <span class="stat-value" id="proxy-running">--</span>
      </div>
      <div class="stat-row">
        <span class="stat-label">Current Lane</span>
        <span class="stat-value" id="current-lane">--</span>
      </div>
      <div class="stat-row">
        <span class="stat-label">Total Requests</span>
        <span class="stat-value" id="total-requests">--</span>
      </div>
      <div class="stat-row">
        <span class="stat-label">Rate-Limit Events (1h)</span>
        <span class="stat-value" id="rl-events">--</span>
      </div>
      <div class="actions">
        <button class="btn btn-primary" onclick="rotateLane()">Rotate Lane</button>
        <button class="btn" onclick="rotateAccount()">Rotate Account</button>
      </div>
    </div>

    <!-- Active account card -->
    <div class="card">
      <h2>Active Account</h2>
      <div class="stat-row">
        <span class="stat-label">Account ID</span>
        <span class="stat-value" id="acc-id">--</span>
      </div>
      <div class="stat-row">
        <span class="stat-label">Token</span>
        <span class="stat-value" id="acc-token">--</span>
      </div>
      <div class="stat-row">
        <span class="stat-label">Rate Limited</span>
        <span class="stat-value" id="acc-rl">--</span>
      </div>
      <div class="stat-row">
        <span class="stat-label">Pool Size</span>
        <span class="stat-value" id="acc-pool-size">--</span>
      </div>
    </div>

    <!-- Lanes card -->
    <div class="card full-width">
      <h2>Egress Lanes</h2>
      <table>
        <thead>
          <tr><th>Lane</th><th>Healthy</th><th>Fail Count</th><th>Last Checked</th></tr>
        </thead>
        <tbody id="lanes-tbody">
          <tr><td colspan="4" style="color:var(--text-dim)">Loading...</td></tr>
        </tbody>
      </table>
    </div>

    <!-- Rate limit events -->
    <div class="card">
      <h2>Rate-Limit Events</h2>
      <div id="rl-events-list" style="max-height:220px;overflow-y:auto">
        <span style="color:var(--text-dim);font-size:0.85rem">No events yet</span>
      </div>
    </div>

    <!-- Accounts -->
    <div class="card">
      <h2>All Accounts</h2>
      <table>
        <thead>
          <tr><th>ID</th><th>Token</th><th>Active</th><th>Rate-Ltd</th></tr>
        </thead>
        <tbody id="accounts-tbody">
          <tr><td colspan="4" style="color:var(--text-dim)">Loading...</td></tr>
        </tbody>
      </table>
    </div>

    <!-- Logs -->
    <div class="card full-width">
      <h2>Recent Logs</h2>
      <div class="log-box" id="log-box">Loading...</div>
    </div>

  </div>
</div>

<script>
  const $ = id => document.getElementById(id);

  function badge(text, type) {
    return `<span class="badge badge-${type}">${text}</span>`;
  }

  async function fetchStatus() {
    try {
      const r = await fetch('/api/status');
      const d = await r.json();

      // Proxy status
      $('proxy-running').innerHTML = d.proxy_running
        ? badge('Running', 'green') : badge('Stopped', 'red');
      $('current-lane').innerHTML = badge(d.current_lane || 'DIRECT', 'blue');
      $('total-requests').textContent = d.total_requests ?? '--';
      $('rl-events').textContent = d.rate_limit_event_count ?? 0;

      // Active account
      const acc = d.active_account;
      if (acc) {
        $('acc-id').textContent = acc.id ? acc.id.slice(0,8) + '...' : '--';
        $('acc-token').textContent = acc.token_masked ?? '--';
        $('acc-rl').innerHTML = acc.rate_limited
          ? badge('YES', 'red') : badge('No', 'green');
      }
      $('acc-pool-size').textContent = d.pool_size ?? '--';

      // Lanes
      const lanesBody = $('lanes-tbody');
      if (d.lanes && d.lanes.length) {
        lanesBody.innerHTML = d.lanes.map(l => `
          <tr>
            <td>${l.lane}</td>
            <td>${l.healthy ? badge('OK','green') : badge('DOWN','red')}</td>
            <td>${l.fail_count}</td>
            <td>${l.last_checked ?? '--'}</td>
          </tr>`).join('');
      }

      // Rate limit events
      const rlList = $('rl-events-list');
      if (d.rate_limit_events && d.rate_limit_events.length) {
        rlList.innerHTML = d.rate_limit_events.slice(-20).reverse().map(e => `
          <div class="event-row">
            <span class="event-time">${e.time ?? ''}</span>
            <span class="event-msg">${e.message ?? JSON.stringify(e)}</span>
          </div>`).join('');
      }

      // Accounts table
      const accBody = $('accounts-tbody');
      if (d.accounts && d.accounts.length) {
        accBody.innerHTML = d.accounts.map(a => `
          <tr>
            <td style="font-family:monospace">${(a.id||'').slice(0,8)}...</td>
            <td style="font-family:monospace">${a.token_masked ?? '--'}</td>
            <td>${a.active ? badge('YES','green') : ''}</td>
            <td>${a.rate_limited ? badge('YES','red') : badge('No','green')}</td>
          </tr>`).join('');
      }

      $('refresh-indicator').textContent = 'Last updated: ' + new Date().toLocaleTimeString();
    } catch(e) {
      $('refresh-indicator').textContent = 'Error: ' + e.message;
    }
  }

  async function fetchLogs() {
    try {
      const r = await fetch('/api/logs');
      const d = await r.json();
      $('log-box').textContent = (d.lines || []).join('\\n') || '(no logs)';
      $('log-box').scrollTop = $('log-box').scrollHeight;
    } catch(e) {}
  }

  async function rotateLane() {
    await fetch('/api/rotate', {method:'POST'});
    fetchStatus();
  }

  async function rotateAccount() {
    await fetch('/api/accounts/rotate', {method:'POST'});
    fetchStatus();
  }

  fetchStatus();
  fetchLogs();
  setInterval(fetchStatus, 5000);
  setInterval(fetchLogs, 10000);
</script>
</body>
</html>
"""


def create_app(proxy_chain, zen_guard, account_pool, config):  # noqa: ANN001
    """Create and return the FastAPI dashboard application.

    Parameters
    ----------
    proxy_chain:
        ProxyChain instance (may be None when running standalone).
    zen_guard:
        ZenGuard instance (may be None).
    account_pool:
        AccountPool instance.
    config:
        OCUConfig instance.

    Returns
    -------
    FastAPI application.
    """
    try:
        from fastapi import FastAPI, Request
        from fastapi.responses import HTMLResponse, JSONResponse
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "FastAPI is required for the dashboard. Install it with: pip install fastapi uvicorn"
        ) from exc

    import datetime as _dt

    app = FastAPI(title="OpenCode Unlimited Dashboard", version="0.1.0")

    # Keep a small ring-buffer of rate-limit events
    _rl_events: list[dict] = []
    _total_requests: int = 0

    # Attach references so external code can mutate them
    app.state.proxy_chain = proxy_chain
    app.state.zen_guard = zen_guard
    app.state.account_pool = account_pool
    app.state.config = config
    app.state.rl_events = _rl_events

    # ------------------------------------------------------------------
    # Routes
    # ------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    async def root() -> HTMLResponse:
        return HTMLResponse(DASHBOARD_HTML)

    @app.get("/api/status")
    async def api_status() -> JSONResponse:
        pc = app.state.proxy_chain
        ap = app.state.account_pool
        active = ap.get_active() if ap else None

        lanes_data: list[dict] = []
        current_lane = "DIRECT"
        if pc:
            current_lane = pc.current_lane.name if hasattr(pc.current_lane, "name") else str(pc.current_lane)
            for ls in getattr(pc, "_lanes", {}).values():
                lanes_data.append({
                    "lane": ls.lane.name if hasattr(ls.lane, "name") else str(ls.lane),
                    "healthy": ls.healthy,
                    "fail_count": ls.fail_count,
                    "last_checked": ls.last_checked.isoformat() if ls.last_checked else None,
                })

        accounts_data: list[dict] = []
        pool_size = 0
        if ap:
            pool_size = len(ap)
            for acc in getattr(ap, "_accounts", []):
                accounts_data.append({
                    "id": acc.id,
                    "token_masked": acc.masked_token(),
                    "active": acc.active,
                    "rate_limited": acc.rate_limited,
                })

        rl_events = list(app.state.rl_events)[-100:]

        return JSONResponse({
            "proxy_running": pc is not None,
            "current_lane": current_lane,
            "total_requests": _total_requests,
            "rate_limit_event_count": len(rl_events),
            "rate_limit_events": rl_events,
            "active_account": {
                "id": active.id if active else None,
                "token_masked": active.masked_token() if active else None,
                "rate_limited": active.rate_limited if active else None,
            },
            "pool_size": pool_size,
            "lanes": lanes_data,
            "accounts": accounts_data,
        })

    @app.post("/api/rotate")
    async def api_rotate() -> JSONResponse:
        pc = app.state.proxy_chain
        if pc:
            new_lane = pc.rotate()
            return JSONResponse({"ok": True, "new_lane": str(new_lane)})
        return JSONResponse({"ok": False, "error": "No proxy chain available"}, status_code=503)

    @app.post("/api/config")
    async def api_config_update(request: Request) -> JSONResponse:
        body = await request.json()
        cfg = app.state.config
        updated: list[str] = []
        for key, value in body.items():
            if hasattr(cfg, key):
                setattr(cfg, key, value)
                updated.append(key)
        from opencode_unlimited.config import save_config
        save_config(cfg)
        return JSONResponse({"ok": True, "updated": updated})

    @app.get("/api/logs")
    async def api_logs() -> JSONResponse:
        from opencode_unlimited.constants import LOG_FILE
        lines: list[str] = []
        if LOG_FILE.exists():
            try:
                text = LOG_FILE.read_text(encoding="utf-8", errors="replace")
                lines = text.splitlines()[-100:]
            except OSError:
                pass
        return JSONResponse({"lines": lines})

    @app.get("/api/accounts")
    async def api_accounts() -> JSONResponse:
        ap = app.state.account_pool
        if not ap:
            return JSONResponse({"accounts": []})
        accounts_data = []
        for acc in getattr(ap, "_accounts", []):
            accounts_data.append({
                "id": acc.id,
                "token_masked": acc.masked_token(),
                "active": acc.active,
                "rate_limited": acc.rate_limited,
                "last_used": acc.last_used.isoformat() if acc.last_used else None,
            })
        return JSONResponse({"accounts": accounts_data})

    @app.post("/api/accounts/rotate")
    async def api_accounts_rotate() -> JSONResponse:
        ap = app.state.account_pool
        if not ap:
            return JSONResponse({"ok": False, "error": "No account pool"}, status_code=503)
        new_acc = ap.rotate()
        if new_acc:
            return JSONResponse({"ok": True, "new_account_id": new_acc.id})
        return JSONResponse({"ok": False, "error": "No healthy accounts available"}, status_code=503)

    return app


def run_dashboard(app, port: int = 7979) -> None:  # noqa: ANN001
    """Run the dashboard using uvicorn.

    Parameters
    ----------
    app:
        FastAPI application returned by ``create_app``.
    port:
        TCP port to listen on (default: 7979).
    """
    try:
        import uvicorn
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "uvicorn is required to run the dashboard. Install it with: pip install uvicorn"
        ) from exc

    logger.info("Starting dashboard on http://0.0.0.0:%d", port)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")
