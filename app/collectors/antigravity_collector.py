from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from ..config import ANTIGRAVITY_ACP_DB, ANTIGRAVITY_DB, CHATWB_HISTORY_DIR
from ..db import insert_events
from ..pricing import estimate_costs


def _ts_to_dts(val: Any):
    if isinstance(val, (int, float)) and val > 0:
        sec = val / 1000.0 if val > 1e11 else float(val)
        dt = datetime.fromtimestamp(sec, tz=timezone.utc)
        return dt, dt.astimezone()
    if isinstance(val, str) and val:
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc), dt.astimezone()
        except Exception:
            pass
    dt = datetime.now(timezone.utc)
    return dt, dt.astimezone()


def _scan_sqlite_db(db_path: Path, app_label: str) -> int:
    if not db_path.exists():
        return 0
    events: List[Dict[str, Any]] = []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
    except Exception:
        return 0

    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]
        for tbl in tables:
            cols = [c[1] for c in conn.execute(f'PRAGMA table_info("{tbl}")').fetchall()]
            if not cols:
                continue
            rows = conn.execute(f'SELECT * FROM "{tbl}" LIMIT 300').fetchall()
            for idx, r in enumerate(rows):
                d = dict(r)
                # Try to find token columns or estimate from text/summary size
                inp = int(d.get("input_tokens") or d.get("prompt_tokens") or 0)
                out = int(d.get("output_tokens") or d.get("completion_tokens") or 0)
                tot = int(d.get("total_tokens") or (inp + out))
                if tot <= 0:
                    # Estimate lightweight footprint from conversation summary length if no token col exists
                    text_blob = " ".join(str(v) for v in d.values() if isinstance(v, str))
                    if len(text_blob) < 20:
                        continue
                    est = max(120, len(text_blob) // 3)
                    inp = int(est * 0.65)
                    out = est - inp
                    tot = est

                sid = str(
                    d.get("conversation_id")
                    or d.get("id")
                    or d.get("cascade_id")
                    or f"{tbl}_{idx}"
                )
                ts_val = (
                    d.get("updated_at")
                    or d.get("last_modified")
                    or d.get("created_at")
                    or d.get("timestamp")
                    or db_path.stat().st_mtime
                )
                utc_dt, local_dt = _ts_to_dts(ts_val)
                model = str(d.get("model") or "gemini-3.8-flash")
                cost_usd, saved_usd = estimate_costs(
                    model=model,
                    input_tokens=inp,
                    output_tokens=out,
                    is_free_route=True,  # Covered by Google AI Pro subscription
                )
                events.append(
                    {
                        "event_uid": f"agy:{app_label}:{sid}",
                        "ts_utc": utc_dt.isoformat(),
                        "ts_epoch": utc_dt.timestamp(),
                        "local_date": local_dt.strftime("%Y-%m-%d"),
                        "local_hour": local_dt.hour,
                        "local_dow": local_dt.weekday(),
                        "app": app_label,
                        "provider": "Google Gemini",
                        "model": model,
                        "project": str(d.get("workspace") or d.get("title") or "Antigravity")[:48],
                        "session_id": sid,
                        "source": "antigravity_db",
                        "input_tokens": inp,
                        "output_tokens": out,
                        "cache_read_tokens": 0,
                        "cache_write_tokens": 0,
                        "reasoning_tokens": 0,
                        "total_tokens": tot,
                        "latency_ms": 0,
                        "cost_usd": cost_usd,
                        "saved_usd": saved_usd,
                        "is_local": 0,
                        "is_free_route": 1,
                        "status": "ok",
                        "meta_json": json.dumps({"estimated": inp + out == tot and "input_tokens" not in d}),
                    }
                )
    except Exception:
        pass
    finally:
        conn.close()

    return insert_events(events) if events else 0


def _scan_chatwb_history() -> int:
    if not CHATWB_HISTORY_DIR.exists():
        return 0
    events: List[Dict[str, Any]] = []
    for p in list(CHATWB_HISTORY_DIR.rglob("*.json"))[:150]:
        try:
            st = p.stat()
            data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
        blob = json.dumps(data, ensure_ascii=False)
        est = max(80, len(blob) // 4)
        inp = int(est * 0.6)
        out = est - inp
        utc_dt, local_dt = _ts_to_dts(st.st_mtime)
        uid = f"chatwb:{hashlib.sha1(f'{p}:{st.st_size}'.encode()).hexdigest()[:16]}"
        cost_usd, saved_usd = estimate_costs("gemini-3.8-flash", inp, out, is_free_route=True)
        events.append(
            {
                "event_uid": uid,
                "ts_utc": utc_dt.isoformat(),
                "ts_epoch": utc_dt.timestamp(),
                "local_date": local_dt.strftime("%Y-%m-%d"),
                "local_hour": local_dt.hour,
                "local_dow": local_dt.weekday(),
                "app": "ChatWB",
                "provider": "RWB / Gemini",
                "model": "chatwb-session",
                "project": "ChatWB",
                "session_id": p.stem,
                "source": "chatwb_history",
                "input_tokens": inp,
                "output_tokens": out,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "reasoning_tokens": 0,
                "total_tokens": est,
                "latency_ms": 0,
                "cost_usd": cost_usd,
                "saved_usd": saved_usd,
                "is_local": 0,
                "is_free_route": 1,
                "status": "ok",
                "meta_json": json.dumps({"file": p.name}),
            }
        )
    return insert_events(events) if events else 0


def scan_antigravity_and_chatwb() -> int:
    total = 0
    total += _scan_sqlite_db(ANTIGRAVITY_DB, "Antigravity")
    total += _scan_sqlite_db(ANTIGRAVITY_ACP_DB, "Antigravity ACP")
    total += _scan_chatwb_history()
    return total
