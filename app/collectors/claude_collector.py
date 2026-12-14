from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from ..config import CAVEMAN_HISTORY_PATH, CLAUDE_PROJECTS_DIR
from ..db import get_cursor, insert_events, set_cursor, upsert_caveman_sessions
from ..pricing import estimate_costs


def _parse_iso_to_local(ts_str: str):
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    except Exception:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local_dt = dt.astimezone()
    return dt.astimezone(timezone.utc), local_dt


def _classify_app_and_project(project_dir_name: str) -> tuple[str, str]:
    slug = project_dir_name or ""
    low = slug.lower()
    if "openbot-agents" in low:
        return "OpenBot", "OpenBot Agent"
    if "jv2" in low:
        return "Claude Code", "JV2"
    if "chatwb" in low:
        return "ChatWB", "ChatWB"
    if "codex" in low:
        return "Claude Code", "Codex Workspace"
    if "desktop" in low:
        return "Claude Code", "Desktop"
    cleaned = slug.replace(f"C--Users-{USER_HOME.name}-", "").replace("C--", "").replace("--", "/")
    return "Claude Code", cleaned[:48] or "Claude"


def scan_claude_logs(max_files_per_pass: int = 400) -> int:
    if not CLAUDE_PROJECTS_DIR.exists():
        return 0

    total_inserted = 0
    files = list(CLAUDE_PROJECTS_DIR.rglob("*.jsonl"))
    # Prioritize most recently modified files
    files.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)

    for path in files[:max_files_per_pass]:
        try:
            st = path.stat()
        except OSError:
            continue

        file_key = str(path)
        cursor = get_cursor(file_key)
        offset = 0
        if cursor:
            if cursor["file_size"] == st.st_size and abs(cursor["mtime"] - st.st_mtime) < 0.01:
                continue
            if st.st_size >= cursor["byte_offset"]:
                offset = cursor["byte_offset"]

        project_slug = path.parent.name
        if project_slug == "subagents" and path.parent.parent.parent.exists():
            project_slug = path.parent.parent.parent.name
        app_name, project_name = _classify_app_and_project(project_slug)
        session_id = path.stem

        events: List[Dict[str, Any]] = []
        new_offset = offset
        try:
            with path.open("rb") as f:
                f.seek(offset)
                for raw_line in f:
                    new_offset += len(raw_line)
                    if b'"usage"' not in raw_line:
                        continue
                    try:
                        obj = json.loads(raw_line.decode("utf-8", errors="ignore"))
                    except Exception:
                        continue

                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    usage = msg.get("usage")
                    if not isinstance(usage, dict):
                        continue

                    inp = int(usage.get("input_tokens") or 0)
                    out = int(usage.get("output_tokens") or 0)
                    cr = int(usage.get("cache_read_input_tokens") or 0)
                    cw = int(usage.get("cache_creation_input_tokens") or 0)
                    total = inp + out + cr + cw
                    if total <= 0:
                        continue

                    model = str(msg.get("model") or obj.get("model") or "claude-unknown")
                    ts_str = str(obj.get("timestamp") or "")
                    utc_dt, local_dt = _parse_iso_to_local(ts_str)

                    msg_id = str(msg.get("id") or obj.get("uuid") or "")
                    if not msg_id:
                        msg_id = hashlib.sha1(f"{file_key}:{new_offset}".encode()).hexdigest()[:16]
                    event_uid = f"claude:{session_id}:{msg_id}"

                    cost_usd, saved_usd = estimate_costs(
                        model=model,
                        input_tokens=inp,
                        output_tokens=out,
                        cache_read_tokens=cr,
                        cache_write_tokens=cw,
                    )

                    events.append(
                        {
                            "event_uid": event_uid,
                            "ts_utc": utc_dt.isoformat(),
                            "ts_epoch": utc_dt.timestamp(),
                            "local_date": local_dt.strftime("%Y-%m-%d"),
                            "local_hour": local_dt.hour,
                            "local_dow": local_dt.weekday(),
                            "app": app_name,
                            "provider": "Anthropic",
                            "model": model,
                            "project": project_name,
                            "session_id": str(obj.get("sessionId") or session_id),
                            "source": "claude_jsonl",
                            "input_tokens": inp,
                            "output_tokens": out,
                            "cache_read_tokens": cr,
                            "cache_write_tokens": cw,
                            "reasoning_tokens": 0,
                            "total_tokens": total,
                            "latency_ms": 0,
                            "cost_usd": cost_usd,
                            "saved_usd": saved_usd,
                            "is_local": 0,
                            "is_free_route": 0,
                            "status": "ok",
                            "meta_json": json.dumps({"is_sidechain": bool(obj.get("isSidechain"))}),
                        }
                    )
        except OSError:
            continue

        if events:
            total_inserted += insert_events(events)
        set_cursor(file_key, new_offset, st.st_mtime, st.st_size)

    return total_inserted


def scan_caveman_history() -> int:
    if not CAVEMAN_HISTORY_PATH.exists():
        return 0
    try:
        st = CAVEMAN_HISTORY_PATH.stat()
    except OSError:
        return 0

    key = str(CAVEMAN_HISTORY_PATH)
    cursor = get_cursor(key)
    offset = 0
    if cursor:
        if cursor["file_size"] == st.st_size and abs(cursor["mtime"] - st.st_mtime) < 0.01:
            return 0
        if st.st_size >= cursor["byte_offset"]:
            offset = cursor["byte_offset"]

    records: List[Dict[str, Any]] = []
    new_offset = offset
    try:
        with CAVEMAN_HISTORY_PATH.open("rb") as f:
            f.seek(offset)
            for raw in f:
                new_offset += len(raw)
                line = raw.decode("utf-8", errors="ignore").strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                sid = d.get("session_id")
                if not sid:
                    continue
                ts_ms = float(d.get("ts") or 0)
                records.append(
                    {
                        "session_id": str(sid),
                        "ts_epoch": ts_ms / 1000.0 if ts_ms > 1e11 else ts_ms,
                        "model": str(d.get("model") or ""),
                        "mode": str(d.get("mode") or "none"),
                        "turns": int(d.get("turns") or 0),
                        "output_tokens": int(d.get("output_tokens") or 0),
                        "cache_read_tokens": int(d.get("cache_read_input_tokens") or 0),
                        "output_tokens_by_mode": d.get("output_tokens_by_mode") or {},
                    }
                )
    except OSError:
        return 0

    count = upsert_caveman_sessions(records)
    set_cursor(key, new_offset, st.st_mtime, st.st_size)
    return count

