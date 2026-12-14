from __future__ import annotations

import asyncio
import csv
import io
import json
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .alerts import (
    ack_alarms,
    evaluate_alarms,
    get_alarm_config,
    init_alarm_tables,
    trigger_test_alarm,
    update_alarm_config,
)
from .autopilot import evaluate_request_policy, record_proxy_or_ingest_event
from .brain_analytics import get_brain_and_sovereignty_report, save_digest_local_and_obsidian
from .collectors.disk_collector import (
    add_whitelist,
    get_disk_config,
    inspect_folder_deep,
    list_whitelist,
    open_folder_in_explorer,
    query_disk_dashboard,
    remove_whitelist,
    update_disk_config,
)
from .collectors.manager import telemetry_manager
from .config import DEFAULT_UPSTREAMS, STATIC_DIR
from .db import (
    get_autopilot_rules,
    get_conn,
    init_db,
    query_alerts,
    query_recent_events,
    query_summary,
    update_autopilot_rules,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    init_alarm_tables()
    # Run initial non-blocking scan & probe
    await telemetry_manager.run_probe_once()
    await telemetry_manager.run_scan_once()
    telemetry_manager.start()
    yield
    await telemetry_manager.stop()


app = FastAPI(title="WB TokenPulse", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class IngestPayload(BaseModel):
    app: str = "JV2"
    provider: str = "RWB"
    model: str = "unknown"
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    latency_ms: int = 0
    project: str = ""
    session_id: str = ""
    is_local: bool = False
    is_free_route: bool = False
    status: str = "ok"
    meta: Dict[str, Any] = {}


class McpIngestPayload(BaseModel):
    server_name: str
    tool_name: str
    app: str = "mcp-gateway"
    est_payload_tokens: int = 0
    latency_ms: int = 0


class DigestRequest(BaseModel):
    days: int = 1
    obsidian_token: str = ""


@app.get("/")
async def serve_index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def api_health():
    return {
        "status": "ok",
        "service": "WB TokenPulse",
        "last_scan_utc": telemetry_manager.last_scan_utc,
        "last_scan_added": telemetry_manager.last_scan_added,
    }


@app.get("/api/summary")
async def api_summary(days: int = Query(30, ge=0, le=3650), app_name: str = Query("all", alias="app")):
    data = await asyncio.to_thread(query_summary, days, app_name)
    data["services"] = telemetry_manager.services_status
    data["last_scan_utc"] = telemetry_manager.last_scan_utc
    return data


@app.get("/api/events")
async def api_events(
    limit: int = Query(100, ge=1, le=500),
    app_name: str = Query("all", alias="app"),
    model: str = Query("all"),
):
    return {"events": await asyncio.to_thread(query_recent_events, limit, app_name, model)}


@app.post("/api/scan")
async def api_scan_now():
    res = await telemetry_manager.run_scan_once()
    await telemetry_manager.run_probe_once()
    return res


@app.get("/api/services")
async def api_services():
    return {"services": await telemetry_manager.run_probe_once()}


@app.get("/api/autopilot/rules")
async def api_get_rules():
    return {
        "rules": await asyncio.to_thread(get_autopilot_rules),
        "alerts": await asyncio.to_thread(query_alerts, 40),
    }


@app.get("/api/alarms/status")
async def api_alarms_status(include_acked: bool = Query(False)):
    return await asyncio.to_thread(evaluate_alarms, include_acked)


@app.get("/api/alarms/config")
async def api_alarms_get_config():
    return {"config": await asyncio.to_thread(get_alarm_config)}


@app.put("/api/alarms/config")
async def api_alarms_put_config(request: Request):
    body = await request.json()
    updated = await asyncio.to_thread(update_alarm_config, body)
    return {"config": updated}


@app.post("/api/alarms/ack")
async def api_alarms_ack(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    alarm_key = body.get("alarm_key") if isinstance(body, dict) else None
    return await asyncio.to_thread(ack_alarms, alarm_key or None)


@app.post("/api/alarms/test")
async def api_alarms_test(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    level = str(body.get("level") or "yellow") if isinstance(body, dict) else "yellow"
    app_name = str(body.get("app") or "Codex Desktop") if isinstance(body, dict) else "Codex Desktop"
    category = str(body.get("category") or "token") if isinstance(body, dict) else "token"
    return await asyncio.to_thread(trigger_test_alarm, level, app_name, category)


# --- DiskPulse: Monitoramento de Espaço em Disco & Forensics de Agentes ---
@app.get("/api/disks/status")
async def api_disks_status(
    period: str = Query("today"),
    drive: str = Query("all"),
    severity: str = Query("all"),
    sort: str = Query("added_desc"),
    search: str = Query(""),
    include_parents: bool = Query(False),
    limit: int = Query(100, ge=1, le=300),
):
    return await asyncio.to_thread(
        query_disk_dashboard, period, drive, severity, sort, search, include_parents, limit
    )


@app.post("/api/disks/scan")
async def api_disks_scan(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    drives = body.get("drives") if isinstance(body, dict) else None
    if isinstance(drives, str) and drives.lower() != "all":
        drives = [drives]
    elif not isinstance(drives, list):
        drives = None
    return await telemetry_manager.run_disk_scan_once(target_drives=drives, trigger="manual")


@app.get("/api/disks/config")
async def api_disks_get_config():
    return {"config": await asyncio.to_thread(get_disk_config)}


@app.put("/api/disks/config")
async def api_disks_put_config(request: Request):
    body = await request.json()
    updated = await asyncio.to_thread(update_disk_config, body)
    return {"config": updated}


@app.get("/api/disks/inspect")
async def api_disks_inspect(path: str = Query(..., min_length=1)):
    return await asyncio.to_thread(inspect_folder_deep, path)


@app.post("/api/disks/open-folder")
async def api_disks_open_folder(request: Request):
    body = await request.json()
    fpath = str(body.get("path") or "") if isinstance(body, dict) else ""
    if not fpath:
        raise HTTPException(status_code=400, detail="Caminho não informado.")
    return await asyncio.to_thread(open_folder_in_explorer, fpath)


@app.get("/api/disks/whitelist")
async def api_disks_whitelist_list():
    return {"items": await asyncio.to_thread(list_whitelist)}


@app.post("/api/disks/whitelist")
async def api_disks_whitelist_add(request: Request):
    body = await request.json()
    fpath = str(body.get("folder_path") or "") if isinstance(body, dict) else ""
    if not fpath:
        raise HTTPException(status_code=400, detail="folder_path obrigatório.")
    note = str(body.get("note") or "")
    wl_bytes = int(body.get("whitelisted_bytes") or 0)
    return await asyncio.to_thread(add_whitelist, fpath, note, wl_bytes)


@app.delete("/api/disks/whitelist")
async def api_disks_whitelist_delete(path: str = Query(..., min_length=1)):
    return await asyncio.to_thread(remove_whitelist, path)


@app.put("/api/autopilot/rules")
async def api_put_rules(request: Request):
    body = await request.json()
    updated = await asyncio.to_thread(update_autopilot_rules, body)
    return {"rules": updated}


@app.post("/api/autopilot/simulate")
async def api_simulate_autopilot(request: Request):
    body = await request.json()
    res = await asyncio.to_thread(
        evaluate_request_policy,
        str(body.get("app") or "JV2"),
        str(body.get("model") or "claude-opus-4-5"),
        int(body.get("est_input_tokens") or 1000),
    )
    return res


@app.get("/api/brain")
async def api_brain(days: int = Query(30, ge=1, le=365)):
    return await asyncio.to_thread(get_brain_and_sovereignty_report, days)


@app.post("/api/brain/digest")
async def api_brain_digest(req: DigestRequest):
    return await save_digest_local_and_obsidian(days=req.days, obsidian_token=req.obsidian_token)


@app.post("/api/ingest")
async def api_ingest(payload: IngestPayload):
    ev = await asyncio.to_thread(
        record_proxy_or_ingest_event,
        app_name=payload.app,
        provider=payload.provider,
        model=payload.model,
        input_tokens=payload.input_tokens,
        output_tokens=payload.output_tokens,
        cache_read_tokens=payload.cache_read_tokens,
        cache_write_tokens=payload.cache_write_tokens,
        reasoning_tokens=payload.reasoning_tokens,
        latency_ms=payload.latency_ms,
        project=payload.project,
        session_id=payload.session_id,
        source="direct_ingest",
        is_local=payload.is_local,
        is_free_route=payload.is_free_route,
        status=payload.status,
        meta=payload.meta,
    )
    await telemetry_manager.broadcast("live_event", ev)
    return {"ok": True, "event": ev}


@app.post("/api/ingest/mcp")
async def api_ingest_mcp(payload: McpIngestPayload):
    now = datetime.now(timezone.utc)
    conn = get_conn()
    try:
        conn.execute(
            """
            INSERT INTO mcp_tool_events (ts_utc, ts_epoch, server_name, tool_name, app, est_payload_tokens, latency_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now.isoformat(),
                now.timestamp(),
                payload.server_name,
                payload.tool_name,
                payload.app,
                payload.est_payload_tokens,
                payload.latency_ms,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True}


@app.get("/api/export/csv")
async def api_export_csv(limit: int = Query(2000, ge=1, le=20000)):
    rows = await asyncio.to_thread(query_recent_events, limit, "all", "all")
    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=wb-tokenpulse-export.csv"},
    )


@app.get("/api/stream")
async def api_stream(request: Request):
    q = telemetry_manager.subscribe()

    async def event_gen():
        try:
            yield f"event: hello\ndata: {json.dumps({'ok': True})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=20.0)
                    yield f"event: {msg['type']}\ndata: {json.dumps(msg['data'], ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield "event: ping\ndata: {}\n\n"
        finally:
            telemetry_manager.unsubscribe(q)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


# Transparent OpenAI-compatible Autopilot Mirror Proxy (/v1/chat/completions)
@app.post("/v1/chat/completions")
async def proxy_chat_completions(request: Request):
    body = await request.json()
    app_name = request.headers.get("X-WB-App", "RWB-Proxy-Client")
    project = request.headers.get("X-WB-Project", "")
    upstream_key = request.headers.get("X-WB-Upstream", "rwb").lower()
    requested_model = str(body.get("model") or "unknown")

    decision = await asyncio.to_thread(evaluate_request_policy, app_name, requested_model)
    if decision["action"] == "block":
        return JSONResponse(
            status_code=429,
            content={"error": {"message": decision["reason"], "type": "tokenpulse_circuit_breaker"}},
        )

    if decision["action"] == "downgrade":
        body["model"] = decision["target_model"]
        upstream_base = decision["target_upstream"]
    else:
        upstream_base = DEFAULT_UPSTREAMS.get(upstream_key, DEFAULT_UPSTREAMS["rwb"])

    target_url = f"{upstream_base.rstrip('/')}/v1/chat/completions"
    fwd_headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() in ("authorization", "content-type")
    }
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(target_url, json=body, headers=fwd_headers)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Falha ao encaminhar para {target_url}: {e}")

    latency_ms = int((time.perf_counter() - t0) * 1000)
    try:
        data = resp.json()
    except Exception:
        return JSONResponse(status_code=resp.status_code, content={"raw": resp.text})

    usage = data.get("usage") if isinstance(data, dict) else None
    if isinstance(usage, dict):
        inp = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        out = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        cr = int(usage.get("cache_read_input_tokens") or 0)
        cw = int(usage.get("cache_creation_input_tokens") or 0)
        ev = await asyncio.to_thread(
            record_proxy_or_ingest_event,
            app_name=app_name,
            provider=upstream_key.upper(),
            model=str(data.get("model") or body.get("model") or requested_model),
            input_tokens=inp,
            output_tokens=out,
            cache_read_tokens=cr,
            cache_write_tokens=cw,
            latency_ms=latency_ms,
            project=project,
            source="tokenpulse_proxy",
            is_local=(upstream_key in ("local", "ollama")),
            is_free_route=(upstream_key == "freellmapi"),
            status="ok" if resp.status_code == 200 else f"http_{resp.status_code}",
            meta={"autopilot_action": decision["action"], "requested_model": requested_model},
        )
        await telemetry_manager.broadcast("live_event", ev)

    return JSONResponse(status_code=resp.status_code, content=data)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
