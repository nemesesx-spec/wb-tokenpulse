from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"
DB_PATH = DATA_DIR / "tokenpulse.db"

HOST = "127.0.0.1"
PORT = 31420

USER_HOME = Path(os.path.expanduser("~"))

# Local workspace paths (override via environment variables)
CLAUDE_DIR = USER_HOME / ".claude"
CLAUDE_PROJECTS_DIR = CLAUDE_DIR / "projects"
CAVEMAN_HISTORY_PATH = CLAUDE_DIR / ".caveman-history.jsonl"

CODEX_DIR = USER_HOME / ".codex"
CODEX_SESSIONS_DIR = CODEX_DIR / "sessions"
CODEX_ARCHIVED_DIR = CODEX_DIR / "archived_sessions"

GEMINI_DIR = USER_HOME / ".gemini"
ANTIGRAVITY_DB = GEMINI_DIR / "antigravity" / "conversation_summaries.db"
ANTIGRAVITY_ACP_DB = GEMINI_DIR / "antigravity-acp" / "conversation_summaries.db"
CHATWB_HISTORY_DIR = GEMINI_DIR / "history" / "chatwb"

JV2_DIR = Path(os.environ.get("WB_JV2_DIR", str(USER_HOME / "JV2")))
CHATWB_DIR = Path(os.environ.get("WB_CHATWB_DIR", str(USER_HOME / "ChatWB")))
FREELMMAPI_LOGS_DIR = Path(os.environ.get("APPDATA", "")) / "FreeLLMAPI" / "logs"
OMNIROUTE_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "OmniRoute"

# Local services probed in real time
LOCAL_SERVICES = [
    {"id": "rwb", "name": "Roteador WB (RWB)", "host": "127.0.0.1", "port": 31416, "kind": "router", "url": "http://127.0.0.1:31416/v1/models"},
    {"id": "freellmapi", "name": "FreeLLMAPI", "host": "127.0.0.1", "port": 31415, "kind": "router", "url": "http://127.0.0.1:31415/v1/models"},
    {"id": "llama_server", "name": "llama-server (Local GPU)", "host": "127.0.0.1", "port": 8080, "kind": "local_gpu", "url": "http://127.0.0.1:8080/v1/models"},
    {"id": "ollama", "name": "Ollama (Local)", "host": "127.0.0.1", "port": 11434, "kind": "local_gpu", "url": "http://127.0.0.1:11434/api/tags"},
    {"id": "hermes", "name": "Hermes Agent", "host": "127.0.0.1", "port": 8642, "kind": "agent", "url": "http://127.0.0.1:8642/health"},
    {"id": "obsidian", "name": "Obsidian Local REST", "host": "127.0.0.1", "port": 27124, "kind": "brain", "url": "http://127.0.0.1:27124/"},
]

# Default upstream for the TokenPulse Autopilot Mirror Proxy (/v1/*)
DEFAULT_UPSTREAMS = {
    "rwb": "http://127.0.0.1:31416",
    "freellmapi": "http://127.0.0.1:31415",
    "local": "http://127.0.0.1:8080",
    "ollama": "http://127.0.0.1:11434",
}

SCAN_INTERVAL_SECONDS = 12
PROBE_INTERVAL_SECONDS = 10

