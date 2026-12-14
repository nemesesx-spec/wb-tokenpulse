from __future__ import annotations

import json
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .collectors.disk_collector import evaluate_disk_alerts
from .config import ANTIGRAVITY_DB
from .db import get_conn

_ALARM_LOCK = threading.RLock()
_TEST_ALERTS: List[Dict[str, Any]] = []


DEFAULT_ALARM_CONFIG: Dict[str, Any] = {
    "enabled": 1,
    "yellow_session_tokens": 50000,
    "red_session_tokens": 150000,
    "yellow_turn_tokens": 15000,
    "red_turn_tokens": 35000,
    "yellow_avg_multiplier": 1.8,
    "red_avg_multiplier": 3.0,
    "yellow_antigravity_steps": 60,
    "red_antigravity_steps": 150,
    "lookback_hours": 6,
}


def init_alarm_tables() -> None:
    with _ALARM_LOCK:
        conn = get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS token_alarm_config (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    enabled INTEGER DEFAULT 1,
                    yellow_session_tokens INTEGER DEFAULT 50000,
                    red_session_tokens INTEGER DEFAULT 150000,
                    yellow_turn_tokens INTEGER DEFAULT 15000,
                    red_turn_tokens INTEGER DEFAULT 35000,
                    yellow_avg_multiplier REAL DEFAULT 1.8,
                    red_avg_multiplier REAL DEFAULT 3.0,
                    yellow_antigravity_steps INTEGER DEFAULT 60,
                    red_antigravity_steps INTEGER DEFAULT 150,
                    lookback_hours INTEGER DEFAULT 6,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS token_alarm_acks (
                    alarm_key TEXT PRIMARY KEY,
                    acked_level TEXT NOT NULL,
                    acked_tokens INTEGER DEFAULT 0,
                    acked_steps INTEGER DEFAULT 0,
                    acked_at_epoch REAL NOT NULL
                );
                """
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "INSERT OR IGNORE INTO token_alarm_config (id, updated_at) VALUES (1, ?)",
                (now_iso,),
            )
            conn.commit()
        finally:
            conn.close()


def get_alarm_config() -> Dict[str, Any]:
    init_alarm_tables()
    with _ALARM_LOCK:
        conn = get_conn()
        try:
            row = conn.execute("SELECT * FROM token_alarm_config WHERE id = 1").fetchone()
            return dict(row) if row else dict(DEFAULT_ALARM_CONFIG)
        finally:
            conn.close()


def update_alarm_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    init_alarm_tables()
    allowed = set(DEFAULT_ALARM_CONFIG.keys())
    clean = {k: v for k, v in patch.items() if k in allowed}
    if not clean:
        return get_alarm_config()
    clean["updated_at"] = datetime.now(timezone.utc).isoformat()
    set_clause = ", ".join(f"{k} = :{k}" for k in clean)
    with _ALARM_LOCK:
        conn = get_conn()
        try:
            conn.execute(f"UPDATE token_alarm_config SET {set_clause} WHERE id = 1", clean)
            conn.commit()
        finally:
            conn.close()
    return get_alarm_config()


def _load_acks(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    rows = conn.execute("SELECT * FROM token_alarm_acks").fetchall()
    return {r["alarm_key"]: dict(r) for r in rows}


def ack_alarms(alarm_key: Optional[str] = None) -> Dict[str, Any]:
    """Reconhece/silencia um alerta específico ou todos os alertas ativos atuais."""
    init_alarm_tables()
    status = evaluate_alarms(include_acked=False)
    now_epoch = time.time()
    acked = 0
    with _ALARM_LOCK:
        global _TEST_ALERTS
        if alarm_key is None:
            acked += len(_TEST_ALERTS)
            _TEST_ALERTS = []
        else:
            before = len(_TEST_ALERTS)
            _TEST_ALERTS = [a for a in _TEST_ALERTS if a.get("alarm_key") != alarm_key]
            acked += before - len(_TEST_ALERTS)

        conn = get_conn()
        try:
            for item in status.get("alerts", []):
                if item.get("is_test"):
                    continue
                if alarm_key and item["alarm_key"] != alarm_key:
                    continue
                conn.execute(
                    """
                    INSERT INTO token_alarm_acks (alarm_key, acked_level, acked_tokens, acked_steps, acked_at_epoch)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(alarm_key) DO UPDATE SET
                        acked_level = excluded.acked_level,
                        acked_tokens = excluded.acked_tokens,
                        acked_steps = excluded.acked_steps,
                        acked_at_epoch = excluded.acked_at_epoch
                    """,
                    (
                        item["alarm_key"],
                        item["level"],
                        int(item.get("session_tokens") or 0),
                        int(item.get("steps") or 0),
                        now_epoch,
                    ),
                )
                acked += 1
            conn.commit()
        finally:
            conn.close()
    return {"ok": True, "acked": acked}


def trigger_test_alarm(
    level: str = "yellow", app_name: str = "Codex Desktop", category: str = "token"
) -> Dict[str, Any]:
    lvl = "red" if str(level).lower() == "red" else "yellow"
    cat = "disk" if str(category).lower() == "disk" else "token"
    now_iso = datetime.now(timezone.utc).isoformat()
    if cat == "disk":
        added_gb = 6.42 if lvl == "red" else 3.65
        fpath = os.environ.get("WB_CHAT_CACHE_DIR", str(Path.home() / "ChatWB" / "cache-teste"))
        item = {
            "alarm_key": f"test:disk:{lvl}:{int(time.time())}",
            "category": "disk",
            "level": lvl,
            "app": "Disco E:\\",
            "model": "ChatWB / Craft",
            "project": fpath,
            "folder_path": fpath,
            "drive": "E:\\",
            "attribution": "ChatWB / Craft",
            "added_gb": added_gb,
            "size_gb": round(added_gb + 1.2, 2),
            "session_id": fpath,
            "session_tokens": int(added_gb * 1024),
            "last_turn_tokens": 0,
            "avg_session_tokens": 3072,
            "ratio_vs_avg": round(added_gb / 3.0, 2),
            "steps": 42,
            "ts_utc": now_iso,
            "is_test": True,
            "title": (
                f"CRÍTICO DISCO E:\\: +{added_gb:.2f} GB em cache-teste"
                if lvl == "red"
                else f"ATENÇÃO DISCO E:\\: +{added_gb:.2f} GB em cache-teste"
            ),
            "summary": (
                f"Pasta: {fpath}\n"
                f"Entrou +{added_gb:.2f} GB hoje (teste de semáforo de disco) · Origem: ChatWB / Craft."
            ),
        }
    elif lvl == "red":
        item = {
            "alarm_key": f"test:red:{int(time.time())}",
            "category": "token",
            "level": "red",
            "app": app_name,
            "model": "gpt-6-luna",
            "project": "Teste de Alarme Crítico",
            "session_id": "test-red",
            "session_tokens": 185400,
            "last_turn_tokens": 41200,
            "avg_session_tokens": 48000,
            "ratio_vs_avg": 3.86,
            "steps": 0,
            "ts_utc": now_iso,
            "is_test": True,
            "title": f"CRÍTICO: {app_name} abriu janela muito acima da média",
            "summary": (
                f"{app_name} atingiu 185.400 tokens nesta conversa (3,9x acima da média de 48.000; "
                f"último turno: 41.200 tokens). Recomendado iniciar um novo chat ou revisar MCPs/skills."
            ),
        }
    else:
        item = {
            "alarm_key": f"test:yellow:{int(time.time())}",
            "category": "token",
            "level": "yellow",
            "app": app_name,
            "model": "gpt-6-luna",
            "project": "Teste de Alarme de Atenção",
            "session_id": "test-yellow",
            "session_tokens": 64200,
            "last_turn_tokens": 18900,
            "avg_session_tokens": 31000,
            "ratio_vs_avg": 2.07,
            "steps": 0,
            "ts_utc": now_iso,
            "is_test": True,
            "title": f"ATENÇÃO: {app_name} com consumo elevado",
            "summary": (
                f"{app_name} chegou a 64.200 tokens nesta conversa (2,1x acima da média de 31.000; "
                f"último turno: 18.900 tokens). Fique de olho para não estourar a cota diária."
            ),
        }
    with _ALARM_LOCK:
        _TEST_ALERTS.append(item)
        if len(_TEST_ALERTS) > 5:
            _TEST_ALERTS[:] = _TEST_ALERTS[-5:]
    return {"ok": True, "alert": item}


def _fmt_int(n: int) -> str:
    return f"{int(n):,}".replace(",", ".")


def _is_suppressed_by_ack(
    ack: Optional[Dict[str, Any]], level: str, tokens: int, steps: int
) -> bool:
    if not ack:
        return False
    # Se escalou de amarelo para vermelho, dispara novamente!
    if ack.get("acked_level") == "yellow" and level == "red":
        return False
    # Se cresceu mais de 25% desde o reconhecimento, dispara novamente!
    acked_tok = int(ack.get("acked_tokens") or 0)
    if acked_tok > 0 and tokens >= int(acked_tok * 1.25):
        return False
    acked_steps = int(ack.get("acked_steps") or 0)
    if acked_steps > 0 and steps >= int(acked_steps * 1.25):
        return False
    return True


def _scan_antigravity_steps(
    cfg: Dict[str, Any], acks: Dict[str, Dict[str, Any]], include_acked: bool
) -> List[Dict[str, Any]]:
    alerts: List[Dict[str, Any]] = []
    if not ANTIGRAVITY_DB.exists():
        return alerts
    yellow_steps = int(cfg.get("yellow_antigravity_steps") or 60)
    red_steps = int(cfg.get("red_antigravity_steps") or 150)
    lookback_h = int(cfg.get("lookback_hours") or 6)
    cutoff_iso = datetime.fromtimestamp(
        time.time() - lookback_h * 3600, tz=timezone.utc
    ).strftime("%Y-%m-%d %H:%M:%S")

    try:
        conn = sqlite3.connect(f"file:{ANTIGRAVITY_DB.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            avg_row = conn.execute(
                "SELECT AVG(step_count) AS avg_s FROM conversation_summaries WHERE step_count >= 4"
            ).fetchone()
            avg_steps = float(avg_row["avg_s"] or 25.0) if avg_row else 25.0

            rows = conn.execute(
                """
                SELECT conversation_id, title, step_count, last_modified_time, workspace_uris
                FROM conversation_summaries
                WHERE last_modified_time >= ? AND step_count >= ?
                ORDER BY step_count DESC
                LIMIT 10
                """,
                (cutoff_iso, yellow_steps),
            ).fetchall()

            for r in rows:
                steps = int(r["step_count"] or 0)
                ratio = round(steps / max(avg_steps, 1.0), 2)
                level = "red" if (steps >= red_steps or ratio >= 3.5) else "yellow"
                alarm_key = f"antigravity:{r['conversation_id']}"
                if not include_acked and _is_suppressed_by_ack(acks.get(alarm_key), level, 0, steps):
                    continue
                title_txt = str(r["title"] or "Conversa sem título").strip()
                alerts.append(
                    {
                        "alarm_key": alarm_key,
                        "level": level,
                        "app": "Antigravity",
                        "model": "Antigravity Cascade",
                        "project": title_txt[:60],
                        "session_id": str(r["conversation_id"]),
                        "session_tokens": steps * 2200,
                        "last_turn_tokens": 0,
                        "avg_session_tokens": int(avg_steps * 2200),
                        "ratio_vs_avg": ratio,
                        "steps": steps,
                        "ts_utc": str(r["last_modified_time"]),
                        "is_test": False,
                        "title": (
                            f"CRÍTICO: Antigravity em loop longo ({steps} steps)"
                            if level == "red"
                            else f"ATENÇÃO: Antigravity com {steps} steps"
                        ),
                        "summary": (
                            f"Conversa '{title_txt[:45]}' no Antigravity atingiu {steps} passos "
                            f"({ratio:.1f}x acima da média de {int(avg_steps)} passos). "
                            f"Verifique se há loop de agente ou abra um novo chat."
                        ),
                    }
                )
        finally:
            conn.close()
    except Exception:
        pass
    return alerts


def _scan_kaggle_hub_alerts(
    acks: Dict[str, Dict[str, Any]], include_acked: bool
) -> List[Dict[str, Any]]:
    """Monitora o Gateway do Kaggle Hub (:31430) e alerta se a GPU T4 x2 cair para fallback local :8080."""
    alerts: List[Dict[str, Any]] = []
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:31430/api/gateway/status",
            headers={"Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            if resp.status != 200:
                return alerts
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return alerts

    if not isinstance(data, dict) or not data.get("ok"):
        return alerts
    gw = data.get("gateway") or {}
    vram = data.get("local_vram") or {}
    quota = data.get("quota") or {}

    upstream = str(gw.get("upstream_base_url") or "").strip().lower()
    is_active = bool(gw.get("active"))
    is_cloud = bool(gw.get("is_kaggle_cloud"))
    is_local_fallback = is_active and not is_cloud and ("127.0.0.1" in upstream or "localhost" in upstream)
    if not is_local_fallback:
        return alerts

    last_lat_ms = float(gw.get("last_latency_ms") or 0.0)
    vram_pct = float(vram.get("used_pct") or 0.0)
    is_red = last_lat_ms >= 30000.0 or vram_pct >= 85.0
    level = "red" if is_red else "yellow"

    # Chave vinculada ao timestamp de desconexão para re-disparar caso caia de novo depois de silenciado
    disc_tag = str(gw.get("last_cloud_disconnect_at") or gw.get("connected_at") or "fallback")[:19]
    alarm_key = f"kaggle_hub:local_fallback:{disc_tag}"
    req_count = int(gw.get("requests_count") or 0)
    if not include_acked and _is_suppressed_by_ack(acks.get(alarm_key), level, req_count * 1000, req_count):
        return alerts

    mdl = str(gw.get("model_id") or "Qwen4-35B-A3B")
    reason = str(gw.get("fallback_reason") or "Sessão GPU T4 x2 desligada/inativa").strip()
    lat_txt = f" · Última resposta: {last_lat_ms / 1000.0:.1f}s" if last_lat_ms > 0 else ""
    vram_txt = f" · RTX local: {vram_pct:.0f}% VRAM" if vram.get("available") else ""
    gpu_rem = quota.get("gpu_remaining_hours")
    quota_txt = f" · Cota Kaggle livre: {gpu_rem}h" if gpu_rem is not None else ""

    alerts.append(
        {
            "alarm_key": alarm_key,
            "category": "kaggle",
            "level": level,
            "app": "Kaggle Hub (Qwen4)",
            "model": mdl,
            "project": "Ponte ChatWB → Fallback Local :8080",
            "session_id": disc_tag,
            "session_tokens": max(1, req_count) * 1000,
            "last_turn_tokens": int(last_lat_ms),
            "avg_session_tokens": 1000,
            "ratio_vs_avg": round(max(1.0, last_lat_ms / 10000.0), 2),
            "steps": req_count,
            "ts_utc": str(gw.get("last_request_at") or gw.get("connected_at") or datetime.now(timezone.utc).isoformat()),
            "is_test": False,
            "title": (
                "CRÍTICO KAGGLE: Qwen 4 caiu para Local :8080!"
                if is_red
                else "ATENÇÃO KAGGLE: GPU T4 x2 desligada (Local :8080)"
            ),
            "summary": (
                f"Modelo: {mdl} · Motivo: {reason}{lat_txt}{vram_txt}{quota_txt}\n"
                "As mensagens do ChatWB estão rodando no PC local lento. Clique no semáforo do ChatWB para religar a GPU T4 x2."
            ),
        }
    )
    return alerts


def evaluate_alarms(include_acked: bool = False) -> Dict[str, Any]:
    """Avalia sessões recentes em token_events + Antigravity e retorna alarmes amarelo/vermelho."""
    init_alarm_tables()
    cfg = get_alarm_config()
    if not int(cfg.get("enabled", 1)):
        return {
            "status": "ok",
            "enabled": False,
            "alerts": [],
            "yellow_count": 0,
            "red_count": 0,
            "config": cfg,
            "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        }

    yellow_sess = int(cfg.get("yellow_session_tokens") or 50000)
    red_sess = int(cfg.get("red_session_tokens") or 150000)
    yellow_turn = int(cfg.get("yellow_turn_tokens") or 15000)
    red_turn = int(cfg.get("red_turn_tokens") or 35000)
    yellow_mult = float(cfg.get("yellow_avg_multiplier") or 1.8)
    red_mult = float(cfg.get("red_avg_multiplier") or 3.0)
    lookback_h = int(cfg.get("lookback_hours") or 6)

    now_epoch = time.time()
    recent_cutoff = now_epoch - (lookback_h * 3600)
    baseline_cutoff = now_epoch - (30 * 86400)

    alerts: List[Dict[str, Any]] = []
    with _ALARM_LOCK:
        conn = get_conn()
        try:
            acks = _load_acks(conn)

            # 1. Média histórica por agente (últimos 30 dias, agrupado por sessão — apenas tokens novos sem cache read)
            avg_rows = conn.execute(
                """
                SELECT app, AVG(sess_tok) AS avg_tok
                FROM (
                    SELECT app,
                           CASE WHEN session_id != '' THEN session_id ELSE local_date || ':' || CAST(local_hour AS TEXT) END AS skey,
                           SUM(COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0) + COALESCE(cache_write_tokens, 0)) AS sess_tok
                    FROM token_events
                    WHERE ts_epoch >= ?
                    GROUP BY app, skey
                    HAVING sess_tok >= 500
                )
                GROUP BY app
                """,
                (baseline_cutoff,),
            ).fetchall()
            avg_by_app: Dict[str, float] = {r["app"]: float(r["avg_tok"] or 0.0) for r in avg_rows}

            # 2. Sessões ativas na janela recente (separa tokens novos reais vs cache read e contexto bruto)
            sess_rows = conn.execute(
                """
                SELECT
                    app,
                    CASE WHEN session_id != '' THEN session_id ELSE local_date || ':' || CAST(local_hour AS TEXT) END AS skey,
                    MAX(model) AS model,
                    MAX(project) AS project,
                    COUNT(*) AS turns,
                    COALESCE(SUM(COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0) + COALESCE(cache_write_tokens, 0)), 0) AS session_tokens,
                    COALESCE(MAX(COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0) + COALESCE(cache_write_tokens, 0)), 0) AS max_turn_tokens,
                    COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
                    COALESCE(MAX(total_tokens), 0) AS max_context_tokens,
                    MAX(ts_utc) AS last_ts
                FROM token_events
                WHERE ts_epoch >= ?
                GROUP BY app, skey
                ORDER BY session_tokens DESC
                LIMIT 40
                """,
                (recent_cutoff,),
            ).fetchall()

            for r in sess_rows:
                app_name = str(r["app"])
                skey = str(r["skey"])
                sess_tok = int(r["session_tokens"] or 0)
                max_turn = int(r["max_turn_tokens"] or 0)
                cache_read = int(r["cache_read_tokens"] or 0)
                max_ctx = int(r["max_context_tokens"] or 0)
                avg_tok = avg_by_app.get(app_name, 30000.0)
                ratio = round(sess_tok / max(avg_tok, 1.0), 2) if avg_tok > 0 else 1.0

                is_red = (
                    sess_tok >= red_sess
                    or max_turn >= red_turn
                    or (sess_tok >= 60000 and ratio >= red_mult)
                )
                is_yellow = (
                    not is_red
                    and (
                        sess_tok >= yellow_sess
                        or max_turn >= yellow_turn
                        or (sess_tok >= 20000 and ratio >= yellow_mult)
                    )
                )
                if not is_red and not is_yellow:
                    continue

                level = "red" if is_red else "yellow"
                alarm_key = f"session:{app_name}:{skey}"
                if not include_acked and _is_suppressed_by_ack(acks.get(alarm_key), level, sess_tok, 0):
                    continue

                reasons: List[str] = []
                if sess_tok >= (red_sess if is_red else yellow_sess):
                    reasons.append(f"conversa em {_fmt_int(sess_tok)} tokens novos")
                if max_turn >= (red_turn if is_red else yellow_turn):
                    reasons.append(f"pico de {_fmt_int(max_turn)} novos num turno")
                if ratio >= (red_mult if is_red else yellow_mult):
                    reasons.append(f"{ratio:.1f}x acima da média ({_fmt_int(int(avg_tok))})")
                if cache_read > 0:
                    cache_pct = int(round((cache_read / max(cache_read + sess_tok, 1)) * 100))
                    reasons.append(f"cache {_fmt_int(cache_read)} ({cache_pct}%) · janela até {_fmt_int(max_ctx)}")
                reason_txt = " · ".join(reasons) if reasons else f"{_fmt_int(sess_tok)} tokens novos"

                proj = str(r["project"] or "").strip() or "(sem projeto)"
                mdl = str(r["model"] or "desconhecido")
                alerts.append(
                    {
                        "alarm_key": alarm_key,
                        "level": level,
                        "app": app_name,
                        "model": mdl,
                        "project": proj,
                        "session_id": skey,
                        "session_tokens": sess_tok,
                        "last_turn_tokens": max_turn,
                        "cache_read_tokens": cache_read,
                        "max_context_tokens": max_ctx,
                        "avg_session_tokens": int(avg_tok),
                        "ratio_vs_avg": ratio,
                        "steps": int(r["turns"] or 0),
                        "ts_utc": str(r["last_ts"]),
                        "is_test": False,
                        "title": (
                            f"CRÍTICO: {app_name}"
                            if is_red
                            else f"ATENÇÃO: {app_name}"
                        ),
                        "summary": (
                            f"Modelo: {mdl} · Projeto: {proj}\n{reason_txt}. "
                            + (
                                "Abra uma nova conversa ou reduza contexto/MCPs para preservar sua cota."
                                if is_red
                                else "Acompanhe o consumo desta conversa."
                            )
                        ),
                    }
                )

            # 3. Passos/loops do Antigravity
            alerts.extend(_scan_antigravity_steps(cfg, acks, include_acked))

            # 3.5 Alertas de espaço em disco (DiskPulse: >3 GB amarelo, >5 GB vermelho)
            for da in evaluate_disk_alerts():
                if not include_acked and _is_suppressed_by_ack(
                    acks.get(da["alarm_key"]),
                    da["level"],
                    int(da.get("session_tokens") or 0),
                    0,
                ):
                    continue
                alerts.append(da)

            # 3.6 Alertas do Kaggle Hub (queda de GPU T4 x2 para fallback local :8080)
            alerts.extend(_scan_kaggle_hub_alerts(acks, include_acked))
        finally:
            conn.close()

        # 4. Alertas de teste ativos
        alerts.extend(_TEST_ALERTS)

    for a in alerts:
        a.setdefault("category", "token")

    alerts.sort(key=lambda a: (0 if a["level"] == "red" else 1, -int(a.get("session_tokens") or 0)))
    red_count = sum(1 for a in alerts if a["level"] == "red")
    yellow_count = sum(1 for a in alerts if a["level"] == "yellow")
    overall = "red" if red_count > 0 else ("yellow" if yellow_count > 0 else "ok")

    return {
        "status": overall,
        "enabled": True,
        "alerts": alerts[:20],
        "yellow_count": yellow_count,
        "red_count": red_count,
        "config": cfg,
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
    }

