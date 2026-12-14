# WB TokenPulse

Local-first AI token, cost, session, and system telemetry dashboard built with FastAPI, SQLite, and vanilla HTML/CSS/JS.

## Features

- **Multi-agent session collectors:** Tracks local session usage and token metrics across Codex CLI (~/.codex), Claude Code (~/.claude), and Gemini/Antigravity (~/.gemini).
- **Real-time service probing:** Monitors local LLM routers and runtimes (llama-server, Ollama, OpenAI-compatible local endpoints).
- **Autopilot Mirror Proxy & Cost Circuit Breaker:** Optional /v1/* proxy with configurable budget thresholds and alerts.
- **Disk & System Monitor:** Built-in Windows disk usage breakdown and tray alert integration.
- **SQLite storage:** Local persistence in data/tokenpulse.db with zero external telemetry.

## Quick Start

`powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 31420
`

Open http://127.0.0.1:31420 in your browser.

## Environment Variables

- WB_JV2_DIR — Optional path to local workspace directory.
- WB_CHATWB_DIR — Optional path to local chat app directory.
- WB_CHAT_CACHE_DIR — Optional path to local cache directory for size alerts.

## License

MIT
