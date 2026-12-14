from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Set

from ..config import PROBE_INTERVAL_SECONDS, SCAN_INTERVAL_SECONDS
from .antigravity_collector import scan_antigravity_and_chatwb
from .claude_collector import scan_caveman_history, scan_claude_logs
from .codex_collector import scan_codex_logs
from .disk_collector import check_drive_deltas, get_disk_config, run_disk_scan
from .live_probes import probe_local_services


class TelemetryManager:
    def __init__(self) -> None:
        self.subscribers: Set[asyncio.Queue] = set()
        self.last_scan_utc: str = ""
        self.last_scan_added: int = 0
        self.services_status: List[Dict[str, Any]] = []
        self._tasks: List[asyncio.Task] = []

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=50)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    async def broadcast(self, event_type: str, payload: Dict[str, Any]) -> None:
        msg = {"type": event_type, "data": payload}
        dead = []
        for q in list(self.subscribers):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self.subscribers.discard(q)

    async def run_scan_once(self) -> Dict[str, Any]:
        c_added = await asyncio.to_thread(scan_claude_logs)
        x_added = await asyncio.to_thread(scan_codex_logs)
        a_added = await asyncio.to_thread(scan_antigravity_and_chatwb)
        cav_added = await asyncio.to_thread(scan_caveman_history)
        total = c_added + x_added + a_added
        self.last_scan_utc = datetime.now(timezone.utc).isoformat()
        self.last_scan_added = total
        result = {
            "added": total,
            "claude": c_added,
            "codex": x_added,
            "antigravity_chatwb": a_added,
            "caveman_sessions": cav_added,
            "ts_utc": self.last_scan_utc,
        }
        if total > 0:
            await self.broadcast("scan_update", result)
        return result

    async def run_probe_once(self) -> List[Dict[str, Any]]:
        self.services_status = await probe_local_services()
        await self.broadcast("services_update", {"services": self.services_status})
        return self.services_status

    async def _scan_loop(self) -> None:
        while True:
            try:
                await self.run_scan_once()
            except Exception:
                pass
            await asyncio.sleep(SCAN_INTERVAL_SECONDS)

    async def _probe_loop(self) -> None:
        while True:
            try:
                await self.run_probe_once()
            except Exception:
                pass
            await asyncio.sleep(PROBE_INTERVAL_SECONDS)

    async def run_disk_scan_once(
        self, target_drives: List[str] | None = None, trigger: str = "manual"
    ) -> Dict[str, Any]:
        res = await asyncio.to_thread(run_disk_scan, target_drives, trigger)
        if res.get("ok"):
            await self.broadcast("disk_update", res.get("meta", {}))
        return res

    async def _disk_watch_loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            interval = 20
            try:
                cfg = await asyncio.to_thread(get_disk_config)
                interval = max(10, int(cfg.get("watch_interval_sec") or 20))
                if int(cfg.get("enabled", 1)):
                    changed_drives = await asyncio.to_thread(check_drive_deltas)
                    if changed_drives:
                        await self.run_disk_scan_once(
                            target_drives=changed_drives, trigger="delta_watcher"
                        )
            except Exception:
                pass
            await asyncio.sleep(interval)

    async def _disk_scan_loop(self) -> None:
        # Baseline inicial sem travar o startup do servidor
        await asyncio.sleep(3)
        while True:
            interval = 600
            try:
                cfg = await asyncio.to_thread(get_disk_config)
                interval = max(60, int(cfg.get("scan_interval_sec") or 600))
                if int(cfg.get("enabled", 1)):
                    await self.run_disk_scan_once(target_drives=None, trigger="scheduled")
            except Exception:
                pass
            await asyncio.sleep(interval)

    def start(self) -> None:
        self._tasks.append(asyncio.create_task(self._scan_loop()))
        self._tasks.append(asyncio.create_task(self._probe_loop()))
        self._tasks.append(asyncio.create_task(self._disk_watch_loop()))
        self._tasks.append(asyncio.create_task(self._disk_scan_loop()))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()


telemetry_manager = TelemetryManager()
