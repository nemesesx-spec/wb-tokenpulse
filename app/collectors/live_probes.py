from __future__ import annotations

import asyncio
import socket
import time
from typing import Any, Dict, List

import httpx

from ..config import LOCAL_SERVICES


def _tcp_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


async def _probe_one(client: httpx.AsyncClient, svc: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.perf_counter()
    is_open = await asyncio.to_thread(_tcp_open, svc["host"], svc["port"])
    result = {
        "id": svc["id"],
        "name": svc["name"],
        "port": svc["port"],
        "kind": svc["kind"],
        "online": is_open,
        "latency_ms": 0,
        "models": [],
        "detail": "Porta fechada",
    }
    if not is_open:
        return result

    result["detail"] = "Online (TCP)"
    try:
        resp = await client.get(svc["url"], timeout=1.5)
        result["latency_ms"] = int((time.perf_counter() - t0) * 1000)
        result["detail"] = f"HTTP {resp.status_code}"
        if resp.status_code == 200:
            try:
                data = resp.json()
                if isinstance(data, dict) and isinstance(data.get("data"), list):
                    result["models"] = [
                        str(m.get("id")) for m in data["data"][:12] if isinstance(m, dict) and m.get("id")
                    ]
                elif isinstance(data, dict) and isinstance(data.get("models"), list):
                    result["models"] = [
                        str(m.get("name") or m.get("id")) for m in data["models"][:12] if isinstance(m, dict)
                    ]
            except Exception:
                pass
    except Exception:
        result["latency_ms"] = int((time.perf_counter() - t0) * 1000)
    return result


async def probe_local_services() -> List[Dict[str, Any]]:
    async with httpx.AsyncClient() as client:
        return list(await asyncio.gather(*(_probe_one(client, s) for s in LOCAL_SERVICES)))
