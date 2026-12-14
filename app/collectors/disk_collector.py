"""WB TokenPulse — DiskPulse: Monitoramento Inteligente de Espaço em Disco, Delta por Pasta e Forensics de Agentes."""

from __future__ import annotations

import heapq
import json
import os
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil

from ..db import get_conn

_DISK_LOCK = threading.RLock()
_SCAN_IN_PROGRESS = False
_LAST_SCAN_META: Dict[str, Any] = {
    "status": "idle",
    "last_scan_utc": "",
    "last_duration_sec": 0.0,
    "last_trigger": "startup",
    "drives_scanned": [],
    "folders_indexed": 0,
    "error": "",
}
# Cache em memória para Watcher leve (drive -> último free_bytes observado)
_LAST_WATCH_FREE: Dict[str, int] = {}
# Cache incremental de subárvores (path -> (dir_mtime, size_bytes, file_count, latest_mtime, top_files))
_SUBTREE_CACHE: Dict[str, Tuple[float, int, int, float, List[Tuple[int, str, float]]]] = {}
# Cache de I/O de processos para calcular taxa de escrita (pid -> (ts, write_bytes))
_PROC_IO_CACHE: Dict[int, Tuple[float, int]] = {}
_LAST_TOP_WRITERS: List[Dict[str, Any]] = []

GB = 1024 * 1024 * 1024
MB = 1024 * 1024

DEFAULT_DISK_CONFIG: Dict[str, Any] = {
    "enabled": 1,
    "yellow_gb": 3.0,
    "red_gb": 5.0,
    "scan_interval_sec": 600,
    "watch_interval_sec": 20,
    "watch_trigger_mb": 200.0,
    "max_depth": 3,
    "min_drive_gb": 2.0,
}

# Pastas ignoradas para evitar loops de symlink, travamento de ACL ou ruído de SO
_WIN_SKIP_NAMES = {
    "$recycle.bin",
    "system volume information",
    "config.msi",
    "recovery",
    "msocache",
    "perflogs",
    "winsxs",
    "servicing",
    "installer",
    "system32",
    "syswow64",
}

_LINUX_SKIP_PREFIXES = ("/proc", "/sys", "/dev", "/run", "/mnt", "/media")

# Regras de Forensics de Agentes & Origem Provável (Proposta 1)
_ATTRIBUTION_RULES: List[Tuple[Tuple[str, ...], str]] = [
    ((".codex", "openai.codex", "codex"), "Codex"),
    ((".claude", "anthropic", "claude"), "Claude"),
    ((".gemini", "antigravity"), "Antigravity / Gemini"),
    (("chatwb", "qwen-studio-local", "craft-projects"), "ChatWB / Craft"),
    (("roteadorwb", "freellmapi", "omniroute", "wb token", "tokenpulse"), "WB Routers / TokenPulse"),
    (("jv2", "commander", "cwb", "2 vier"), "Ecossistema JV2 / CWB"),
    (("ollama", "llama", "gguf", "huggingface", "comfyui", "stable-diffusion", "models"), "IA Local / Modelos"),
    (("docker", "wsl", "ext4.vhdx", "containers"), "Docker / WSL"),
    (("node_modules", ".venv", "venv", "__pycache__", ".npm", ".cache", "pip", ".cargo", ".gradle", "nuget"), "Cache / Build Dev"),
    (("downloads", "videos", "filmes", "steam", "epic games", "games", "jogos"), "Downloads / Mídia"),
    (("temp", "tmp", "logs", "crashdumps", "wer"), "Temp / Logs"),
    (("appdata", "programdata", "program files"), "Apps / Sistema"),
]


def classify_attribution(folder_path: str) -> str:
    low = folder_path.lower().replace("/", "\\")
    for needles, label in _ATTRIBUTION_RULES:
        if any(n in low for n in needles):
            return label
    return "Pasta do Usuário"


def get_disk_config() -> Dict[str, Any]:
    with _DISK_LOCK:
        conn = get_conn()
        try:
            row = conn.execute("SELECT * FROM disk_alarm_config WHERE id = 1").fetchone()
            return dict(row) if row else dict(DEFAULT_DISK_CONFIG)
        finally:
            conn.close()


