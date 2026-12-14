"""Conector WB TokenPulse -> VPS OmniMesh Cloud Collector & Disjuntor de Custo (#17)."""
from __future__ import annotations

from datetime import datetime
import logging
from typing import Any

import httpx

from .db import get_conn

logger = logging.getLogger("wb_tokenpulse.vps_sync")


def read_today_tokenpulse_summary() -> dict[str, Any]:
    today_str = datetime.now().strftime("%Y-%m-%d")
    conn = get_conn()
    try:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS events_count,
                COALESCE(SUM(total_tokens), 0) AS total_tokens,
                COALESCE(SUM(cost_usd), 0.0) AS daily_cost_usd,
                COALESCE(SUM(saved_usd), 0.0) AS saved_usd
            FROM token_events
            WHERE local_date = ?
            """,
            (today_str,),
        ).fetchone()
        return {
            "local_date": today_str,
            "events_count": int(row["events_count"]) if row else 0,
            "total_tokens": int(row["total_tokens"]) if row else 0,
            "daily_cost_usd": round(float(row["daily_cost_usd"]) if row else 0.0, 6),
            "saved_usd": round(float(row["saved_usd"]) if row else 0.0, 6),
        }
    finally:
        conn.close()


def sync_tokenpulse_to_omnimesh(
    *,
    hub_base_url: str = "http://127.0.0.1:8091",
    hub_token: str = "",
) -> dict[str, Any]:
    summary = read_today_tokenpulse_summary()
    base = hub_base_url.rstrip("/")
    headers = {"Accept": "application/json"}
    if hub_token:
        headers["X-JV2-Token"] = hub_token

    payload = {
        "level": "ok" if summary["daily_cost_usd"] < 10.0 else "warn",
        "daily_cost_usd": summary["daily_cost_usd"],
        "total_tokens": summary["total_tokens"],
        "saved_usd": summary["saved_usd"],
        "events_count": summary["events_count"],
        "local_date": summary["local_date"],
    }
    try:
        with httpx.Client(timeout=10.0) as client:
            r_in = client.post(f"{base}/api/omnimesh/tokenpulse/ingest", headers=headers, json=payload)
            r_brk = client.get(f"{base}/api/omnimesh/tokenpulse/breaker", headers=headers)
        return {
            "ok": r_in.status_code == 200 and r_brk.status_code == 200,
            "ingest_status": r_in.status_code,
            "summary": summary,
            "breaker": r_brk.json() if r_brk.content else {},
        }
    except Exception as exc:
        logger.warning("Falha ao sincronizar WB TokenPulse com OmniMesh: %s", exc)
        return {"ok": False, "summary": summary, "error": str(exc)}
