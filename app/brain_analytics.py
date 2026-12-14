from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import httpx

from .config import DATA_DIR
from .db import get_autopilot_rules, get_conn


def get_brain_and_sovereignty_report(days: int = 30) -> Dict[str, Any]:
    """
    Ideias Revolucionárias 2 & 3:
    - Radar de Soberania Local (Cloud vs Local GPU llama-server/Ollama) + Offload Candidates
    - ROI Real do Modo Caveman (cruzando caveman_sessions)
    - Auditor de MCP Payloads (mcp_tool_events)
    - Budget Status para agentes MCP / JV2
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(days, 1))).timestamp()
    rules = get_autopilot_rules()
    offload_cap = int(rules.get("local_offload_max_input_tokens") or 1500)

    conn = get_conn()
    try:
        # 1. Local vs Cloud Sovereignty
        sov = dict(
            conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN is_local = 1 THEN total_tokens ELSE 0 END), 0) AS local_tokens,
                    COALESCE(SUM(CASE WHEN is_local = 0 THEN total_tokens ELSE 0 END), 0) AS cloud_tokens,
                    COALESCE(SUM(CASE WHEN is_local = 1 THEN 1 ELSE 0 END), 0) AS local_calls,
                    COALESCE(SUM(CASE WHEN is_local = 0 THEN 1 ELSE 0 END), 0) AS cloud_calls,
                    COALESCE(SUM(saved_usd), 0.0) AS total_saved_usd,
                    COALESCE(SUM(cost_usd), 0.0) AS total_cost_usd
                FROM token_events
                WHERE ts_epoch >= ?
                """,
                (cutoff,),
            ).fetchone()
        )
        total_tok = (sov["local_tokens"] or 0) + (sov["cloud_tokens"] or 0)
        sov["sovereignty_pct"] = round((sov["local_tokens"] / total_tok) * 100.0, 2) if total_tok > 0 else 0.0

        # 2. Cloud calls that are strong candidates to offload to local llama-server :8080 (small input & output)
        offload_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    app,
                    model,
                    COUNT(*) AS candidate_calls,
                    COALESCE(SUM(total_tokens), 0) AS candidate_tokens,
                    COALESCE(SUM(cost_usd), 0.0) AS avoidable_usd,
                    ROUND(AVG(input_tokens), 0) AS avg_input,
                    ROUND(AVG(output_tokens), 0) AS avg_output
                FROM token_events
                WHERE ts_epoch >= ?
                  AND is_local = 0
                  AND input_tokens > 0
                  AND input_tokens <= ?
                  AND output_tokens <= 800
                GROUP BY app, model
                ORDER BY avoidable_usd DESC, candidate_calls DESC
                LIMIT 10
                """,
                (cutoff, offload_cap),
            ).fetchall()
        ]

        # 3. Caveman ROI telemetry
        cav_rows = conn.execute(
            """
            SELECT mode, COUNT(*) AS sessions, COALESCE(SUM(turns), 0) AS turns,
                   COALESCE(SUM(output_tokens), 0) AS output_tokens,
                   COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens
            FROM caveman_sessions
            GROUP BY mode
            ORDER BY output_tokens DESC
            """
        ).fetchall()
        caveman_modes = []
        total_cav_sessions = 0
        cav_active_tokens = 0
        cav_none_tokens = 0
        for r in cav_rows:
            d = dict(r)
            turns = d["turns"] or 1
            d["avg_output_per_turn"] = round(d["output_tokens"] / turns, 1)
            caveman_modes.append(d)
            total_cav_sessions += d["sessions"]
            if (d["mode"] or "none").lower() not in ("none", "off", "null", ""):
                cav_active_tokens += d["output_tokens"]
            else:
                cav_none_tokens += d["output_tokens"]

        # 4. MCP Tool Payload Auditors
        mcp_tools = [
            dict(r)
            for r in conn.execute(
                """
                SELECT server_name, tool_name, COUNT(*) AS calls,
                       COALESCE(SUM(est_payload_tokens), 0) AS total_tokens,
                       ROUND(AVG(est_payload_tokens), 0) AS avg_tokens,
                       ROUND(AVG(latency_ms), 0) AS avg_latency_ms
                FROM mcp_tool_events
                WHERE ts_epoch >= ?
                GROUP BY server_name, tool_name
                ORDER BY total_tokens DESC
                LIMIT 15
                """,
                (cutoff,),
            ).fetchall()
        ]

        # 5. Today's budget status (for MCP / JV2 query)
        today_str = datetime.now().strftime("%Y-%m-%d")
        today_row = dict(
            conn.execute(
                """
                SELECT COUNT(*) AS calls, COALESCE(SUM(total_tokens), 0) AS tokens,
                       COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                       COALESCE(SUM(saved_usd), 0.0) AS saved_usd
                FROM token_events
                WHERE local_date = ?
                """,
                (today_str,),
            ).fetchone()
        )
        daily_budget = int(rules.get("daily_token_budget") or 5000000)
        today_row["daily_budget"] = daily_budget
        today_row["budget_used_pct"] = (
            round((today_row["tokens"] / daily_budget) * 100.0, 1) if daily_budget > 0 else 0.0
        )

        return {
            "sovereignty": sov,
            "offload_candidates": offload_rows,
            "offload_max_input_tokens": offload_cap,
            "caveman": {
                "total_sessions": total_cav_sessions,
                "active_mode_output_tokens": cav_active_tokens,
                "normal_mode_output_tokens": cav_none_tokens,
                "by_mode": caveman_modes,
            },
            "mcp_vampires": mcp_tools,
            "today_budget": today_row,
        }
    finally:
        conn.close()


def generate_obsidian_digest_markdown(days: int = 1) -> str:
    today_str = datetime.now().strftime("%Y-%m-%d")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(days, 1))).timestamp()
    conn = get_conn()
    try:
        totals = dict(
            conn.execute(
                """
                SELECT COUNT(*) AS calls, COALESCE(SUM(total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                       COALESCE(SUM(saved_usd), 0.0) AS saved_usd
                FROM token_events WHERE ts_epoch >= ?
                """,
                (cutoff,),
            ).fetchone()
        )
        apps = [
            dict(r)
            for r in conn.execute(
                """
                SELECT app, COUNT(*) AS calls, COALESCE(SUM(total_tokens), 0) AS tokens,
                       COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                FROM token_events WHERE ts_epoch >= ?
                GROUP BY app ORDER BY tokens DESC
                """,
                (cutoff,),
            ).fetchall()
        ]
        models = [
            dict(r)
            for r in conn.execute(
                """
                SELECT model, COUNT(*) AS calls, COALESCE(SUM(total_tokens), 0) AS tokens
                FROM token_events WHERE ts_epoch >= ?
                GROUP BY model ORDER BY tokens DESC LIMIT 8
                """,
                (cutoff,),
            ).fetchall()
        ]
    finally:
        conn.close()

    lines = [
        f"# WB TokenPulse — Digest {today_str}",
        f"_Gerado automaticamente em {now_str} (janela: últimos {days} dia(s))_",
        "",
        "## Resumo Executivo",
        f"- **Chamadas totais:** {totals['calls']:,}",
        f"- **Tokens totais:** {totals['total_tokens']:,}",
        f"- **Custo estimado (API):** ${totals['cost_usd']:.4f}",
        f"- **Custo evitado (Cache / Rotas Gratuitas / GPU Local):** ${totals['saved_usd']:.4f}",
        "",
        "## Consumo por Aplicativo",
        "| App | Chamadas | Tokens | Custo Estimado |",
        "|---|---:|---:|---:|",
    ]
    for a in apps:
        lines.append(f"| {a['app']} | {a['calls']:,} | {a['tokens']:,} | ${a['cost_usd']:.4f} |")

    lines += [
        "",
        "## Top Modelos",
        "| Modelo | Chamadas | Tokens |",
        "|---|---:|---:|",
    ]
    for m in models:
        lines.append(f"| `{m['model']}` | {m['calls']:,} | {m['tokens']:,} |")

    return "\n".join(lines) + "\n"


async def save_digest_local_and_obsidian(days: int = 1, obsidian_token: str = "") -> Dict[str, Any]:
    md = generate_obsidian_digest_markdown(days=days)
    today_str = datetime.now().strftime("%Y-%m-%d")
    digests_dir = DATA_DIR / "digests"
    digests_dir.mkdir(parents=True, exist_ok=True)
    local_file = digests_dir / f"TokenPulse-Digest-{today_str}.md"
    local_file.write_text(md, encoding="utf-8")

    obsidian_pushed = False
    obsidian_msg = "Digest salvo localmente (Obsidian REST API sem token ou offline)."
    if obsidian_token:
        try:
            url = f"http://127.0.0.1:27124/vault/Backbone%20do%20C%C3%A9rebro/TokenPulse-Digest-{today_str}.md"
            async with httpx.AsyncClient(timeout=3.0) as client:
                r = await client.put(
                    url,
                    content=md.encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {obsidian_token}",
                        "Content-Type": "text/markdown",
                    },
                )
                if r.status_code in (200, 201, 204):
                    obsidian_pushed = True
                    obsidian_msg = "Enviado com sucesso ao Obsidian (/Backbone do Cérebro/)."
                else:
                    obsidian_msg = f"Obsidian retornou HTTP {r.status_code} (cópia local salva)."
        except Exception as e:
            obsidian_msg = f"Obsidian inacessível ({e}); cópia local salva."

    return {
        "local_path": str(local_file),
        "obsidian_pushed": obsidian_pushed,
        "message": obsidian_msg,
        "markdown": md,
    }