def update_disk_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    allowed = set(DEFAULT_DISK_CONFIG.keys())
    clean: Dict[str, Any] = {}
    for k, v in patch.items():
        if k not in allowed:
            continue
        if k in ("yellow_gb", "red_gb", "watch_trigger_mb", "min_drive_gb"):
            clean[k] = max(0.1, float(v))
        elif k in ("enabled", "scan_interval_sec", "watch_interval_sec", "max_depth"):
            clean[k] = int(v)
    if "yellow_gb" in clean and "red_gb" in clean and clean["red_gb"] < clean["yellow_gb"]:
        clean["red_gb"] = round(clean["yellow_gb"] + 1.0, 2)
    if not clean:
        return get_disk_config()
    clean["updated_at"] = datetime.now(timezone.utc).isoformat()
    set_clause = ", ".join(f"{k} = :{k}" for k in clean)
    with _DISK_LOCK:
        conn = get_conn()
        try:
            conn.execute(f"UPDATE disk_alarm_config SET {set_clause} WHERE id = 1", clean)
            conn.commit()
        finally:
            conn.close()
    return get_disk_config()


def list_whitelist() -> List[Dict[str, Any]]:
    with _DISK_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT folder_path, note, whitelisted_bytes, created_at FROM disk_whitelist ORDER BY created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def add_whitelist(folder_path: str, note: str = "", whitelisted_bytes: int = 0) -> Dict[str, Any]:
    norm = str(Path(folder_path))
    now_iso = datetime.now(timezone.utc).isoformat()
    with _DISK_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO disk_whitelist (folder_path, note, whitelisted_bytes, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(folder_path) DO UPDATE SET
                    note = excluded.note,
                    whitelisted_bytes = excluded.whitelisted_bytes,
                    created_at = excluded.created_at
                """,
                (norm, note[:200], int(whitelisted_bytes), now_iso),
            )
            conn.commit()
        finally:
            conn.close()
    return {"ok": True, "folder_path": norm, "whitelisted_bytes": int(whitelisted_bytes)}


def remove_whitelist(folder_path: str) -> Dict[str, Any]:
    norm = str(Path(folder_path))
    with _DISK_LOCK:
        conn = get_conn()
        try:
            cur = conn.execute("DELETE FROM disk_whitelist WHERE folder_path = ?", (norm,))
            conn.commit()
            return {"ok": True, "removed": cur.rowcount}
        finally:
            conn.close()


def discover_drives(min_drive_gb: float = 2.0) -> List[Dict[str, Any]]:
    """Lista discos físicos/locais montados (Windows e Linux), filtrando partições minúsculas."""
    drives: List[Dict[str, Any]] = []
    seen: set[str] = set()
    min_bytes = int(min_drive_gb * GB)

    for part in psutil.disk_partitions(all=False):
        mp = part.mountpoint
        if not mp or mp in seen:
            continue
        if os.name == "nt":
            if "cdrom" in (part.opts or "").lower() or not part.fstype:
                continue
        else:
            if any(mp.startswith(p) for p in _LINUX_SKIP_PREFIXES):
                continue
            if part.fstype in ("squashfs", "tmpfs", "devtmpfs", "overlay"):
                continue
        try:
            usage = psutil.disk_usage(mp)
        except OSError:
            continue
        if usage.total < min_bytes:
            continue
        seen.add(mp)
        drives.append(
            {
                "drive": mp,
                "fstype": part.fstype or "",
                "total_bytes": int(usage.total),
                "used_bytes": int(usage.used),
                "free_bytes": int(usage.free),
                "pct_used": round(float(usage.percent), 1),
            }
        )
    drives.sort(key=lambda d: d["drive"])
    return drives


def sample_top_disk_writers(limit: int = 8) -> List[Dict[str, Any]]:
    """Proposta 1: Amostra processos com maior escrita em disco via psutil (delta MB/s + total escrito)."""
    global _LAST_TOP_WRITERS
    now = time.time()
    writers: List[Dict[str, Any]] = []
    seen_pids: set[int] = set()

    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pid = int(proc.info["pid"])
            if pid <= 4:
                continue
            io_c = proc.io_counters()
            if io_c is None:
                continue
            wb = int(getattr(io_c, "write_bytes", 0) or 0)
            seen_pids.add(pid)
            prev = _PROC_IO_CACHE.get(pid)
            rate_bps = 0.0
            delta_b = 0
            if prev is not None:
                dt = max(now - prev[0], 0.5)
                delta_b = max(0, wb - prev[1])
                rate_bps = delta_b / dt
            _PROC_IO_CACHE[pid] = (now, wb)
            if delta_b >= 256 * 1024 or wb >= 100 * MB:
                writers.append(
                    {
                        "pid": pid,
                        "name": str(proc.info.get("name") or "processo"),
                        "delta_mb": round(delta_b / MB, 2),
                        "rate_mb_s": round(rate_bps / MB, 2),
                        "total_written_mb": round(wb / MB, 1),
                    }
                )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            continue

    # Limpa PIDs mortos do cache
    for pid in list(_PROC_IO_CACHE.keys()):
        if pid not in seen_pids:
            _PROC_IO_CACHE.pop(pid, None)

    writers.sort(key=lambda w: (-w["rate_mb_s"], -w["delta_mb"], -w["total_written_mb"]))
    _LAST_TOP_WRITERS = writers[:limit]
    return _LAST_TOP_WRITERS


def check_drive_deltas() -> List[str]:
    """Proposta 2: Watcher ultraleve (~0.1 ms). Retorna drives cujo espaço livre caiu >= watch_trigger_mb."""
    cfg = get_disk_config()
    if not int(cfg.get("enabled", 1)):
        return []
    trigger_bytes = int(float(cfg.get("watch_trigger_mb", 200.0)) * MB)
    drives = discover_drives(float(cfg.get("min_drive_gb", 2.0)))
    sample_top_disk_writers()

    triggered: List[str] = []
    for d in drives:
        mp = d["drive"]
        free_b = d["free_bytes"]
        prev_free = _LAST_WATCH_FREE.get(mp)
        _LAST_WATCH_FREE[mp] = free_b
        if prev_free is not None and (prev_free - free_b) >= trigger_bytes:
            triggered.append(mp)
    return triggered


def _should_skip_dir(name: str, full_path: str) -> bool:
    low = name.lower()
    if os.name == "nt":
        if low in _WIN_SKIP_NAMES:
            return True
    else:
        if any(full_path.startswith(p) for p in _LINUX_SKIP_PREFIXES):
            return True
    return False


def _scan_drive_tree(
    drive: str,
    max_depth: int,
    today_start_epoch: float,
    cut_6h: float,
    cut_24h: float,
    cut_7d: float,
    use_cache: bool = True,
) -> List[Dict[str, Any]]:
    """Varre uma unidade usando os.scandir sem seguir symlinks e coleta estatísticas por pasta até max_depth."""
    indexed: List[Dict[str, Any]] = []

    def _walk(
        path: str, depth: int
    ) -> Tuple[int, int, int, int, int, int, float, List[Tuple[int, str, float]]]:
        """Retorna: (size, files, today_b, b6h, b24h, b7d, latest_mtime, top_files)."""
        total_size = 0
        total_files = 0
        today_b = 0
        b6h = 0
        b24h = 0
        b7d = 0
        latest_m = 0.0
        top_files: List[Tuple[int, str, float]] = []

        # Trava de profundidade contra árvores patológicas (ex.: node_modules aninhados)
        if depth > 16:
            return 0, 0, 0, 0, 0, 0, 0.0, []

        # Para subárvores imediatamente abaixo de max_depth, usa cache de mtime se não mudou
        dir_mtime = 0.0
        if use_cache and depth == max_depth + 1:
            try:
                dir_mtime = os.stat(path).st_mtime
                cached = _SUBTREE_CACHE.get(path)
                if cached is not None and cached[0] == dir_mtime and cached[3] < cut_7d:
                    return cached[1], cached[2], 0, 0, 0, 0, cached[3], list(cached[4])
            except OSError:
                pass

        try:
            with os.scandir(path) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            sz = int(st.st_size)
                            mt = float(st.st_mtime)
                            ct = float(getattr(st, "st_ctime", mt))
                            eff_t = max(mt, ct)

                            total_size += sz
                            total_files += 1
                            if eff_t > latest_m:
                                latest_m = eff_t
                            if eff_t >= today_start_epoch:
                                today_b += sz
                            if eff_t >= cut_6h:
                                b6h += sz
                            if eff_t >= cut_24h:
                                b24h += sz
                            if eff_t >= cut_7d:
                                b7d += sz

                            if sz >= 10 * MB:
                                item = (sz, entry.path, eff_t)
                                if len(top_files) < 5:
                                    heapq.heappush(top_files, item)
                                elif sz > top_files[0][0]:
                                    heapq.heapreplace(top_files, item)
                        elif entry.is_dir(follow_symlinks=False):
                            if _should_skip_dir(entry.name, entry.path):
                                continue
                            (
                                c_sz,
                                c_fl,
                                c_tod,
                                c_6h,
                                c_24h,
                                c_7d,
                                c_lat,
                                c_top,
                            ) = _walk(entry.path, depth + 1)
                            total_size += c_sz
                            total_files += c_fl
                            today_b += c_tod
                            b6h += c_6h
                            b24h += c_24h
                            b7d += c_7d
                            if c_lat > latest_m:
                                latest_m = c_lat
                            for item in c_top:
                                if len(top_files) < 5:
                                    heapq.heappush(top_files, item)
                                elif item[0] > top_files[0][0]:
                                    heapq.heapreplace(top_files, item)
                    except (OSError, PermissionError):
                        continue
        except (OSError, PermissionError):
            pass

        if depth == max_depth + 1 and dir_mtime > 0.0:
            if len(_SUBTREE_CACHE) > 25000:
                _SUBTREE_CACHE.clear()
            _SUBTREE_CACHE[path] = (dir_mtime, total_size, total_files, latest_m, list(top_files))

        # Registra pastas relevantes (depth 1..max_depth) com pelo menos 50 MB ou 10 MB recentes
        if 1 <= depth <= max_depth and (total_size >= 50 * MB or today_b >= 10 * MB or b24h >= 10 * MB):
            top_sorted = sorted(top_files, key=lambda x: -x[0])[:5]
            indexed.append(
                {
                    "drive": drive,
                    "folder_path": path,
                    "folder_name": os.path.basename(path) or path,
                    "depth": depth,
                    "size_bytes": total_size,
                    "file_count": total_files,
                    "today_added_bytes": today_b,
                    "recent_6h_bytes": b6h,
                    "recent_24h_bytes": b24h,
                    "recent_7d_bytes": b7d,
                    "latest_mtime": latest_m,
                    "attribution": classify_attribution(path),
                    "top_files_json": json.dumps(
                        [
                            {"name": os.path.basename(p), "path": p, "size_bytes": s, "mtime": t}
                            for s, p, t in top_sorted
                        ],
                        ensure_ascii=False,
                    ),
                }
            )

        return total_size, total_files, today_b, b6h, b24h, b7d, latest_m, top_files

    _walk(drive, 0)
    return indexed


def _prune_old_snapshots(conn) -> None:
    """Mantém últimos 2 dias completos e 1 scan/dia até 30 dias para evitar crescimento do SQLite."""
    now = time.time()
    cutoff_30d = now - 30 * 86400
    cutoff_48h = now - 48 * 3600
    conn.execute("DELETE FROM disk_folder_snapshots WHERE ts_epoch < ?", (cutoff_30d,))
    conn.execute("DELETE FROM disk_drive_snapshots WHERE ts_epoch < ?", (cutoff_30d,))
    # Entre 48h e 30d, mantém apenas o último scan_id de cada (drive, local_date)
    conn.execute(
        """
        DELETE FROM disk_folder_snapshots
        WHERE ts_epoch < ?
          AND scan_id NOT IN (
              SELECT MAX(scan_id)
              FROM disk_folder_snapshots
              WHERE ts_epoch < ?
              GROUP BY drive, local_date
          )
        """,
        (cutoff_48h, cutoff_48h),
    )


def run_disk_scan(target_drives: Optional[List[str]] = None, trigger: str = "scheduled") -> Dict[str, Any]:
    """Executa varredura paralela por unidade e grava snapshots no SQLite."""
    global _SCAN_IN_PROGRESS
    with _DISK_LOCK:
        if _SCAN_IN_PROGRESS:
            return {"ok": False, "busy": True, "meta": dict(_LAST_SCAN_META)}
        _SCAN_IN_PROGRESS = True
        _LAST_SCAN_META["status"] = "scanning"
        _LAST_SCAN_META["last_trigger"] = trigger
        _LAST_SCAN_META["error"] = ""

    t0 = time.perf_counter()
    try:
        cfg = get_disk_config()
        all_drives = discover_drives(float(cfg.get("min_drive_gb", 2.0)))
        if target_drives:
            tset = {d.upper().rstrip("\\/") for d in target_drives}
            drives_to_scan = [d for d in all_drives if d["drive"].upper().rstrip("\\/") in tset]
        else:
            drives_to_scan = all_drives

        now_local = datetime.now().astimezone()
        today_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        now_epoch = time.time()
        now_utc = datetime.now(timezone.utc).isoformat()
        local_date = now_local.strftime("%Y-%m-%d")
        cut_6h = now_epoch - 6 * 3600
        cut_24h = now_epoch - 24 * 3600
        cut_7d = now_epoch - 7 * 86400
        max_depth = max(1, min(int(cfg.get("max_depth", 3)), 5))
        scan_id = f"{int(now_epoch)}-{uuid.uuid4().hex[:6]}"

        # Grava snapshot imediato das unidades antes da varredura profunda
        with _DISK_LOCK:
            conn = get_conn()
            try:
                for d in all_drives:
                    _LAST_WATCH_FREE[d["drive"]] = d["free_bytes"]
                    conn.execute(
                        """
                        INSERT INTO disk_drive_snapshots
                            (ts_epoch, ts_utc, local_date, drive, total_bytes, used_bytes, free_bytes, pct_used)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            now_epoch,
                            now_utc,
                            local_date,
                            d["drive"],
                            d["total_bytes"],
                            d["used_bytes"],
                            d["free_bytes"],
                            d["pct_used"],
                        ),
                    )
                conn.commit()
            finally:
                conn.close()

        total_indexed = 0
        done_drives: List[str] = []
        with ThreadPoolExecutor(max_workers=min(4, max(1, len(drives_to_scan)))) as pool:
            futs = {
                pool.submit(
                    _scan_drive_tree,
                    d["drive"],
                    max_depth,
                    today_start,
                    cut_6h,
                    cut_24h,
                    cut_7d,
                    True,
                ): d["drive"]
                for d in drives_to_scan
            }
            for fut in as_completed(futs):
                drv_name = futs[fut]
                try:
                    drv_folders = fut.result()
                except Exception:
                    continue
                done_drives.append(drv_name)
                total_indexed += len(drv_folders)
                with _DISK_LOCK:
                    conn = get_conn()
                    try:
                        if drv_folders:
                            conn.executemany(
                                """
                                INSERT INTO disk_folder_snapshots (
                                    scan_id, ts_epoch, ts_utc, local_date, drive,
                                    folder_path, folder_name, depth, size_bytes, file_count,
                                    today_added_bytes, recent_6h_bytes, recent_24h_bytes, recent_7d_bytes,
                                    latest_mtime, attribution, top_files_json
                                ) VALUES (
                                    :scan_id, :ts_epoch, :ts_utc, :local_date, :drive,
                                    :folder_path, :folder_name, :depth, :size_bytes, :file_count,
                                    :today_added_bytes, :recent_6h_bytes, :recent_24h_bytes, :recent_7d_bytes,
                                    :latest_mtime, :attribution, :top_files_json
                                )
                                """,
                                [
                                    {
                                        **row,
                                        "scan_id": scan_id,
                                        "ts_epoch": now_epoch,
                                        "ts_utc": now_utc,
                                        "local_date": local_date,
                                    }
                                    for row in drv_folders
                                ],
                            )
                        conn.commit()
                    finally:
                        conn.close()
                    _LAST_SCAN_META["drives_scanned"] = list(done_drives)
                    _LAST_SCAN_META["folders_indexed"] = total_indexed

        with _DISK_LOCK:
            conn = get_conn()
            try:
                _prune_old_snapshots(conn)
                conn.commit()
            finally:
                conn.close()

        dur = round(time.perf_counter() - t0, 2)
        with _DISK_LOCK:
            _LAST_SCAN_META.update(
                {
                    "status": "ok",
                    "last_scan_utc": now_utc,
                    "last_duration_sec": dur,
                    "last_trigger": trigger,
                    "drives_scanned": list(done_drives),
                    "folders_indexed": total_indexed,
                    "error": "",
                }
            )
        return {"ok": True, "scan_id": scan_id, "meta": dict(_LAST_SCAN_META)}
    except Exception as exc:
        with _DISK_LOCK:
            _LAST_SCAN_META["status"] = "error"
            _LAST_SCAN_META["error"] = str(exc)
        return {"ok": False, "error": str(exc), "meta": dict(_LAST_SCAN_META)}
    finally:
        with _DISK_LOCK:
            _SCAN_IN_PROGRESS = False


