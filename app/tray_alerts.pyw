"""WB TokenPulse — Sentinela de Alertas na Bandeja do Windows (Amarelo = Atenção, Vermelho = Crítico)."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from PyQt6.QtCore import QPoint, QRect, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

BASE_DIR = Path(__file__).resolve().parent.parent
API_BASE = "http://127.0.0.1:31420"
MUTEX_NAME = "Local\\WbTokenPulseTrayAlertsSingleton"

_kernel32 = ctypes.windll.kernel32


def _format_local_when(ts_raw: str) -> str:
    """Converte timestamp UTC para data/hora local em PT-BR + tempo decorrido."""
    if not ts_raw:
        return "horário indisponível"
    txt = str(ts_raw).strip()
    dt: datetime | None = None
    try:
        iso = txt.replace("Z", "+00:00").replace(" ", "T")
        dt = datetime.fromisoformat(iso)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(txt[:19], fmt)
                break
            except ValueError:
                pass
    if dt is None:
        return txt[:19]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local_dt = dt.astimezone()
    now_local = datetime.now().astimezone()
    diff_sec = max(0, int((now_local - local_dt).total_seconds()))
    if diff_sec < 60:
        rel = "agora"
    elif diff_sec < 3600:
        rel = f"há {diff_sec // 60} min"
    elif diff_sec < 86400:
        h = diff_sec // 3600
        m = (diff_sec % 3600) // 60
        rel = f"há {h}h{m:02d}m" if m else f"há {h}h"
    else:
        rel = f"há {diff_sec // 86400}d"
    return f"{local_dt.strftime('%d/%m/%Y às %H:%M')} ({rel})"


def _acquire_single_instance_mutex():
    handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if _kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle


def _ensure_server_running() -> None:
    try:
        with urllib.request.urlopen(f"{API_BASE}/api/health", timeout=1.2) as resp:
            if resp.status == 200:
                return
    except Exception:
        pass

    venv_pyw = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"
    pyw_exe = str(venv_pyw) if venv_pyw.exists() else "pythonw"
    silent_runner = BASE_DIR / "app" / "run_server_silent.pyw"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        cmd = (
            [pyw_exe, str(silent_runner)]
            if silent_runner.exists()
            else [pyw_exe, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "31420", "--no-access-log", "--no-use-colors"]
        )
        subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
    except Exception:
        pass


def _open_server_log() -> None:
    log_path = BASE_DIR / "data" / "server.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if not log_path.exists():
            log_path.write_text("WB TokenPulse — log do servidor silencioso\n", encoding="utf-8")
        os.startfile(str(log_path))
    except Exception:
        pass


def _open_dashboard() -> None:
    edge_paths = [
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for ep in edge_paths:
        if ep.exists():
            subprocess.Popen(
                [str(ep), f"--app={API_BASE}"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | subprocess.DETACHED_PROCESS,
            )
            return
    webbrowser.open(API_BASE)


def _api_request(path: str, method: str = "GET", payload: Dict[str, Any] | None = None, timeout: float = 3.5) -> Dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{API_BASE}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class PollWorker(QThread):
    fetched = pyqtSignal(dict)
    offline = pyqtSignal()

    def run(self) -> None:
        try:
            data = _api_request("/api/alarms/status", "GET", timeout=3.5)
            self.fetched.emit(data)
        except Exception:
            self.offline.emit()


class ActionWorker(QThread):
    done = pyqtSignal()

    def __init__(self, path: str, payload: Dict[str, Any] | None = None) -> None:
        super().__init__()
        self._path = path
        self._payload = payload

    def run(self) -> None:
        try:
            _api_request(self._path, "POST", self._payload or {}, timeout=4.0)
        except Exception:
            pass
        self.done.emit()


def _make_tray_icon(status: str, count: int = 0) -> QIcon:
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    if status == "red":
        bg = QColor("#EF4444")
        border = QColor("#FCA5A5")
        txt = "!" if count <= 0 else str(min(count, 9))
        fg = QColor("#FFFFFF")
    elif status == "yellow":
        bg = QColor("#F59E0B")
        border = QColor("#FDE68A")
        txt = "!" if count <= 0 else str(min(count, 9))
        fg = QColor("#111827")
    elif status == "offline":
        bg = QColor("#475569")
        border = QColor("#94A3B8")
        txt = "?"
        fg = QColor("#F8FAFC")
    else:
        bg = QColor("#10B981")
        border = QColor("#6EE7B7")
        txt = "TP"
        fg = QColor("#06281E")

    p.setPen(QPen(border, 2.2))
    p.setBrush(bg)
    p.drawEllipse(3, 3, 26, 26)
    p.setPen(fg)
    p.setFont(QFont("Segoe UI", 9 if len(txt) == 2 else 11, QFont.Weight.Bold))
    p.drawText(QRect(0, 0, 32, 32), Qt.AlignmentFlag.AlignCenter, txt)
    p.end()
    return QIcon(pm)


class AlertPopupWindow(QWidget):
    ack_requested = pyqtSignal(str)
    test_requested = pyqtSignal(str)
    refresh_requested = pyqtSignal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(410)

        self._card = QWidget(self)
        self._card.setObjectName("rootCard")
        self._card.setStyleSheet(
            """
            #rootCard {
                background-color: #0F172A;
                border: 1.5px solid #334155;
                border-radius: 12px;
            }
            QLabel#headerTitle {
                color: #F8FAFC;
                font-family: "Segoe UI";
                font-size: 13px;
                font-weight: 700;
            }
            QLabel#headerSub {
                color: #94A3B8;
                font-family: "Segoe UI";
                font-size: 11px;
            }
            QPushButton {
                background-color: #1E293B;
                color: #E2E8F0;
                border: 1px solid #334155;
                border-radius: 6px;
                padding: 5px 10px;
                font-family: "Segoe UI";
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: #334155; }
            QPushButton#primaryBtn {
                background-color: #10B981;
                color: #052E16;
                border: none;
            }
            QPushButton#primaryBtn:hover { background-color: #34D399; }
            QPushButton#closeBtn {
                background: transparent;
                border: none;
                color: #94A3B8;
                font-size: 15px;
                padding: 0 4px;
            }
            QPushButton#closeBtn:hover { color: #F8FAFC; }
            QScrollArea { border: none; background: transparent; }
            """
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._card)

        root = QVBoxLayout(self._card)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        self._title_lbl = QLabel("WB TokenPulse — Monitor de Alarmes")
        self._title_lbl.setObjectName("headerTitle")
        close_btn = QPushButton("×")
        close_btn.setObjectName("closeBtn")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(self._title_lbl, 1)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        self._sub_lbl = QLabel("Monitorando todos os agentes em tempo real...")
        self._sub_lbl.setObjectName("headerSub")
        self._sub_lbl.setWordWrap(True)
        root.addWidget(self._sub_lbl)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setMaximumHeight(290)
        self._list_host = QWidget()
        self._list_host.setStyleSheet("background: transparent;")
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(0, 2, 0, 2)
        self._list_layout.setSpacing(7)
        self._scroll.setWidget(self._list_host)
        root.addWidget(self._scroll)

        btn_row1 = QHBoxLayout()
        btn_open = QPushButton("Abrir TokenPulse")
        btn_open.setObjectName("primaryBtn")
        btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open.clicked.connect(_open_dashboard)

        self._ack_all_btn = QPushButton("Reconhecer / Silenciar")
        self._ack_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ack_all_btn.clicked.connect(lambda: self.ack_requested.emit(""))

        btn_row1.addWidget(btn_open)
        btn_row1.addWidget(self._ack_all_btn)
        root.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        btn_ty = QPushButton("Testar 🟡 Amarelo")
        btn_ty.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ty.clicked.connect(lambda: self.test_requested.emit("yellow"))

        btn_tr = QPushButton("Testar 🔴 Vermelho")
        btn_tr.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_tr.clicked.connect(lambda: self.test_requested.emit("red"))

        btn_ref = QPushButton("Atualizar")
        btn_ref.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ref.clicked.connect(self.refresh_requested.emit)

        btn_row2.addWidget(btn_ty)
        btn_row2.addWidget(btn_tr)
        btn_row2.addWidget(btn_ref)
        root.addLayout(btn_row2)

    def update_content(self, data: Dict[str, Any]) -> None:
        status = str(data.get("status") or "ok")
        alerts: List[Dict[str, Any]] = list(data.get("alerts") or [])
        red_c = int(data.get("red_count") or 0)
        yel_c = int(data.get("yellow_count") or 0)

        if status == "red":
            self._title_lbl.setText(f"🔴 ALERTA CRÍTICO ({red_c} vermelho · {yel_c} amarelo)")
            self._title_lbl.setStyleSheet("color: #FCA5A5; font-size: 13px; font-weight: 700;")
            self._sub_lbl.setText("Algum agente abriu uma janela de tokens muito acima da média.")
        elif status == "yellow":
            self._title_lbl.setText(f"🟡 SINAL DE ATENÇÃO ({yel_c} alerta(s))")
            self._title_lbl.setStyleSheet("color: #FDE68A; font-size: 13px; font-weight: 700;")
            self._sub_lbl.setText("Consumo acima do normal detectado. Confira os detalhes abaixo:")
        elif status == "offline":
            self._title_lbl.setText("⚪ WB TokenPulse Offline")
            self._title_lbl.setStyleSheet("color: #CBD5E1; font-size: 13px; font-weight: 700;")
            self._sub_lbl.setText("Tentando reconectar em http://127.0.0.1:31420...")
        else:
            self._title_lbl.setText("🟢 WB TokenPulse — Consumo Normal")
            self._title_lbl.setStyleSheet("color: #6EE7B7; font-size: 13px; font-weight: 700;")
            self._sub_lbl.setText("Nenhum agente acima dos limites de atenção ou críticos nas últimas 6h.")

        while self._list_layout.count():
            child = self._list_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

        if not alerts:
            empty = QLabel("Tudo tranquilo por aqui. Os alarmes disparam automaticamente quando algum agente subir demais.")
            empty.setWordWrap(True)
            empty.setStyleSheet("color: #94A3B8; font-size: 11px; padding: 8px; background: #1E293B; border-radius: 8px;")
            self._list_layout.addWidget(empty)
        else:
            for item in alerts[:8]:
                frame = QFrame()
                is_red = item.get("level") == "red"
                border_c = "#EF4444" if is_red else "#F59E0B"
                bg_c = "#2A1215" if is_red else "#261E0D"
                badge = "🔴 CRÍTICO" if is_red else "🟡 ATENÇÃO"
                frame.setStyleSheet(
                    f"QFrame {{ background-color: {bg_c}; border: 1px solid {border_c}; border-radius: 8px; }}"
                )
                fl = QVBoxLayout(frame)
                fl.setContentsMargins(9, 7, 9, 7)
                fl.setSpacing(3)

                is_disk = item.get("category") == "disk"
                top_icon = "💾 " if is_disk else ""
                top = QLabel(f"{badge} · {top_icon}{item.get('app', 'Agente')}")
                top.setStyleSheet(f"color: {'#FCA5A5' if is_red else '#FDE68A'}; font-size: 12px; font-weight: 700; border: none;")
                top.setWordWrap(True)

                if is_disk:
                    attr_txt = str(item.get("attribution") or item.get("model") or "Pasta do Usuário")
                    added_gb = float(item.get("added_gb") or 0.0)
                    sub_line = f"📂 +{added_gb:.2f} GB · Origem: {attr_txt}"
                else:
                    mdl_txt = str(item.get("model") or "desconhecido")
                    proj_txt = str(item.get("project") or "").strip()
                    sub_line = f"🤖 Modelo: {mdl_txt}" + (f" · {proj_txt}" if proj_txt else "")
                mdl_lbl = QLabel(sub_line)
                mdl_lbl.setStyleSheet("color: #93C5FD; font-size: 10.5px; font-weight: 600; border: none;")
                mdl_lbl.setWordWrap(True)

                when_txt = _format_local_when(str(item.get("ts_utc") or ""))
                when_lbl = QLabel(f"🕒 {when_txt}")
                when_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; font-weight: 600; border: none;")

                body = QLabel(str(item.get("summary") or item.get("title") or ""))
                body.setStyleSheet("color: #E2E8F0; font-size: 11px; border: none;")
                body.setWordWrap(True)

                fl.addWidget(top)
                fl.addWidget(mdl_lbl)
                fl.addWidget(when_lbl)
                fl.addWidget(body)
                self._list_layout.addWidget(frame)

        self._list_layout.addStretch(1)
        self._ack_all_btn.setEnabled(len(alerts) > 0)
        self.adjustSize()

    def show_near_clock(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = avail.right() - self.width() - 12
            y = avail.bottom() - self.sizeHint().height() - 12
            self.move(QPoint(max(avail.left() + 8, x), max(avail.top() + 8, y)))
        self.show()
        self.raise_()
        self.activateWindow()


class TokenPulseTrayApp:
    def __init__(self) -> None:
        self._last_data: Dict[str, Any] = {"status": "ok", "alerts": [], "yellow_count": 0, "red_count": 0}
        self._notified_keys: set[str] = set()
        self._poll_worker: PollWorker | None = None
        self._action_worker: ActionWorker | None = None

        self._popup = AlertPopupWindow()
        self._popup.ack_requested.connect(self._on_ack)
        self._popup.test_requested.connect(self._on_test)
        self._popup.refresh_requested.connect(self._poll_now)

        self._tray = QSystemTrayIcon(_make_tray_icon("ok"))
        self._tray.setToolTip("WB TokenPulse — Monitor de Alarmes (Normal)")

        menu = QMenu()
        act_show = QAction("Ver resumo de alertas", menu)
        act_show.triggered.connect(self._toggle_popup)
        act_dash = QAction("Abrir painel WB TokenPulse", menu)
        act_dash.triggered.connect(_open_dashboard)
        act_ack = QAction("Reconhecer / Silenciar alertas", menu)
        act_ack.triggered.connect(lambda: self._on_ack(""))
        act_log = QAction("Ver log do servidor", menu)
        act_log.triggered.connect(_open_server_log)
        act_ty = QAction("Testar alarme Amarelo (Atenção)", menu)
        act_ty.triggered.connect(lambda: self._on_test("yellow"))
        act_tr = QAction("Testar alarme Vermelho (Crítico)", menu)
        act_tr.triggered.connect(lambda: self._on_test("red"))
        act_quit = QAction("Sair do Sentinela de Alarmes", menu)
        act_quit.triggered.connect(QApplication.quit)

        menu.addAction(act_show)
        menu.addAction(act_dash)
        menu.addAction(act_ack)
        menu.addAction(act_log)
        menu.addSeparator()
        menu.addAction(act_ty)
        menu.addAction(act_tr)
        menu.addSeparator()
        menu.addAction(act_quit)

        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.messageClicked.connect(self._show_popup)
        self._tray.show()

        self._timer = QTimer()
        self._timer.timeout.connect(self._poll_now)
        self._timer.start(8000)

        QTimer.singleShot(1200, self._poll_now)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._toggle_popup()

    def _show_popup(self) -> None:
        self._popup.update_content(self._last_data)
        self._popup.show_near_clock()

    def _toggle_popup(self) -> None:
        if self._popup.isVisible():
            self._popup.hide()
        else:
            self._show_popup()

    def _poll_now(self) -> None:
        if self._poll_worker and self._poll_worker.isRunning():
            return
        self._poll_worker = PollWorker()
        self._poll_worker.fetched.connect(self._on_fetched)
        self._poll_worker.offline.connect(self._on_offline)
        self._poll_worker.start()

    def _on_offline(self) -> None:
        self._last_data = {"status": "offline", "alerts": [], "yellow_count": 0, "red_count": 0}
        self._tray.setIcon(_make_tray_icon("offline"))
        self._tray.setToolTip("WB TokenPulse — Servidor offline (:31420)")
        if self._popup.isVisible():
            self._popup.update_content(self._last_data)

    def _on_fetched(self, data: Dict[str, Any]) -> None:
        self._last_data = data
        status = str(data.get("status") or "ok")
        alerts: List[Dict[str, Any]] = list(data.get("alerts") or [])
        total = len(alerts)

        self._tray.setIcon(_make_tray_icon(status, total))
        if status == "red":
            self._tray.setToolTip(f"WB TokenPulse — 🔴 CRÍTICO ({total} alerta(s)) · Clique para ver o resumo")
        elif status == "yellow":
            self._tray.setToolTip(f"WB TokenPulse — 🟡 ATENÇÃO ({total} alerta(s)) · Clique para ver o resumo")
        else:
            self._tray.setToolTip("WB TokenPulse — 🟢 Consumo normal")

        if self._popup.isVisible():
            self._popup.update_content(data)

        # Dispara notificação perto do relógio para qualquer alerta novo (ou escalado para vermelho)
        new_alerts = []
        for a in alerts:
            sig = f"{a.get('alarm_key')}:{a.get('level')}"
            if sig not in self._notified_keys:
                self._notified_keys.add(sig)
                new_alerts.append(a)

        if new_alerts:
            top = new_alerts[0]
            is_red = top.get("level") == "red"
            icon_type = (
                QSystemTrayIcon.MessageIcon.Critical
                if is_red
                else QSystemTrayIcon.MessageIcon.Warning
            )
            when_txt = _format_local_when(str(top.get("ts_utc") or ""))
            is_disk = top.get("category") == "disk"
            mdl_txt = str(top.get("attribution") or top.get("model") or "desconhecido")
            prefix_line = f"Origem: {mdl_txt}" if is_disk else f"Modelo: {mdl_txt}"
            summary_txt = str(top.get("summary") or "Clique no ícone perto do relógio para ver o resumo.")
            self._tray.showMessage(
                str(top.get("title") or "WB TokenPulse — Alerta"),
                f"{prefix_line}\n[{when_txt}] {summary_txt}",
                icon_type,
                9000,
            )

    def _on_ack(self, alarm_key: str) -> None:
        payload = {"alarm_key": alarm_key} if alarm_key else {}
        self._action_worker = ActionWorker("/api/alarms/ack", payload)
        self._action_worker.done.connect(self._poll_now)
        self._action_worker.start()

    def _on_test(self, level: str) -> None:
        self._action_worker = ActionWorker("/api/alarms/test", {"level": level, "app": "Codex Desktop"})
        self._action_worker.done.connect(self._poll_now)
        self._action_worker.start()


def main() -> int:
    mutex = _acquire_single_instance_mutex()
    if mutex is None:
        return 0
    _ensure_server_running()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("WB TokenPulse Alertas")
    controller = TokenPulseTrayApp()
    _ = controller
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
