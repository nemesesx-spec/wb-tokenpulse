"""Inicializador silencioso (sem janela de terminal) do servidor WB TokenPulse."""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.chdir(BASE_DIR)

LOG_DIR = BASE_DIR / "data"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "server.log"

try:
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2 * 1024 * 1024:
        LOG_FILE.write_text("", encoding="utf-8")
except OSError:
    pass

_log_stream = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
sys.stdout = _log_stream
sys.stderr = _log_stream
if sys.stdin is None:
    sys.stdin = io.StringIO("")

import uvicorn


def main() -> None:
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=31420,
        log_level="info",
        access_log=False,
        use_colors=False,
    )


if __name__ == "__main__":
    main()
