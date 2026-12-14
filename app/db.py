from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .config import DATA_DIR, DB_PATH

_DB_LOCK = threading.RLock()


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    return conn


def init_db() -> None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS token_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_uid TEXT UNIQUE NOT NULL,
                    ts_utc TEXT NOT NULL,
                    ts_epoch REAL NOT NULL,
                    local_date TEXT NOT NULL,
                    local_hour INTEGER NOT NULL,
                    local_dow INTEGER NOT NULL,
                    app TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    project TEXT DEFAULT '',
                    session_id TEXT DEFAULT '',
                    source TEXT NOT NULL,
                    input_tokens INTEGER DEFAULT 0,
                    output_tokens INTEGER DEFAULT 0,
                    cache_read_tokens INTEGER DEFAULT 0,
                    cache_write_tokens INTEGER DEFAULT 0,
                    reasoning_tokens INTEGER DEFAULT 0,
                    total_tokens INTEGER DEFAULT 0,
                    latency_ms INTEGER DEFAULT 0,
                    cost_usd REAL DEFAULT 0.0,
                    saved_usd REAL DEFAULT 0.0,
                    is_local INTEGER DEFAULT 0,
                    is_free_route INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'ok',
                    meta_json TEXT DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_events_ts ON token_events(ts_epoch DESC);
                CREATE INDEX IF NOT EXISTS idx_events_app ON token_events(app, ts_epoch DESC);
                CREATE INDEX IF NOT EXISTS idx_events_model ON token_events(model);
                CREATE INDEX IF NOT EXISTS idx_events_date_hour ON token_events(local_date, local_hour);

                CREATE TABLE IF NOT EXISTS file_cursors (
                    file_path TEXT PRIMARY KEY,
                    byte_offset INTEGER DEFAULT 0,
                    mtime REAL DEFAULT 0.0,
                    file_size INTEGER DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS caveman_sessions (
                    session_id TEXT PRIMARY KEY,
                    ts_epoch REAL NOT NULL,
                    model TEXT DEFAULT '',
                    mode TEXT DEFAULT 'none',
                    turns INTEGER DEFAULT 0,
                    output_tokens INTEGER DEFAULT 0,
                    cache_read_tokens INTEGER DEFAULT 0,
                    mode_breakdown_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS autopilot_rules (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    enabled INTEGER DEFAULT 1,
                    circuit_breaker_enabled INTEGER DEFAULT 1,
                    burst_window_sec INTEGER DEFAULT 120,
                    burst_token_limit INTEGER DEFAULT 120000,
                    daily_token_budget INTEGER DEFAULT 5000000,
                    downgrade_threshold_pct INTEGER DEFAULT 80,
                    heavy_model_pattern TEXT DEFAULT 'opus,fable,sonnet-4-5,gpt-5,gpt-6',
                    fallback_model TEXT DEFAULT 'claude-haiku-4-5',
                    fallback_upstream TEXT DEFAULT 'freellmapi',
                    local_offload_max_input_tokens INTEGER DEFAULT 1500,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS autopilot_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_utc TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    rule_type TEXT NOT NULL,
                    app TEXT NOT NULL,
                    model TEXT DEFAULT '',
                    message TEXT NOT NULL,
                    action_taken TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS mcp_tool_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_utc TEXT NOT NULL,
                    ts_epoch REAL NOT NULL,
                    server_name TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    app TEXT DEFAULT 'mcp-gateway',
                    est_payload_tokens INTEGER DEFAULT 0,
                    latency_ms INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS disk_alarm_config (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    enabled INTEGER DEFAULT 1,
                    yellow_gb REAL DEFAULT 3.0,
                    red_gb REAL DEFAULT 5.0,
                    scan_interval_sec INTEGER DEFAULT 600,
                    watch_interval_sec INTEGER DEFAULT 20,
                    watch_trigger_mb REAL DEFAULT 200.0,
                    max_depth INTEGER DEFAULT 3,
                    min_drive_gb REAL DEFAULT 2.0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS disk_drive_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_epoch REAL NOT NULL,
                    ts_utc TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    drive TEXT NOT NULL,
                    total_bytes INTEGER NOT NULL,
                    used_bytes INTEGER NOT NULL,
                    free_bytes INTEGER NOT NULL,
                    pct_used REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_disk_drives_drive_ts
                    ON disk_drive_snapshots(drive, ts_epoch DESC);

                CREATE TABLE IF NOT EXISTS disk_folder_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scan_id TEXT NOT NULL,
                    ts_epoch REAL NOT NULL,
                    ts_utc TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    drive TEXT NOT NULL,
                    folder_path TEXT NOT NULL,
                    folder_name TEXT NOT NULL,
                    depth INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    file_count INTEGER DEFAULT 0,
                    today_added_bytes INTEGER DEFAULT 0,
                    recent_6h_bytes INTEGER DEFAULT 0,
                    recent_24h_bytes INTEGER DEFAULT 0,
                    recent_7d_bytes INTEGER DEFAULT 0,
                    latest_mtime REAL DEFAULT 0.0,
                    attribution TEXT DEFAULT '',
                    top_files_json TEXT DEFAULT '[]'
                );

                CREATE INDEX IF NOT EXISTS idx_disk_folders_scan
                    ON disk_folder_snapshots(scan_id);
                CREATE INDEX IF NOT EXISTS idx_disk_folders_drive_ts
                    ON disk_folder_snapshots(drive, ts_epoch DESC);
                CREATE INDEX IF NOT EXISTS idx_disk_folders_path_ts
                    ON disk_folder_snapshots(folder_path, ts_epoch DESC);

                CREATE TABLE IF NOT EXISTS disk_whitelist (
                    folder_path TEXT PRIMARY KEY,
                    note TEXT DEFAULT '',
                    whitelisted_bytes INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                """
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """
                INSERT OR IGNORE INTO autopilot_rules (id, updated_at)
                VALUES (1, ?)
                """,
                (now_iso,),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO disk_alarm_config (id, updated_at)
                VALUES (1, ?)
                """,
                (now_iso,),
            )
            conn.commit()
        finally:
            conn.close()


def insert_events(events: Iterable[Dict[str, Any]]) -> int:
    rows = list(events)
    if not rows:
        return 0
    with _DB_LOCK:
        conn = get_conn()
        inserted = 0
        try:
            cur = conn.cursor()
            for ev in rows:
                cur.execute(
                    """
                    INSERT OR IGNORE INTO token_events (
                        event_uid, ts_utc, ts_epoch, local_date, local_hour, local_dow,
                        app, provider, model, project, session_id, source,
                        input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                        reasoning_tokens, total_tokens, latency_ms, cost_usd, saved_usd,
                        is_local, is_free_route, status, meta_json
                    ) VALUES (
                        :event_uid, :ts_utc, :ts_epoch, :local_date, :local_hour, :local_dow,
                        :app, :provider, :model, :project, :session_id, :source,
                        :input_tokens, :output_tokens, :cache_read_tokens, :cache_write_tokens,
                        :reasoning_tokens, :total_tokens, :latency_ms, :cost_usd, :saved_usd,
                        :is_local, :is_free_route, :status, :meta_json
                    )
                    """,
                    ev,
                )
                if cur.rowcount > 0:
                    inserted += 1
            conn.commit()
            return inserted
        finally:
            conn.close()


def get_cursor(file_path: str) -> Optional[Dict[str, Any]]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM file_cursors WHERE file_path = ?", (file_path,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def set_cursor(file_path: str, byte_offset: int, mtime: float, file_size: int) -> None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO file_cursors (file_path, byte_offset, mtime, file_size, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(file_path) DO UPDATE SET
                    byte_offset = excluded.byte_offset,
                    mtime = excluded.mtime,
                    file_size = excluded.file_size,
                    updated_at = excluded.updated_at
                """,
                (
                    file_path,
                    byte_offset,
                    mtime,
                    file_size,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()
        finally:
            conn.close()


def upsert_caveman_sessions(records: Iterable[Dict[str, Any]]) -> int:
    rows = list(records)
    if not rows:
        return 0
    with _DB_LOCK:
        conn = get_conn()
        try:
            now_iso = datetime.now(timezone.utc).isoformat()
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO caveman_sessions (
                        session_id, ts_epoch, model, mode, turns,
                        output_tokens, cache_read_tokens, mode_breakdown_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        ts_epoch = excluded.ts_epoch,
                        model = excluded.model,
                        mode = excluded.mode,
                        turns = excluded.turns,
                        output_tokens = excluded.output_tokens,
                        cache_read_tokens = excluded.cache_read_tokens,
                        mode_breakdown_json = excluded.mode_breakdown_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        r["session_id"],
                        r["ts_epoch"],
                        r.get("model", ""),
                        r.get("mode") or "none",
                        r.get("turns", 0),
                        r.get("output_tokens", 0),
                        r.get("cache_read_tokens", 0),
                        json.dumps(r.get("output_tokens_by_mode", {}), ensure_ascii=False),
                        now_iso,
                    ),
                )
            conn.commit()
            return len(rows)
        finally:
            conn.close()


def get_autopilot_rules() -> Dict[str, Any]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute("SELECT * FROM autopilot_rules WHERE id = 1").fetchone()
            return dict(row) if row else {}
        finally:
            conn.close()


def update_autopilot_rules(patch: Dict[str, Any]) -> Dict[str, Any]:
    allowed = {
        "enabled",
        "circuit_breaker_enabled",
        "burst_window_sec",
        "burst_token_limit",
        "daily_token_budget",
        "downgrade_threshold_pct",
        "heavy_model_pattern",
        "fallback_model",
        "fallback_upstream",
        "local_offload_max_input_tokens",
    }
    clean = {k: v for k, v in patch.items() if k in allowed}
    if not clean:
        return get_autopilot_rules()
    clean["updated_at"] = datetime.now(timezone.utc).isoformat()
    set_clause = ", ".join(f"{k} = :{k}" for k in clean)
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(f"UPDATE autopilot_rules SET {set_clause} WHERE id = 1", clean)
            conn.commit()
        finally:
            conn.close()
    return get_autopilot_rules()


def log_autopilot_alert(
    severity: str,
    rule_type: str,
    app: str,
    model: str,
    message: str,
    action_taken: str = "",
) -> None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO autopilot_alerts (ts_utc, severity, rule_type, app, model, message, action_taken)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now(timezone.utc).isoformat(),
                    severity,
                    rule_type,
                    app,
                    model,
                    message,
                    action_taken,
                ),
            )
            conn.commit()
        finally:
            conn.close()


def _cutoff_epoch(days: Optional[int]) -> float:
    if not days or days <= 0:
        return 0.0
    return (datetime.now(timezone.utc) - timedelta(days=days)).timestamp()


def query_summary(days: int = 30, app_filter: str = "") -> Dict[str, Any]:
    cutoff = _cutoff_epoch(days)
    where = "WHERE ts_epoch >= ?"
    params: List[Any] = [cutoff]
    if app_filter and app_filter.lower() != "all":
        where += " AND app = ?"
        params.append(app_filter)

    with _DB_LOCK:
        conn = get_conn()
        try:
            totals = dict(
                conn.execute(
                    f"""
                    SELECT
                        COUNT(*) AS calls,
                        COALESCE(SUM(input_tokens), 0) AS input_tokens,
                        COALESCE(SUM(output_tokens), 0) AS output_tokens,
                        COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
                        COALESCE(SUM(cache_write_tokens), 0) AS cache_write_tokens,
                        COALESCE(SUM(reasoning_tokens), 0) AS reasoning_tokens,
                        COALESCE(SUM(total_tokens), 0) AS total_tokens,
                        COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                        COALESCE(SUM(saved_usd), 0.0) AS saved_usd,
                        COALESCE(SUM(CASE WHEN is_local = 1 THEN total_tokens ELSE 0 END), 0) AS local_tokens,
                        COUNT(DISTINCT app) AS active_apps,
                        COUNT(DISTINCT model) AS active_models
                    FROM token_events
                    {where}
                    """,
                    params,
                ).fetchone()
            )

            by_app = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT
                        app,
                        COUNT(*) AS calls,
                        COALESCE(SUM(input_tokens), 0) AS input_tokens,
                        COALESCE(SUM(output_tokens), 0) AS output_tokens,
                        COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
                        COALESCE(SUM(total_tokens), 0) AS total_tokens,
                        COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                        COALESCE(SUM(saved_usd), 0.0) AS saved_usd,
                        MAX(ts_utc) AS last_seen
                    FROM token_events
                    {where}
                    GROUP BY app
                    ORDER BY total_tokens DESC
                    """,
                    params,
                ).fetchall()
            ]

            by_model = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT
                        model,
                        provider,
                        COUNT(*) AS calls,
                        COALESCE(SUM(input_tokens), 0) AS input_tokens,
                        COALESCE(SUM(output_tokens), 0) AS output_tokens,
                        COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
                        COALESCE(SUM(total_tokens), 0) AS total_tokens,
                        COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                        COALESCE(SUM(saved_usd), 0.0) AS saved_usd
                    FROM token_events
                    {where}
                    GROUP BY model, provider
                    ORDER BY total_tokens DESC
                    LIMIT 25
                    """,
                    params,
                ).fetchall()
            ]

            by_day = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT
                        local_date,
                        COUNT(*) AS calls,
                        COALESCE(SUM(total_tokens), 0) AS total_tokens,
                        COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                        COALESCE(SUM(saved_usd), 0.0) AS saved_usd
                    FROM token_events
                    {where}
                    GROUP BY local_date
                    ORDER BY local_date ASC
                    """,
                    params,
                ).fetchall()
            ]

            by_hour = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT
                        local_hour,
                        COUNT(*) AS calls,
                        COALESCE(SUM(total_tokens), 0) AS total_tokens
                    FROM token_events
                    {where}
                    GROUP BY local_hour
                    ORDER BY local_hour ASC
                    """,
                    params,
                ).fetchall()
            ]

            heatmap = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT
                        local_dow,
                        local_hour,
                        COUNT(*) AS calls,
                        COALESCE(SUM(total_tokens), 0) AS total_tokens
                    FROM token_events
                    {where}
                    GROUP BY local_dow, local_hour
                    """,
                    params,
                ).fetchall()
            ]

            by_project = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT
                        CASE WHEN project = '' THEN '(sem projeto)' ELSE project END AS project,
                        app,
                        COUNT(*) AS calls,
                        COALESCE(SUM(total_tokens), 0) AS total_tokens,
                        COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                    FROM token_events
                    {where}
                    GROUP BY project, app
                    ORDER BY total_tokens DESC
                    LIMIT 15
                    """,
                    params,
                ).fetchall()
            ]

            all_apps = [
                r["app"]
                for r in conn.execute(
                    "SELECT DISTINCT app FROM token_events ORDER BY app ASC"
                ).fetchall()
            ]

            total_tok = totals["total_tokens"] or 0
            in_plus_cache = (totals["input_tokens"] or 0) + (totals["cache_read_tokens"] or 0)
            totals["cache_hit_pct"] = (
                round((totals["cache_read_tokens"] / in_plus_cache) * 100.0, 1)
                if in_plus_cache > 0
                else 0.0
            )
            totals["local_sovereignty_pct"] = (
                round((totals["local_tokens"] / total_tok) * 100.0, 1)
                if total_tok > 0
                else 0.0
            )

            return {
                "totals": totals,
                "by_app": by_app,
                "by_model": by_model,
                "by_day": by_day,
                "by_hour": by_hour,
                "heatmap": heatmap,
                "by_project": by_project,
                "all_apps": all_apps,
            }
        finally:
            conn.close()


def query_recent_events(limit: int = 80, app_filter: str = "", model_filter: str = "") -> List[Dict[str, Any]]:
    clauses = []
    params: List[Any] = []
    if app_filter and app_filter.lower() != "all":
        clauses.append("app = ?")
        params.append(app_filter)
    if model_filter and model_filter.lower() != "all":
        clauses.append("model LIKE ?")
        params.append(f"%{model_filter}%")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(min(max(limit, 1), 500))
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                f"""
                SELECT id, ts_utc, local_date, local_hour, app, provider, model, project,
                       session_id, source, input_tokens, output_tokens, cache_read_tokens,
                       cache_write_tokens, reasoning_tokens, total_tokens, latency_ms,
                       cost_usd, saved_usd, is_local, is_free_route, status
                FROM token_events
                {where}
                ORDER BY ts_epoch DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def query_alerts(limit: int = 40) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM autopilot_alerts ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