def _period_cutoff(period: str) -> Tuple[float, str]:
    now_local = datetime.now().astimezone()
    now_epoch = time.time()
    p = (period or "today").lower()
    if p == "6h":
        return now_epoch - 6 * 3600, "recent_6h_bytes"
    if p == "24h":
        return now_epoch - 24 * 3600, "recent_24h_bytes"
    if p == "7d":
        return now_epoch - 7 * 86400, "recent_7d_bytes"
    if p == "30d":
        return now_epoch - 30 * 86400, "recent_7d_bytes"
    if p == "baseline":
        return 0.0, ""
    # default: today
    today_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return today_start, "today_added_bytes"


def _compute_folder_deltas(
    period: str = "today",
    drive_filter: str = "all",
    include_parents: bool = False,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    cfg = get_disk_config()
    yellow_b = int(float(cfg.get("yellow_gb", 3.0)) * GB)
    red_b = int(float(cfg.get("red_gb", 5.0)) * GB)
    cutoff_epoch, fresh_col = _period_cutoff(period)

    drives_live = discover_drives(float(cfg.get("min_drive_gb", 2.0)))

    with _DISK_LOCK:
        conn = get_conn()
        try:
            # 1. Delta de cada unidade no período
            for d in drives_live:
                base_row = conn.execute(
                    """
                    SELECT used_bytes, free_bytes, ts_utc
                    FROM disk_drive_snapshots
                    WHERE drive = ? AND ts_epoch >= ?
                    ORDER BY ts_epoch ASC
                    LIMIT 1
                    """,
                    (d["drive"], cutoff_epoch),
                ).fetchone()
                if base_row:
                    d["delta_used_bytes"] = int(d["used_bytes"] - int(base_row["used_bytes"]))
                else:
                    d["delta_used_bytes"] = 0

            # 2. Último scan_id de cada drive
            latest_scans = conn.execute(
                """
                SELECT drive, scan_id, MAX(ts_epoch) AS max_ts
                FROM disk_folder_snapshots
                GROUP BY drive
                """
            ).fetchall()

            whitelist_rows = conn.execute(
                "SELECT folder_path, note, whitelisted_bytes FROM disk_whitelist"
            ).fetchall()
            wl_map = {r["folder_path"]: dict(r) for r in whitelist_rows}

            current_rows: List[Dict[str, Any]] = []
            baseline_map: Dict[str, int] = {}

            for ls in latest_scans:
                drv = str(ls["drive"])
                if drive_filter and drive_filter.lower() != "all":
                    if drv.upper().rstrip("\\/") != drive_filter.upper().rstrip("\\/"):
                        continue
                latest_sid = str(ls["scan_id"])

                # Busca scan de referência (baseline do período) para este drive
                ref_row = conn.execute(
                    """
                    SELECT scan_id
                    FROM disk_folder_snapshots
                    WHERE drive = ? AND ts_epoch >= ?
                    ORDER BY ts_epoch ASC
                    LIMIT 1
                    """,
                    (drv, cutoff_epoch),
                ).fetchone()
                ref_sid = str(ref_row["scan_id"]) if ref_row else ""

                if ref_sid and ref_sid != latest_sid:
                    ref_folders = conn.execute(
                        "SELECT folder_path, size_bytes FROM disk_folder_snapshots WHERE scan_id = ? AND drive = ?",
                        (ref_sid, drv),
                    ).fetchall()
                    for rf in ref_folders:
                        baseline_map[str(rf["folder_path"])] = int(rf["size_bytes"])

                cur_folders = conn.execute(
                    "SELECT * FROM disk_folder_snapshots WHERE scan_id = ? AND drive = ?",
                    (latest_sid, drv),
                ).fetchall()
                for cf in cur_folders:
                    current_rows.append(dict(cf))
        finally:
            conn.close()

    # Calcula added_bytes combinando delta real de snapshot + arquivos novos/modificados no período
    enriched: List[Dict[str, Any]] = []
    for r in current_rows:
        fp = str(r["folder_path"])
        sz = int(r["size_bytes"] or 0)
        has_ref = fp in baseline_map
        snap_delta = (sz - baseline_map[fp]) if has_ref else 0
        fresh_b = int(r.get(fresh_col) or 0) if fresh_col else 0

        if period.lower() == "baseline":
            added_b = max(0, snap_delta) if baseline_map else fresh_b
        else:
            added_b = max(snap_delta, fresh_b)

        wl = wl_map.get(fp)
        eff_for_alarm = added_b
        if wl:
            # Só volta a alarmar se crescer acima do tamanho aprovado
            over_wl = max(0, sz - int(wl.get("whitelisted_bytes") or 0))
            eff_for_alarm = min(added_b, over_wl)

        if eff_for_alarm >= red_b:
            severity = "red"
        elif eff_for_alarm >= yellow_b:
            severity = "yellow"
        else:
            severity = "ok"

        try:
            top_files = json.loads(r.get("top_files_json") or "[]")
        except Exception:
            top_files = []

        enriched.append(
            {
                "drive": r["drive"],
                "folder_path": fp,
                "folder_name": r["folder_name"],
                "depth": int(r["depth"]),
                "size_bytes": sz,
                "size_gb": round(sz / GB, 2),
                "added_bytes": int(added_b),
                "added_gb": round(added_b / GB, 2),
                "snapshot_delta_bytes": int(snap_delta),
                "fresh_bytes": int(fresh_b),
                "file_count": int(r.get("file_count") or 0),
                "latest_mtime": float(r.get("latest_mtime") or 0.0),
                "latest_mtime_utc": (
                    datetime.fromtimestamp(float(r["latest_mtime"]), tz=timezone.utc).isoformat()
                    if float(r.get("latest_mtime") or 0.0) > 0
                    else ""
                ),
                "attribution": r.get("attribution") or "Pasta do Usuário",
                "severity": severity,
                "whitelisted": bool(wl),
                "whitelist_note": wl.get("note", "") if wl else "",
                "top_files": top_files,
                "is_leaf_culprit": True,
            }
        )

    # Marca pastas-pai que apenas ecoam (>= 85%) o crescimento de uma subpasta já listada
    by_path = {e["folder_path"]: e for e in enriched}
    for e in enriched:
        parent = os.path.dirname(e["folder_path"])
        p_obj = by_path.get(parent)
        if p_obj and p_obj["added_bytes"] > 0 and e["added_bytes"] >= p_obj["added_bytes"] * 0.85:
            p_obj["is_leaf_culprit"] = False

    if not include_parents:
        filtered = [e for e in enriched if e["is_leaf_culprit"]]
    else:
        filtered = enriched

    return drives_live, filtered, cfg


def query_disk_dashboard(
    period: str = "today",
    drive: str = "all",
    severity: str = "all",
    sort_by: str = "added_desc",
    search: str = "",
    include_parents: bool = False,
    limit: int = 80,
) -> Dict[str, Any]:
    drives, folders, cfg = _compute_folder_deltas(
        period=period, drive_filter=drive, include_parents=include_parents
    )

    red_count = sum(1 for f in folders if f["severity"] == "red")
    yellow_count = sum(1 for f in folders if f["severity"] == "yellow")
    total_added_bytes = sum(f["added_bytes"] for f in folders if f["is_leaf_culprit"])

    items = folders
    sev_f = (severity or "all").lower()
    if sev_f in ("red", "yellow"):
        items = [f for f in items if f["severity"] == sev_f]
    elif sev_f == "alerts":
        items = [f for f in items if f["severity"] in ("red", "yellow")]

    q = (search or "").strip().lower()
    if q:
        items = [
            f
            for f in items
            if q in f["folder_path"].lower()
            or q in f["folder_name"].lower()
            or q in f["attribution"].lower()
        ]

    # Ordenação solicitada pela barra superior
    sb = (sort_by or "added_desc").lower()
    if sb == "size_desc":
        items.sort(key=lambda x: (-x["size_bytes"], -x["added_bytes"]))
    elif sb == "name_asc":
        items.sort(key=lambda x: x["folder_name"].lower())
    elif sb == "name_desc":
        items.sort(key=lambda x: x["folder_name"].lower(), reverse=True)
    elif sb == "recent_desc":
        items.sort(key=lambda x: (-x["latest_mtime"], -x["added_bytes"]))
    else:  # added_desc (padrão: maiores pastas adicionadas primeiro)
        items.sort(key=lambda x: (-x["added_bytes"], -x["size_bytes"]))

    return {
        "drives": drives,
        "folders": items[: max(1, min(limit, 300))],
        "total_matched": len(items),
        "summary": {
            "red_count": red_count,
            "yellow_count": yellow_count,
            "total_added_gb": round(total_added_bytes / GB, 2),
            "period": period,
        },
        "top_writers": list(_LAST_TOP_WRITERS),
        "config": cfg,
        "scan_meta": dict(_LAST_SCAN_META),
        "whitelist_count": len(list_whitelist()),
    }


def evaluate_disk_alerts() -> List[Dict[str, Any]]:
    """Retorna alertas 🟡 (>3 GB) e 🔴 (>5 GB) de disco no formato unificado do app/alerts.py."""
    cfg = get_disk_config()
    if not int(cfg.get("enabled", 1)):
        return []
    _, folders, _ = _compute_folder_deltas(period="today", drive_filter="all", include_parents=False)
    alerts: List[Dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    for f in folders:
        if f["severity"] not in ("red", "yellow"):
            continue
        is_red = f["severity"] == "red"
        added_gb = f["added_gb"]
        total_gb = f["size_gb"]
        drv = f["drive"]
        fpath = f["folder_path"]
        attr = f["attribution"]
        alerts.append(
            {
                "alarm_key": f"disk:{fpath.lower()}",
                "category": "disk",
                "level": f["severity"],
                "app": f"Disco {drv}",
                "model": attr,
                "project": fpath,
                "folder_path": fpath,
                "drive": drv,
                "attribution": attr,
                "added_gb": added_gb,
                "size_gb": total_gb,
                "session_id": fpath,
                # Reaproveita campo numérico de escala no sistema de ack (+25% re-dispara!)
                "session_tokens": int(f["added_bytes"] // MB),
                "last_turn_tokens": 0,
                "avg_session_tokens": int(float(cfg.get("yellow_gb", 3.0)) * 1024),
                "ratio_vs_avg": round(added_gb / max(float(cfg.get("yellow_gb", 3.0)), 0.1), 2),
                "steps": int(f["file_count"]),
                "ts_utc": f["latest_mtime_utc"] or now_iso,
                "is_test": False,
                "title": (
                    f"CRÍTICO DISCO {drv}: +{added_gb:.2f} GB em {f['folder_name']}"
                    if is_red
                    else f"ATENÇÃO DISCO {drv}: +{added_gb:.2f} GB em {f['folder_name']}"
                ),
                "summary": (
                    f"Pasta: {fpath}\n"
                    f"Entrou +{added_gb:.2f} GB hoje (total: {total_gb:.2f} GB · {f['file_count']} arq.) · Origem: {attr}."
                ),
            }
        )
    alerts.sort(key=lambda a: (0 if a["level"] == "red" else 1, -float(a.get("added_gb") or 0)))
    return alerts[:15]


def inspect_folder_deep(folder_path: str, limit: int = 20) -> Dict[str, Any]:
    """Drill-down sob demanda de uma pasta: subpastas diretas e maiores arquivos internos."""
    p = Path(folder_path)
    if not p.exists() or not p.is_dir():
        return {"ok": False, "error": "Pasta não encontrada."}

    subfolders: List[Dict[str, Any]] = []
    files: List[Dict[str, Any]] = []
    try:
        with os.scandir(str(p)) as it:
            for entry in it:
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_file(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        files.append(
                            {
                                "name": entry.name,
                                "path": entry.path,
                                "size_bytes": int(st.st_size),
                                "size_mb": round(st.st_size / MB, 2),
                                "mtime_utc": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                            }
                        )
                    elif entry.is_dir(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        subfolders.append(
                            {
                                "name": entry.name,
                                "path": entry.path,
                                "mtime_utc": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                            }
                        )
                except OSError:
                    continue
    except OSError as exc:
        return {"ok": False, "error": str(exc)}

    files.sort(key=lambda x: -x["size_bytes"])
    subfolders.sort(key=lambda x: x["mtime_utc"], reverse=True)
    return {
        "ok": True,
        "folder_path": str(p),
        "attribution": classify_attribution(str(p)),
        "top_files": files[:limit],
        "subfolders": subfolders[:limit],
    }


def open_folder_in_explorer(folder_path: str) -> Dict[str, Any]:
    """Abre a pasta no Windows Explorer (somente leitura/navegação; nunca exclui nada)."""
    p = Path(folder_path)
    if not p.exists() or not p.is_dir():
        return {"ok": False, "error": "Pasta não encontrada no disco."}
    if os.name == "nt":
        subprocess.Popen(
            ["explorer.exe", str(p)],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return {"ok": True, "opened": str(p)}
    return {"ok": False, "error": "Abrir no Explorer disponível apenas no Windows."}
