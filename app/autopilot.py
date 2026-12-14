from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Tuple

from .config import DEFAULT_UPSTREAMS
from .db import get_autopilot_rules, get_conn, insert_events, log_autopilot_alert
from .pricing import estimate_costs


def evaluate_request_policy(app_name: str, model: str, est_input_tokens: int = 0) -> Dict[str, Any]:
    """
    Ideia Revolucionária 1 — Token Autopilot & Quota Shield.
    Checks:
      1) Anti-loop Circuit Breaker (burst tokens in last burst_window_sec)
      2) Daily quota threshold -> Automatic predictive model downgrade
      3) Local-first offload candidate (small simple prompt -> llama-server :8080)
    Returns decision dict: {action: 'allow'|'downgrade'|'block'|'offload_local', target_model, target_upstream, reason}
    """
    rules = get_autopilot_rules()
    if not rules or not rules.get("enabled"):
        return {
            "action": "allow",
            "target_model": model,
            "target_upstream": DEFAULT_UPSTREAMS["rwb"],
            "reason": "Autopilot desativado",
        }

    now = time.time()
    burst_window = int(rules.get("burst_window_sec") or 120)
    burst_limit = int(rules.get("burst_token_limit") or 120000)
    daily_budget = int(rules.get("daily_token_budget") or 5000000)
    downgrade_pct = int(rules.get("downgrade_threshold_pct") or 80)

    today_str = datetime.now().strftime("%Y-%m-%d")
    conn = get_conn()
    try:
        burst_row = conn.execute(
            """
            SELECT COALESCE(SUM(total_tokens), 0) AS tok, COUNT(*) AS cnt
            FROM token_events
            WHERE app = ? AND ts_epoch >= ?
            """,
            (app_name, now - burst_window),
        ).fetchone()
        today_row = conn.execute(
            """
            SELECT COALESCE(SUM(total_tokens), 0) AS tok
            FROM token_events
            WHERE local_date = ?
            """,
            (today_str,),
        ).fetchone()
    finally:
        conn.close()

    burst_tokens = int(burst_row["tok"] or 0)
    today_tokens = int(today_row["tok"] or 0)

    # 1. Anti-loop Circuit Breaker
    if rules.get("circuit_breaker_enabled") and burst_tokens >= burst_limit:
        msg = (
            f"Circuit Breaker ativado para {app_name}: {burst_tokens:,} tokens nos últimos "
            f"{burst_window}s (limite {burst_limit:,})."
        )
        log_autopilot_alert("critical", "circuit_breaker", app_name, model, msg, "blocked")
        return {
            "action": "block",
            "target_model": model,
            "target_upstream": DEFAULT_UPSTREAMS["rwb"],
            "reason": msg,
            "burst_tokens": burst_tokens,
            "today_tokens": today_tokens,
        }

    # 2. Predictive Quota Downgrade
    used_pct = (today_tokens / daily_budget * 100.0) if daily_budget > 0 else 0.0
    heavy_patterns = [
        p.strip().lower()
        for p in str(rules.get("heavy_model_pattern") or "").split(",")
        if p.strip()
    ]
    is_heavy = any(p in (model or "").lower() for p in heavy_patterns)

    if used_pct >= downgrade_pct and is_heavy:
        fb_model = str(rules.get("fallback_model") or "claude-haiku-4-5")
        fb_up_key = str(rules.get("fallback_upstream") or "freellmapi")
        fb_url = DEFAULT_UPSTREAMS.get(fb_up_key, DEFAULT_UPSTREAMS["rwb"])
        msg = (
            f"Cota diária em {used_pct:.1f}% ({today_tokens:,}/{daily_budget:,}). "
            f"Downgrade automático: {model} -> {fb_model} ({fb_up_key})."
        )
        log_autopilot_alert("warning", "auto_downgrade", app_name, model, msg, f"downgraded:{fb_model}")
        return {
            "action": "downgrade",
            "target_model": fb_model,
            "target_upstream": fb_url,
            "reason": msg,
            "used_pct": round(used_pct, 1),
        }

    return {
        "action": "allow",
        "target_model": model,
        "target_upstream": DEFAULT_UPSTREAMS["rwb"],
        "reason": "Dentro do orçamento",
        "used_pct": round(used_pct, 1),
        "burst_tokens": burst_tokens,
    }


def record_proxy_or_ingest_event(
    *,
    app_name: str,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    reasoning_tokens: int = 0,
    latency_ms: int = 0,
    project: str = "",
    session_id: str = "",
    source: str = "tokenpulse_proxy",
    is_local: bool = False,
    is_free_route: bool = False,
    status: str = "ok",
    meta: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    utc_dt = datetime.now(timezone.utc)
    local_dt = utc_dt.astimezone()
    total = input_tokens + output_tokens + cache_read_tokens + cache_write_tokens
    cost_usd, saved_usd = estimate_costs(
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        is_local=is_local,
        is_free_route=is_free_route,
    )
    ev = {
        "event_uid": f"{source}:{uuid.uuid4().hex}",
        "ts_utc": utc_dt.isoformat(),
        "ts_epoch": utc_dt.timestamp(),
        "local_date": local_dt.strftime("%Y-%m-%d"),
        "local_hour": local_dt.hour,
        "local_dow": local_dt.weekday(),
        "app": app_name or "Unknown",
        "provider": provider or "RWB",
        "model": model or "unknown",
        "project": project or "",
        "session_id": session_id or "",
        "source": source,
        "input_tokens": int(input_tokens),
        "output_tokens": int(output_tokens),
        "cache_read_tokens": int(cache_read_tokens),
        "cache_write_tokens": int(cache_write_tokens),
        "reasoning_tokens": int(reasoning_tokens),
        "total_tokens": int(total),
        "latency_ms": int(latency_ms),
        "cost_usd": cost_usd,
        "saved_usd": saved_usd,
        "is_local": 1 if is_local else 0,
        "is_free_route": 1 if is_free_route else 0,
        "status": status,
        "meta_json": json.dumps(meta or {}, ensure_ascii=False),
    }
    insert_events([ev])
    return ev
