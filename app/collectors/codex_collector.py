from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from ..config import CODEX_ARCHIVED_DIR, CODEX_SESSIONS_DIR
from ..db import get_cursor, insert_events, set_cursor
from ..pricing import estimate_costs


def _parse_ts(ts_str: str):
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    except Exception:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc), dt.astimezone()


def _project_from_cwd(cwd: str) -> str:
    if not cwd:
        return "Codex"
    p = Path(cwd)
    return p.name or cwd[-40:]


def _classify_codex_app(originator: str, is_chatwb: bool) -> tuple[str, str]:
    if is_chatwb:
        return "OpenBot (Bridge ChatWB)", "openbot_bridge_codex"
    orig = (originator or "").strip().lower()
    if orig == "codex_exec":
        return "Codex CLI (exec)", "codex_jsonl"
    return "Codex Desktop", "codex_jsonl"


def scan_codex_logs(max_files_per_pass: int = 300) -> int:
    files: List[Path] = []
    if CODEX_SESSIONS_DIR.exists():
        files.extend(CODEX_SESSIONS_DIR.rglob("*.jsonl"))
    if CODEX_ARCHIVED_DIR.exists():
        files.extend(CODEX_ARCHIVED_DIR.glob("*.jsonl"))

    if not files:
        return 0

    files.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    total_inserted = 0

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

        session_id = path.stem
        current_model = "codex-default"
        current_project = "Codex"
        current_originator = ""
        is_chatwb = False

        # Quick header sniff if starting mid-file so we still know model/project/origin
        if offset > 0:
            try:
                with path.open("rb") as hf:
                    for _ in range(25):
                        hline = hf.readline()
                        if not hline:
                            break
                        if b"[Sistema - Acesso ChatWB]" in hline:
                            is_chatwb = True
                        try:
                            ho = json.loads(hline.decode("utf-8", errors="ignore"))
                            p = ho.get("payload") or {}
                            if ho.get("type") == "session_meta":
                                if p.get("cwd"):
                                    current_project = _project_from_cwd(str(p["cwd"]))
                                if p.get("model"):
                                    current_model = str(p["model"])
                                if p.get("originator"):
                                    current_originator = str(p["originator"])
                            elif ho.get("type") == "turn_context" and p.get("model"):
                                current_model = str(p["model"])
                        except Exception:
                            pass
            except OSError:
                pass

        events: List[Dict[str, Any]] = []
        new_offset = offset
        try:
            with path.open("rb") as f:
                f.seek(offset)
                for raw_line in f:
                    new_offset += len(raw_line)
                    if b"[Sistema - Acesso ChatWB]" in raw_line:
                        is_chatwb = True
                    if (
                        b"token_count" not in raw_line
                        and b"session_meta" not in raw_line
                        and b"turn_context" not in raw_line
                    ):
                        continue
                    try:
                        obj = json.loads(raw_line.decode("utf-8", errors="ignore"))
                    except Exception:
                        continue

                    otype = obj.get("type")
                    payload = obj.get("payload") or {}
                    if not isinstance(payload, dict):
                        continue

                    if otype == "session_meta":
                        if payload.get("cwd"):
                            current_project = _project_from_cwd(str(payload["cwd"]))
                        if payload.get("model"):
                            current_model = str(payload["model"])
                        if payload.get("originator"):
                            current_originator = str(payload["originator"])
                        continue
                    if otype == "turn_context":
                        if payload.get("model"):
                            current_model = str(payload["model"])
                        if payload.get("cwd"):
                            current_project = _project_from_cwd(str(payload["cwd"]))
                        continue

                    if otype != "event_msg" or payload.get("type") != "token_count":
                        continue

                    info = payload.get("info")
                    if not isinstance(info, dict):
                        continue
                    last = info.get("last_token_usage")
                    if not isinstance(last, dict):
                        continue

                    inp = int(last.get("input_tokens") or 0)
                    cr = int(last.get("cached_input_tokens") or 0)
                    cw = int(last.get("cache_write_input_tokens") or 0)
                    out = int(last.get("output_tokens") or 0)
                    reas = int(last.get("reasoning_output_tokens") or 0)
                    total = int(last.get("total_tokens") or (inp + out))
                    if total <= 0:
                        continue

                    # OpenAI reports input_tokens inclusive of cached_input_tokens
                    uncached_in = max(0, inp - cr)
                    ordinal = obj.get("ordinal", new_offset)
                    ts_str = str(obj.get("timestamp") or "")
                    utc_dt, local_dt = _parse_ts(ts_str)

                    provider = "Local" if ("qwen" in current_model.lower() or "llama" in current_model.lower()) else "OpenAI"
                    is_local = 1 if provider == "Local" else 0
                    cost_usd, saved_usd = estimate_costs(
                        model=current_model,
                        input_tokens=uncached_in,
                        output_tokens=out,
                        cache_read_tokens=cr,
                        cache_write_tokens=cw,
                        is_local=bool(is_local),
                    )

                    app_label, source_label = _classify_codex_app(current_originator, is_chatwb)
                    events.append(
                        {
                            "event_uid": f"codex:{session_id}:{ordinal}",
                            "ts_utc": utc_dt.isoformat(),
                            "ts_epoch": utc_dt.timestamp(),
                            "local_date": local_dt.strftime("%Y-%m-%d"),
                            "local_hour": local_dt.hour,
                            "local_dow": local_dt.weekday(),
                            "app": app_label,
                            "provider": provider,
                            "model": current_model,
                            "project": current_project,
                            "session_id": session_id,
                            "source": source_label,
                            "input_tokens": uncached_in,
                            "output_tokens": out,
                            "cache_read_tokens": cr,
                            "cache_write_tokens": cw,
                            "reasoning_tokens": reas,
                            "total_tokens": total,
                            "latency_ms": 0,
                            "cost_usd": cost_usd,
                            "saved_usd": saved_usd,
                            "is_local": is_local,
                            "is_free_route": 0,
                            "status": "ok",
                            "meta_json": json.dumps(
                                {"context_window": info.get("model_context_window", 0)}
                            ),
                        }
                    )
        except OSError:
            continue

        if events:
            total_inserted += insert_events(events)
        set_cursor(file_key, new_offset, st.st_mtime, st.st_size)

    return total_inserted
