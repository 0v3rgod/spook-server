#!/usr/bin/env python3

import datetime
import json
import os
import shutil
import signal
import ssl
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import gi
import socketio

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango

import sys
PANEL_MODE = "--panel" in sys.argv
if PANEL_MODE:
    # sinal pode chegar antes do handler real existir: ignora em vez de morrer
    signal.signal(signal.SIGUSR1, signal.SIG_IGN)
BASE = Path.home() / "pentestlink-servidor"
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import hub_store
import hub_router
from spook_leitor import SpookLeitorManager
from spook_pad import SpookPadManager

BATERIA_CELULAR = Path("/tmp/bateria_celular.txt")
CELULAR_STATUS = Path("/tmp/celular_status.json")
CELULAR_STATUS_PY = BASE / "celular_status.py"
API_BASE = "http://127.0.0.1:5000"
# Hub (relay): Umbrel e o primario; Oracle fica como reserva.
# O hub_router decide o hub ativo e volta sozinho ao Umbrel (backoff exponencial).
MIDIA_OVERLAY_DIR = Path("/tmp/spook_media_overlay")
ICON_ROUND = Path.home() / ".local/share/icons/spook_round.png"


def _hub_url() -> str:
    return hub_router.get_hub_url().rstrip("/")


def _ai_url() -> str:
    return _hub_url() + "/ia"


# IPs Tailscale (painel de dispositivos)
IP_ARCH = "192.0.2.12"
IP_UMBREL = "192.0.2.10"
IP_ORACLE = "192.0.2.11"
IP_POCO = "192.0.2.13"
# Dashboard web de scans (Umbrel, tailnet) — aba RADAR do overlay.
DASHBOARD_URL = f"http://{IP_UMBREL}:8400/"

ICON = ICON_ROUND if ICON_ROUND.exists() else Path.home() / ".local/share/icons/spook.png"
# Log de TODOS os eventos socket (catch-all). Desligado por padrao: com o socket
# reconectando, o dump de cada evento enchia o journal (1,1M linhas em 2 dias).
DEBUG_EVENTOS = bool(os.environ.get("SPOOK_OVERLAY_DEBUG"))


# CSS exclusivo do painel: provider separado e com prioridade alta, senao o
# tema (adw-gtk3) e o CSS do PAD/READER (adicionados depois) vencem a regra.
CSS_PAINEL = """
notebook.spook-tabs > header > tabs > tab {
  padding: 8px 6px; font-size: 11px;
}
button {
  padding: 6px 10px; min-height: 0; min-width: 0;
}
.finance-action-btn,
.finance-nav-btn {
  min-width: 28px; min-height: 28px; padding: 0;
}
.finance-fab {
  min-width: 48px; min-height: 48px;
}
.pad-seg-btn {
  padding: 5px 8px;
}
"""

CSS = """

/* ============================ FINANCE UI ============================ */
.finance-title { font-size: 22px; font-weight: 700; color: #FF4D9A; letter-spacing: -0.5px; }
.finance-subtitle { font-size: 11px; color: #8A8F98; font-weight: 500; }
.finance-month-label { font-size: 14px; font-weight: 700; color: #F4F1FF; font-family: "JetBrains Mono", monospace; }
.finance-nav-btn { background: #1E1C2A; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 50%; min-width: 32px; min-height: 32px; font-size: 14px; }
.finance-nav-btn:hover { background: #2A2736; border-color: #FF4D9A; }
.finance-action-btn { background: #1E1C2A; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 50%; min-width: 36px; min-height: 36px; font-size: 16px; }
.finance-action-btn:hover { background: #2A2736; border-color: #FF4D9A; }
.finance-fab { background: #FF4D9A; color: #0B0A12; border: none; border-radius: 50%; min-width: 56px; min-height: 56px; font-size: 28px; font-weight: 700; box-shadow: 0 4px 16px rgba(255, 77, 154, 0.4); }
.finance-fab:hover { background: #FF6BA8; box-shadow: 0 6px 24px rgba(255, 77, 154, 0.6); }
.finance-scroll { background: transparent; }
.finance-vazio { background: #16141F; border: 1px solid #3A3648; border-radius: 16px; padding: 32px; }
.finance-vazio-icon { font-size: 48px; color: #8A8F98; }
.finance-vazio-title { font-size: 16px; font-weight: 600; color: #F4F1FF; }
.finance-vazio-sub { font-size: 12px; color: #8A8F98; }
.finance-section-title { font-size: 11px; font-weight: 700; color: #8A8F98; letter-spacing: 0.5px; margin-top: 8px; margin-bottom: 4px; }
.finance-card { background: #16141F; border: 1px solid #3A3648; border-radius: 16px; padding: 16px; }
.finance-card-title { font-size: 11px; font-weight: 700; color: #5CE1E6; letter-spacing: 0.5px; margin-bottom: 8px; }
.finance-card-mes { background: #16141F; border: 1px solid #3A3648; border-radius: 16px; padding: 16px; }
.finance-nav-btn-sm { background: #1E1C2A; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 50%; min-width: 28px; min-height: 28px; font-size: 12px; }
.finance-nav-btn-sm:hover { background: #2A2736; border-color: #FF4D9A; }
.finance-card-mes-title { font-size: 13px; font-weight: 700; color: #F4F1FF; font-family: "JetBrains Mono", monospace; }
.finance-total-label { font-size: 10px; font-weight: 700; color: #8A8F98; letter-spacing: 0.5px; }
.finance-total-value { font-size: 24px; font-weight: 700; font-family: "JetBrains Mono", monospace; }
.finance-green { color: #5CE1E6; }
.finance-amber { color: #FFC400; }
.finance-divider { background: #3A3648; min-width: 1px; margin: 0 16px; }
.finance-bar { border-radius: 4px 4px 0 0; min-width: 16px; }
.finance-cat-0 { background: #FF4D9A; }
.finance-cat-1 { background: #5CE1E6; }
.finance-cat-2 { background: #FFC400; }
.finance-cat-3 { background: #FF7A45; }
.finance-cat-4 { background: #B44AFF; }
.finance-cat-5 { background: #9CFF57; }
.finance-bar-label { font-size: 9px; font-weight: 600; color: #8A8F98; margin-top: 4px; }
.finance-bar-value { font-size: 9px; font-weight: 700; color: #F4F1FF; font-family: "JetBrains Mono", monospace; }
.finance-parcela-card { background: #16141F; border: 1px solid #3A3648; border-radius: 12px; padding: 12px 16px; transition: all 140ms ease; }
.finance-parcela-card:hover { background: #1E1C2A; border-color: #6E6A81; }
.finance-parcela-overdue { border-color: #FF5C6C; background: rgba(255, 92, 108, 0.08); }
.finance-parcela-paid { opacity: 0.7; }
.finance-parcela-title { font-size: 13px; font-weight: 600; color: #F4F1FF; }
.finance-parcela-due { font-size: 11px; color: #8A8F98; }
.finance-overdue { color: #FF5C6C; font-weight: 600; }
.finance-paid { color: #5CE1E6; }
.finance-parcela-valor { font-size: 14px; font-weight: 700; color: #F4F1FF; font-family: "JetBrains Mono", monospace; }
.finance-check-paid { font-size: 16px; color: #5CE1E6; }
.finance-expense-card { background: #16141F; border: 1px solid #3A3648; border-radius: 12px; padding: 12px 16px; transition: all 140ms ease; }
.finance-expense-card:hover { background: #1E1C2A; border-color: #6E6A81; }
.finance-expense-title { font-size: 14px; font-weight: 600; color: #F4F1FF; }
.finance-expense-meta { font-size: 11px; color: #8A8F98; }
.finance-expense-inst { font-size: 11px; color: #5CE1E6; font-weight: 600; font-family: "JetBrains Mono", monospace; }
.finance-expense-total { font-size: 16px; font-weight: 700; color: #F4F1FF; font-family: "JetBrains Mono", monospace; }
.finance-sync-pending { font-size: 10px; color: #FFC400; font-weight: 600; }
.finance-btn-delete { background: transparent; color: #FF5C6C; border: 1px solid #FF5C6C; border-radius: 8px; min-width: 32px; min-height: 32px; font-size: 14px; }
.finance-btn-delete:hover { background: rgba(255, 92, 108, 0.15); }
.finance-sync-status { font-size: 11px; color: #8A8F98; margin-top: 16px; padding: 8px; background: #1E1C2A; border-radius: 8px; }
.finance-toggle-btn { background: #1E1C2A; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 50%; min-width: 28px; min-height: 28px; font-size: 14px; }
.finance-toggle-btn:hover { background: #2A2736; border-color: #5CE1E6; }
.finance-toggle-on { background: #5CE1E6; color: #0B0A12; border-color: #5CE1E6; }
.finance-cal-nav { background: #1E1C2A; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 8px; min-width: 36px; min-height: 32px; font-size: 12px; font-weight: 600; }
.finance-cal-nav:hover { background: #2A2736; border-color: #FF4D9A; }
.finance-cal-title { font-size: 14px; font-weight: 700; color: #F4F1FF; font-family: "JetBrains Mono", monospace; }
.finance-cal-weekday { font-size: 10px; font-weight: 700; color: #8A8F98; }
.finance-cal-cell { background: #16141F; border: 1px solid #2A2736; border-radius: 8px; }
.finance-cal-cell-today { background: rgba(255, 77, 154, 0.15); border-color: #FF4D9A; }
.finance-cal-cell-overdue { background: rgba(255, 92, 108, 0.12); border-color: #FF5C6C; }
.finance-cal-cell-due { background: rgba(255, 196, 0, 0.1); border-color: #FFC400; }
.finance-cal-day { font-size: 14px; font-weight: 600; color: #F4F1FF; font-family: "JetBrains Mono", monospace; }
.finance-cal-day-today { color: #FF4D9A; }
.finance-cal-dots { padding: 2px 0; }
.finance-cal-dot-pending { background: #FFC400; border-radius: 50%; min-width: 6px; min-height: 6px; }
.finance-cal-dot-overdue { background: #FF5C6C; border-radius: 50%; min-width: 6px; min-height: 6px; }
.finance-cal-dot-paid { background: #5CE1E6; border-radius: 50%; min-width: 6px; min-height: 6px; }
.finance-cal-task-dot { color: #5CE1E6; font-size: 10px; }
.finance-cal-plus { font-size: 8px; color: #8A8F98; }

.finance-parcela-card { background: #16141F; border: 1px solid #2A2736; border-radius: 10px; padding: 8px 12px; }
.finance-parcela-overdue { border-color: #FF5C6C; background: rgba(255, 92, 108, 0.08); }
.finance-parcela-paid { border-color: #5CE1E6; background: rgba(92, 225, 230, 0.08); }

.finance-parcela-title { font-size: 12px; font-weight: 600; color: #F4F1FF; }
.finance-parcela-valor { font-size: 13px; font-weight: 700; font-family: "JetBrains Mono", monospace; }
.finance-parcela-valor.finance-paid { color: #5CE1E6; }
.finance-parcela-valor.finance-pending { color: #FFC400; }
.finance-parcela-valor.finance-overdue { color: #FF5C6C; }

.finance-parcela-meta { font-size: 11px; color: #8A8F98; font-family: "JetBrains Mono", monospace; }
.finance-parcela-meta.finance-paid { color: #5CE1E6; }
.finance-parcela-meta.finance-warn { color: #FFC400; }
.finance-parcela-meta.finance-overdue { color: #FF5C6C; }

.finance-form-dialog { background: #0B0A12; }
.finance-form-scroll { background: transparent; }
.finance-form-label { font-size: 11px; font-weight: 700; color: #8A8F98; letter-spacing: 0.5px; margin-bottom: 4px; }
.finance-form-entry { background: #16141F; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 10px; padding: 10px 14px; font-size: 13px; }
.finance-form-entry:focus { border-color: #FF4D9A; box-shadow: 0 0 0 3px rgba(255, 77, 154, 0.15); }
.finance-form-combo { background: #16141F; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 10px; padding: 10px 14px; font-size: 13px; }
.finance-form-sep { background: #3A3648; margin: 8px 0; }
.finance-form-section { font-size: 11px; font-weight: 700; color: #5CE1E6; letter-spacing: 0.5px; margin-top: 8px; }
.finance-form-date-btn { background: #1E1C2A; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 10px; padding: 10px 14px; font-size: 13px; }
.finance-form-date-btn:hover { background: #2A2736; border-color: #FF4D9A; }
.finance-preview-box { background: #1E1C2A; border: 1px solid #3A3648; border-radius: 12px; padding: 12px; margin-top: 8px; }
.finance-preview-title { font-size: 10px; font-weight: 700; color: #8A8F98; letter-spacing: 0.5px; margin-bottom: 8px; }
.finance-preview-item { font-size: 12px; color: #F4F1FF; font-family: "JetBrains Mono", monospace; }
.finance-btn-save { background: #FF4D9A; color: #0B0A12; border: none; border-radius: 10px; padding: 10px 24px; font-size: 13px; font-weight: 700; }
.finance-btn-save:hover { background: #FF6BA8; }
.finance-btn-cancel { background: #1E1C2A; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 10px; padding: 10px 24px; font-size: 13px; font-weight: 600; }
.finance-btn-cancel:hover { background: #2A2736; border-color: #6E6A81; }
.finance-btn-delete { background: transparent; color: #FF5C6C; border: 1px solid #FF5C6C; border-radius: 10px; padding: 10px 24px; font-size: 13px; font-weight: 600; }
.finance-btn-delete:hover { background: rgba(255, 92, 108, 0.15); }
.spook {
  background: #0B0A12; color: #F4F1FF;
  font-family: "Roboto", "Noto Sans", sans-serif;
  font-size: 14px;
}
/* Painel layer-shell: superficie transparente + cartao arredondado */
.spook-panel { background: transparent; box-shadow: none; }
.spook-panel-root {
  border: 1px solid #3A3648;
  border-radius: 18px;
}
.spook-root { background: #0B0A12; padding: 16px; }
.spook-neon {
  background-image: linear-gradient(to right, #FF4D9A, #B44AFF 38%, #5CE1E6 72%, #9CFF57 90%, rgba(156, 255, 87, 0));
  border-radius: 2px;
}
.spook-title { font-size: 20px; font-weight: 700; color: #FF4D9A; }
.spook-sub { font-size: 12px; color: #B8B4C8; }
.spook-status {
  font-family: "JetBrains Mono", "JetBrainsMono NF", monospace;
  font-size: 11px; font-weight: 700;
}
.spook-card, .spook-rich-card {
  background: #16141F; border-radius: 18px; border: 1px solid #3A3648;
  padding: 16px 18px;
}
.spook-section-title { font-size: 20px; font-weight: 700; color: #F4F1FF; }
.spook-livros-sec {
  font-family: "JetBrains Mono", "JetBrainsMono NF", monospace;
  font-size: 10px; font-weight: 700; color: #8A8F98;
  margin-top: 4px;
}
.spook-card-title { font-size: 12px; font-weight: 700; color: #5CE1E6; }
.spook-metric {
  font-family: "JetBrains Mono", "JetBrainsMono NF", monospace;
  font-size: 12px; font-weight: 500; color: #F4F1FF;
}
.spook-metric-title { font-size: 11px; color: #B8B4C8; }
.spook-metric-value {
  font-family: "JetBrains Mono", "JetBrainsMono NF", monospace;
  font-size: 11px; color: #8A8F98;
}
.spook-metric-key {
  font-family: "JetBrains Mono", "JetBrainsMono NF", monospace;
  font-size: 11px; font-weight: 600; min-height: 18px;
}
.spook-metric-val {
  font-family: "JetBrains Mono", "JetBrainsMono NF", monospace;
  font-size: 11px; font-weight: 500; color: #F4F1FF; min-height: 18px;
}
progressbar.spook-prog {
  background: transparent; background-image: none; box-shadow: none;
  min-height: 6px; min-width: 60px; padding: 0; border: none;
}
progressbar.spook-prog > trough {
  background: #2A2736; border-radius: 999px; min-height: 6px; border: none;
}
progressbar.spook-prog > trough > progress {
  background: #5CE1E6; border-radius: 999px; min-height: 6px; border: none;
}
progressbar.spook-prog-ok > trough > progress { background: #5CE1E6; }
progressbar.spook-prog-warn > trough > progress { background: #FF7A45; }
progressbar.spook-prog-err > trough > progress { background: #FF5C6C; }
progressbar.spook-prog-pink > trough > progress { background: #FF4D9A; }
.spook-note { font-size: 11px; color: #B8B4C8; }

/* ============================ PAD / NOTE EDITOR ============================ */
.pad-titulo { background: #0B0A12; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 10px; padding: 10px 14px; font-size: 16px; font-weight: 600; font-family: "JetBrains Mono", monospace; }
.pad-titulo:focus { border-color: #FF4D9A; box-shadow: 0 0 0 3px rgba(255, 77, 154, 0.15); }
.pad-texto { background: #0B0A12; color: #E7E3F5; border: 1px solid #2A2736; border-radius: 12px; padding: 16px; font-size: 13px; font-family: "JetBrains Mono", monospace; line-height: 1.6; }
.pad-texto:focus { border-color: #FF4D9A; box-shadow: 0 0 0 3px rgba(255, 77, 154, 0.15); }
.pad-bar-0 { background: #FF4D9A; }
.pad-bar-1 { background: #5CE1E6; }
.pad-bar-2 { background: #FFC400; }
.pad-bar-3 { background: #FF7A45; }
.pad-bar-4 { background: #B44AFF; }
.pad-bar-5 { background: #9CFF57; }
.pad-ed-titulo { font-size: 11px; font-weight: 700; color: #5CE1E6; letter-spacing: 0.5px; }
.pad-meta { font-size: 10px; font-weight: 700; color: #8A8F98; font-family: "JetBrains Mono", monospace; }
.pad-note-item { background: #16141F; border: 1px solid #2A2736; border-radius: 10px; padding: 12px 16px; margin: 4px 0; }
.pad-note-title { font-size: 13px; font-weight: 600; color: #F4F1FF; }
.pad-note-preview { font-size: 11px; color: #B8B4C8; font-family: "JetBrains Mono", monospace; }
.pad-checkbox { font-size: 14px; color: #FF4D9A; margin-right: 8px; }
.pad-checkbox-checked { color: #5CE1E6; }
.spook-loc { font-size: 13px; color: #F4F1FF; }
.spook-ok { color: #5CE1E6; }
.spook-warn { color: #FF7A45; }

/* OPEN FILE / reader browser */
.reader-path { font-size: 11px; font-family: "JetBrains Mono", monospace; color: #A78BFA; }
.reader-hint { font-size: 11px; color: #B8B4C8; }
button.reader-row { padding: 7px 10px; border-radius: 10px; background: #191722; border: 1px solid #2A2736; border-left: 3px solid #7C5CFF; }
button.reader-row:hover { background: #221E33; border-left-color: #FF4D9A; }
button.reader-row-folder { border-left-color: #FFB84D; }
.reader-badge { font-size: 10px; font-weight: 800; padding: 2px 7px; border-radius: 6px; background: rgba(200,200,220,.12); color: #C8C8DC; }
.reader-badge-pdf { background: rgba(255,77,154,.16); color: #FF4D9A; }
.reader-badge-epub { background: rgba(92,225,230,.14); color: #5CE1E6; }
.reader-size { font-size: 10px; color: #8A8F98; font-family: "JetBrains Mono", monospace; }
.reader-count { color: #5CE1E6; font-weight: 700; }
.reader-folder-ico { color: #FFB84D; font-size: 16px; }
.spook-err { color: #FF5C6C; }
.spook-ip-arch { color: #9CFF57; }
.spook-ip-umbrel { color: #5CE1E6; }
.spook-ip-oracle { color: #8A8F98; }
.spook-ip-poco { color: #FF4D9A; }
/* BorderStroke 2.dp do Card do app Android */
.spook-card-android { border: 2px solid #FF4D9A; }
.spook-card-arch { border: 2px solid #5CE1E6; }

.spook-msi {
  font-family: "Material Symbols Rounded";
  font-size: 17px;
  color: #5CE1E6;
  background-color: #1E1C2A;
  border: 1px solid #3A3648;
  border-radius: 10px;
  padding: 5px;
  min-width: 20px; min-height: 20px;
}
.spook-card-android .spook-msi {
  color: #FF4D9A; background-color: rgba(255, 77, 154, 0.14);
  border-color: rgba(255, 77, 154, 0.35);
}
.spook-card-arch .spook-msi {
  color: #5CE1E6; background-color: rgba(92, 225, 230, 0.12);
  border-color: rgba(92, 225, 230, 0.32);
}
.spook-msi-android {
  color: #FF4D9A; background-color: rgba(255, 77, 154, 0.14);
  border-color: rgba(255, 77, 154, 0.32);
}
.spook-card-android .spook-msi.spook-msi-arch {
  color: #5CE1E6; background-color: rgba(92, 225, 230, 0.12);
  border-color: rgba(92, 225, 230, 0.32);
}

.spook-gal-image { border-left: 4px solid #FF7A45; }
.spook-gal-video { border-left: 4px solid #B44AFF; }
.spook-gal-audio { border-left: 4px solid #5CE1E6; }
.spook-gal-file  { border-left: 4px solid #9AA4B2; }
.spook-gal-badge { font-size: 10px; font-weight: 700; border-radius: 8px; padding: 1px 7px; }
.spook-gal-badge-all   { color: #FF4D9A; background-color: rgba(255,77,154,0.22); }
.spook-gal-badge-image { color: #FF7A45; background-color: rgba(255,122,69,0.16); }
.spook-gal-badge-video { color: #B44AFF; background-color: rgba(180,74,255,0.16); }
.spook-gal-badge-audio { color: #5CE1E6; background-color: rgba(92,225,230,0.16); }
.spook-gal-badge-file  { color: #9AA4B2; background-color: rgba(154,164,178,0.16); }
button.spook-gal-filter {
  background-image: none; background-color: transparent; box-shadow: none;
  color: #8A8F98; border: 1px solid #3A3648; border-radius: 50px;
  padding: 4px 12px; font-size: 11px; font-weight: 600;
  min-height: 0; min-width: 0; transition: all 140ms ease;
}
button.spook-gal-filter:hover { color: #F4F1FF; border-color: #6E6A81; }
button.spook-gal-filter-all-on   { color: #FF4D9A; border-color: #FF4D9A; background-color: rgba(255,77,154,0.18); }
button.spook-gal-filter-image-on { color: #FF7A45; border-color: #FF7A45; background-color: rgba(255,122,69,0.18); }
button.spook-gal-filter-video-on { color: #B44AFF; border-color: #B44AFF; background-color: rgba(180,74,255,0.18); }
button.spook-gal-filter-audio-on { color: #5CE1E6; border-color: #5CE1E6; background-color: rgba(92,225,230,0.18); }
button.spook-gal-filter-file-on  { color: #9AA4B2; border-color: #9AA4B2; background-color: rgba(154,164,178,0.18); }

.spook-msg-arch {
  background: #16141F; border: 1px solid rgba(92, 225, 230, 0.45);
  border-radius: 22px; padding: 12px 16px; margin: 6px 0;
  box-shadow: 0 2px 10px rgba(0,0,0,0.35);
}
.spook-msg-phone {
  background: #211726; border: 1px solid rgba(255, 77, 154, 0.5);
  border-radius: 22px; padding: 12px 16px; margin: 6px 0;
  box-shadow: 0 2px 10px rgba(0,0,0,0.35);
}
.spook-bubble-r { border-radius: 22px 22px 6px 22px; }
.spook-bubble-l { border-radius: 22px 22px 22px 6px; }
.spook-bubble-mine { background: linear-gradient(90deg, rgba(255,77,154,0.32), rgba(224,64,251,0.22)); border-color: rgba(255,77,154,0.45); }
.spook-bubble-theirs { background: #16141F; border-color: rgba(92,225,230,0.45); }
.spook-msg-h { font-size: 11px; font-weight: 700; }
.spook-msg-h-arch { color: #5CE1E6; }
.spook-msg-h-phone { color: #FF4D9A; }
.spook-msg-txt { font-size: 14px; color: #FFFFFF; font-weight: 500; }
.spook-msg-filetext { font-family: "JetBrains Mono", monospace; font-size: 11px; color: #C9C4DA; background: rgba(124,92,255,.10); padding: 8px 10px; border-radius: 8px; }

button.spook-btn {
  background: #1E1C2A; color: #F4F1FF; border-radius: 22px;
  border: 1px solid #3A3648; padding: 7px 16px; font-size: 12px;
  font-weight: 600; transition: all 140ms ease;
}
button.spook-btn:hover { background: #2A2736; border-color: #6E6A81; }
button.spook-btn:active { background: #16141F; }
button.spook-btn:focus { outline: 2px solid #FF4D9A; outline-offset: 2px; }
button.spook-btn.spook-msi-btn { padding: 6px 11px; }
button.spook-accent {
  background: #FF4D9A; color: #0B0A12; border: none; font-weight: 700;
  transition: all 140ms ease;
}
button.spook-accent:hover { background: #FF6BA8; box-shadow: 0 0 14px 0 rgba(255, 77, 154, 0.45); }
button.spook-ok-btn { background: #5CE1E6; color: #0B0A12; border: none; font-weight: 700; }
button.spook-warn-btn { background: #FF7A45; color: #0B0A12; border: none; font-weight: 700; }
button.spook-err-btn { background: #FF5C6C; color: #0B0A12; border: none; font-weight: 700; }
button.spook-tab {
  background: transparent; background-image: none; color: #8A8F98;
  padding: 6px 16px; font-size: 11px; font-weight: 700;
  border: 1px solid #3A3648; border-radius: 999px;
  box-shadow: none; outline: none; transition: all 150ms ease;
}
button.spook-tab:hover {
  background: transparent; background-image: none; color: #F4F1FF;
  border-color: #6E6A81; box-shadow: none; outline: none;
}
button.spook-tab-on {
  background: rgba(255, 77, 154, 0.14); background-image: none; color: #FF4D9A;
  padding: 6px 16px; font-size: 11px; font-weight: 700;
  border: 1px solid rgba(255, 77, 154, 0.55); border-radius: 999px;
  box-shadow: none; outline: none;
}
.spook-input {
  background: #16141F; color: #F4F1FF; border: 1px solid #3A3648;
  border-radius: 22px; padding: 9px 16px; font-size: 13px;
  transition: all 140ms ease;
}
.spook-input:focus {
  border-color: #FF4D9A; box-shadow: 0 0 0 3px rgba(255, 77, 154, 0.15);
}
.spook-scan-card {
  background: #16141F; border-radius: 18px; border: 1px solid #3A3648;
  padding: 10px 12px; transition: all 140ms ease;
}
.spook-scan-card:hover { background: #1E1C2A; border-color: #FF4D9A; }
.spook-scan-section {
  font-family: "JetBrains Mono", "JetBrainsMono NF", monospace;
  font-size: 11px; font-weight: 700; color: #5CE1E6;
  padding: 10px 0 6px 0;
}
.spook-cmd-card {
  background: #16141F; border-radius: 18px; border: 1px solid #3A3648;
  padding: 10px; min-width: 100px; min-height: 70px;
  transition: all 140ms ease;
}
.spook-cmd-card:hover { border-color: #FF4D9A; background: #1E1C2A; }
.spook-msi-btn { font-family: "Material Symbols Rounded"; font-size: 16px; color: #5CE1E6; }
.spook-msi-btn.spook-gal-ico-image { color: #FF7A45; }
.spook-msi-btn.spook-gal-ico-video { color: #B44AFF; }
.spook-msi-btn.spook-gal-ico-audio { color: #5CE1E6; }
.spook-msi-btn.spook-gal-ico-file  { color: #9AA4B2; }
.spook-msi-copy { color: #FF4D9A; }
.spook-msi-del { color: #FF5C6C; }
.spook-msi-send { color: #FF4D9A; }
.spook-msi-attach { color: #5CE1E6; }
.fin-ico { font-family: "Material Symbols Rounded"; font-size: 20px; }
.fin-ico-send { color: #0B0A12; }
.spook-msi-inline { font-family: "Material Symbols Rounded"; }
.spook-btn-text { font-size: 12px; font-weight: 600; }
.spook-btn-text-sm { font-size: 11px; font-weight: 600; }

/* PAD segment buttons (pills with icons, matching Android AbaPill) */
.pad-seg-btn {
  background: transparent;
  background-image: none;
  box-shadow: none;
  border: 1px solid #3A3648;
  border-radius: 999px;
  padding: 6px 12px;
  min-height: 0;
  min-width: 0;
  transition: all 140ms ease;
}
.pad-seg-btn:hover {
  background: rgba(255, 77, 154, 0.1);
  border-color: #6E6A81;
}
.pad-seg-btn:focus {
  outline: 2px solid #FF4D9A;
  outline-offset: 2px;
}
.pad-seg-btn:hover .pad-seg-lbl,
.pad-seg-btn:focus .pad-seg-lbl {
  color: #F4F1FF;
}
.pad-seg-lbl {
  font-family: "JetBrains Mono", "JetBrainsMono NF", monospace;
  font-size: 11px;
  font-weight: 700;
  color: #8A8F98;
  padding: 0 2px;
}

/* PAD segment buttons - active state (mirrors Android active pill) */
.pad-seg-btn.pad-seg-on {
  background: rgba(255, 77, 154, 0.14);
  border-color: rgba(255, 77, 154, 0.55);
}
.pad-seg-btn.pad-seg-on .pad-seg-lbl {
  color: #FF4D9A;
}
.pad-seg-btn.pad-seg-on .spook-msi,
.pad-seg-btn.pad-seg-on .fin-ico {
  color: #FF4D9A;
  background-color: rgba(255, 77, 154, 0.14);
  border-color: rgba(255, 77, 154, 0.35);
}

/* Color variants for each pill (NOTES=TASKS=FINANCE=HOURS) */
.pad-seg-btn.pad-seg-notes.pad-seg-on { background: rgba(156, 255, 87, 0.14); border-color: rgba(156, 255, 87, 0.55); }
.pad-seg-btn.pad-seg-notes.pad-seg-on .pad-seg-lbl { color: #9CFF57; }
.pad-seg-btn.pad-seg-notes.pad-seg-on .spook-msi { color: #9CFF57; background-color: rgba(156, 255, 87, 0.14); border-color: rgba(156, 255, 87, 0.35); }

.pad-seg-btn.pad-seg-tasks.pad-seg-on { background: rgba(180, 74, 255, 0.14); border-color: rgba(180, 74, 255, 0.55); }
.pad-seg-btn.pad-seg-tasks.pad-seg-on .pad-seg-lbl { color: #B44AFF; }
.pad-seg-btn.pad-seg-tasks.pad-seg-on .spook-msi { color: #B44AFF; background-color: rgba(180, 74, 255, 0.14); border-color: rgba(180, 74, 255, 0.35); }

.pad-seg-btn.pad-seg-finance.pad-seg-on { background: rgba(255, 122, 69, 0.14); border-color: rgba(255, 122, 69, 0.55); }
.pad-seg-btn.pad-seg-finance.pad-seg-on .pad-seg-lbl { color: #FF7A45; }
.pad-seg-btn.pad-seg-finance.pad-seg-on .fin-ico { color: #FF7A45; background-color: rgba(255, 122, 69, 0.14); border-color: rgba(255, 122, 69, 0.35); }

.pad-seg-btn.pad-seg-hours.pad-seg-on { background: rgba(180, 74, 255, 0.14); border-color: rgba(180, 74, 255, 0.55); }
.pad-seg-btn.pad-seg-hours.pad-seg-on .pad-seg-lbl { color: #B44AFF; }
.pad-seg-btn.pad-seg-hours.pad-seg-on .fin-ico { color: #B44AFF; background-color: rgba(180, 74, 255, 0.14); border-color: rgba(180, 74, 255, 0.35); }

.spook-cmd-danger { border-color: #FF5C6C; }

    /* ============================ IA CHAT ============================ */
    .ia-title { font-size: 20px; font-weight: 700; color: #F4F1FF; font-family: "JetBrains Mono", "JetBrainsMono NF", monospace; }
    .ia-status-online { font-size: 12px; color: #5CE1E6; font-family: "JetBrains Mono", "JetBrainsMono NF", monospace; }
    .ia-status-offline { font-size: 12px; color: #FFC400; font-family: "JetBrains Mono", "JetBrainsMono NF", monospace; }
    .ia-clear-btn { background: transparent; color: #FF5C6C; border: 1px solid #FF5C6C; border-radius: 8px; padding: 4px 12px; font-size: 11px; font-weight: 600; }
    .ia-clear-btn:hover { background: rgba(255, 92, 108, 0.15); }

    .ia-msg-card { background: #16141F; border: 1px solid #3A3648; border-radius: 22px 22px 22px 6px; padding: 12px 16px; margin: 6px 0; box-shadow: 0 2px 10px rgba(0,0,0,0.35); transition: all 140ms ease; }
    .ia-msg-card:hover { background: #1E1C2A; border-color: #6E6A81; }
    .ia-msg-card-user { background: linear-gradient(90deg, rgba(255,77,154,0.32), rgba(224,64,251,0.22)); border-color: rgba(255,77,154,0.35); border-radius: 22px 22px 6px 22px; }
    .ia-msg-card-user:hover { background: linear-gradient(90deg, rgba(255,77,154,0.38), rgba(224,64,251,0.26)); border-color: #FF4D9A; }

    .ia-avatar { min-width: 28px; min-height: 28px; border-radius: 14px; border: 1px solid; margin-top: 4px; }
    .ia-avatar-ia { background: rgba(92,225,230,0.12); border-color: rgba(92,225,230,0.5); }
    .ia-avatar-user { background: rgba(255,77,154,0.16); border-color: rgba(255,77,154,0.5); }
    .ia-avatar-lbl { font-size: 11px; font-weight: 700; font-family: "JetBrains Mono", monospace; padding-top: 3px; }
    .ia-avatar-lbl-ia { color: #5CE1E6; }
    .ia-avatar-lbl-user { color: #FF4D9A; }
    .ia-avatar-grande { min-width: 44px; min-height: 44px; border-radius: 22px; }
    .ia-avatar-grande.ia-avatar-lbl { font-size: 16px; }
    .ia-empty-title { font-size: 16px; font-weight: 700; color: #F4F1FF; font-family: "JetBrains Mono", monospace; }
    .ia-empty-hint { font-size: 13px; color: #8A8F98; }

    .ia-msg-header { font-size: 11px; font-weight: 700; margin-bottom: 6px; }
    .ia-msg-header-user { color: #FF4D9A; }
    .ia-msg-header-ia { color: #5CE1E6; }

    .ia-msg-text { font-size: 13px; color: #F4F1FF; line-height: 1.5; }
    .ia-msg-actions { }
    .ia-msg-action-btn { background: transparent; color: #8A8F98; border: none; border-radius: 6px; padding: 4px; font-size: 14px; min-width: 28px; min-height: 28px; }
    .ia-msg-action-btn:hover { background: rgba(255, 77, 154, 0.14); color: #FF4D9A; }
    .ia-msg-action-btn-del:hover { background: rgba(255, 92, 108, 0.15); color: #FF5C6C; }

    .ia-thinking { font-size: 13px; color: #B44AFF; font-style: italic; padding: 8px 12px; margin: 4px 0; }
    .ia-input-box { background: #16141F; border: 1px solid #3A3648; border-radius: 22px; padding: 6px; transition: all 140ms ease; }
    .ia-send-btn { border-radius: 50%; min-width: 44px; min-height: 44px; padding: 0; }
    .ia-input { background: transparent; color: #F4F1FF; border: none; padding: 8px 12px; font-size: 13px; }
    .ia-input:focus { border: none; box-shadow: none; outline: none; }

    /* Tela de tablet/celular grande centralizada nos chats: as bolhas vivem
       so dentro dela, com borda neon do app em volta. */
    .spook-device {
      background: #0B0A12; border: 2px solid #FF4D9A; border-radius: 28px;
      padding: 14px; box-shadow: 0 0 26px rgba(255,77,154,0.35), inset 0 0 18px rgba(92,225,230,0.10);
    }

notebook.spook-tabs > stack { background: #0B0A12; }
notebook.spook-tabs > stack > * { background: transparent; }
scrolledwindow, scrolledwindow > viewport { background: transparent; }
notebook.spook-tabs > header {
  background: #0B0A12;
  border-bottom: 1px solid #2A2736;
}
notebook.spook-tabs > header > tabs > tab {
  background: transparent; background-image: none; color: #B8B4C8;
  padding: 10px 20px; font-size: 12px; font-weight: 700; border: none;
  box-shadow: none; transition: all 150ms ease;
}
notebook.spook-tabs > header > tabs > tab:hover {
  background: transparent; background-image: none; color: #F4F1FF;
  box-shadow: none;
}
notebook.spook-tabs > header > tabs > tab:checked {
  background: transparent; background-image: none; color: #FF4D9A;
  border-bottom: 2px solid #FF4D9A; box-shadow: none; outline: none;
}
scrollbar { background-color: transparent; border: none; }
scrollbar slider {
  background-color: #3A3648; border-radius: 8px;
  min-width: 6px; min-height: 6px; margin: 2px;
}
scrollbar slider:hover { background-color: #FF4D9A; }
scrollbar:disabled slider { background-color: #2A2736; }
"""


def ler(caminho):
    try:
        return Path(caminho).read_text().strip()
    except OSError:
        return None


def hora(ts):
    try:
        return datetime.datetime.fromtimestamp(int(ts) / 1000).strftime("%d/%m %H:%M")
    except Exception:
        return ""


def _fmt_bytes(b):
    try:
        b = float(b)
    except (TypeError, ValueError):
        return "--"
    if b >= 1024 ** 3:
        return f"{b / 1024 ** 3:.1f} GB"
    if b >= 1024 ** 2:
        return f"{b / 1024 ** 2:.1f} MB"
    if b >= 1024:
        return f"{b / 1024:.0f} KB"
    return f"{b:.0f} B"


def executar(cmd):
    try:
        if isinstance(cmd, list):
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["sh", "-c", cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def executar_output(cmd, timeout=30):
    try:
        if isinstance(cmd, list):
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        else:
            r = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, timeout=timeout)
        return r.stdout + r.stderr
    except Exception as e:
        return str(e)[:200]


_CPU_PREV = [0, 0]


def metricas_arch():
    bat = ler("/sys/class/power_supply/BAT1/capacity") or ler("/sys/class/power_supply/BAT0/capacity") or "--"
    bat_status = ler("/sys/class/power_supply/BAT1/status") or ler("/sys/class/power_supply/BAT0/status") or ""
    mem = {}
    try:
        for linha in Path("/proc/meminfo").read_text().splitlines():
            parts = linha.replace(":", " ").split()
            if len(parts) >= 2:
                mem[parts[0]] = int(parts[1])
        total = mem.get("MemTotal", 1)
        avail = mem.get("MemAvailable", 0)
        ram_pct = int((total - avail) * 100 / total)
        ram_used = (total - avail) // 1024
        ram_total = total // 1024
    except OSError:
        ram_pct, ram_used, ram_total = 0, 0, 0
    try:
        load = Path("/proc/loadavg").read_text().split()[0]
    except OSError:
        load = "--"
    try:
        temps = []
        for p in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
            try:
                t = int(p.read_text().strip()) // 1000
                temps.append(t)
            except (ValueError, OSError):
                pass
        cpu_temp = max(temps) if temps else 0
    except OSError:
        cpu_temp = 0
    try:
        disk = shutil.disk_usage("/")
        disk_pct = int(disk.used * 100 / disk.total)
        disk_used = disk.used // (1024 * 1024 * 1024)
        disk_total = disk.total // (1024 * 1024 * 1024)
    except OSError:
        disk_pct, disk_used, disk_total = 0, 0, 0
    try:
        linhas = Path("/proc/stat").read_text().splitlines()
        campos = linhas[0].split()[1:]
        total_t = sum(int(c) for c in campos)
        idle_t = int(campos[3]) + int(campos[4]) if len(campos) > 4 else int(campos[3])
        prev = _CPU_PREV
        if prev[0] > 0:
            d_total = total_t - prev[0]
            d_idle = idle_t - prev[1]
            cpu_pct = int(100 * (1 - (d_idle / d_total))) if d_total > 0 else 0
        else:
            cpu_pct = 0
        _CPU_PREV[0] = total_t
        _CPU_PREV[1] = idle_t
    except (OSError, ValueError, IndexError):
        cpu_pct = 0
    return bat, bat_status, ram_pct, ram_used, ram_total, load, cpu_temp, cpu_pct, disk_pct, disk_used, disk_total


PERFIS_SCAN = [
    {"nome": "LIVE HOST", "desc": "Ping sweep — checks if hosts respond.", "cmd": "nmap -sn {alvo}", "secao": "NETWORK", "alvo": True},
    {"nome": "NETWORK SCANNER", "desc": "Discovers hosts on an authorized CIDR.", "cmd": "nmap -sn {alvo}", "secao": "NETWORK", "alvo": True},
    {"nome": "COMMON PORTS", "desc": "Top 100 most used TCP ports.", "cmd": "nmap -sT --top-ports 100 {alvo}", "secao": "NETWORK", "alvo": True},
    {"nome": "FULL PORTS", "desc": "All 65535 TCP ports, faster min-rate.", "cmd": "nmap -p- --min-rate 3000 {alvo}", "secao": "NETWORK", "alvo": True},
    {"nome": "SERVICES", "desc": "Identifies services on specified ports.", "cmd": "nmap -sT -sV -p {portas} {alvo}", "secao": "NETWORK", "alvo": True, "portas": True},
    {"nome": "OS DETECTION", "desc": "Service fingerprint; OS limited without root.", "cmd": "nmap -sT -sV --osscan-limit {alvo}", "secao": "NETWORK", "alvo": True},
    {"nome": "COMPLETE SCAN", "desc": "Default scripts + version detection.", "cmd": "nmap -sC -sV {alvo}", "secao": "NETWORK", "alvo": True},
    {"nome": "VULN SCAN", "desc": "Nmap vulnerability scripts against the target.", "cmd": "nmap --script vuln {alvo}", "secao": "NETWORK", "alvo": True},
    {"nome": "VULN TARGETED", "desc": "Vuln scripts on 80,443,445,3389.", "cmd": "nmap -sV --script vuln -p80,443,445,3389 {alvo}", "secao": "NETWORK", "alvo": True},
    {"nome": "BANNER GRAB", "desc": "Grabs the service banner with netcat.", "cmd": "nc -nv {alvo} {portas}", "secao": "NETWORK", "alvo": True, "portas": True},

    {"nome": "HTTP HEADERS", "desc": "Status code and headers.", "cmd": "curl -I -L --max-redirs 3 --connect-timeout 10 --max-time 20 {alvo}", "secao": "WEB", "alvo": True},
    {"nome": "HTTP RESPONSE", "desc": "First 200KB of the page.", "cmd": "curl -L --max-redirs 3 --connect-timeout 10 --max-time 20 --range 0-204799 {alvo}", "secao": "WEB", "alvo": True},
    {"nome": "NIKTO", "desc": "Web server vulnerability scan.", "cmd": "nikto -h {alvo}", "secao": "WEB", "alvo": True, "tool": "nikto"},
    {"nome": "GOBUSTER DIRS", "desc": "Brute-forces common web directories.", "cmd": "gobuster dir -u {alvo} -w /usr/share/wordlists/common.txt", "secao": "WEB", "alvo": True, "tool": "gobuster"},

    {"nome": "DNS RECORDS", "desc": "Queries DNS records.", "cmd": "nslookup {alvo}", "secao": "ENUM", "alvo": True},
    {"nome": "SUBDOMAINS", "desc": "Brute-forces DNS subdomains.", "cmd": "gobuster dns -d {alvo} -w /usr/share/wordlists/subdomains.txt", "secao": "ENUM", "alvo": True, "tool": "gobuster"},
    {"nome": "SMB ENUM", "desc": "Enumerates SMB shares and users.", "cmd": "nmap --script smb-enum-shares,smb-enum-users -p445 {alvo}", "secao": "ENUM", "alvo": True},
    {"nome": "FTP ANON", "desc": "Checks anonymous FTP login.", "cmd": "nmap --script ftp-anon -p21 {alvo}", "secao": "ENUM", "alvo": True},
    {"nome": "WHOIS", "desc": "Queries domain registration.", "cmd": "whois {alvo}", "secao": "ENUM", "alvo": True},
    {"nome": "TRACEROUTE", "desc": "Network route to the target.", "cmd": "traceroute {alvo}", "secao": "ENUM", "alvo": True},

    {"nome": "MY NETWORK", "desc": "Local network interfaces and hostname.", "cmd": "ip -br addr; echo; hostname", "secao": "LOCAL", "alvo": False},
    {"nome": "LOCAL ENUM", "desc": "System identity, kernel, uptime, processes.", "cmd": "whoami; id; uname -a; echo; uptime; echo; ps aux --sort=-%cpu | head -15", "secao": "LOCAL", "alvo": False},
    {"nome": "SUID FIND", "desc": "Finds SUID files.", "cmd": 'find / -xdev -perm -4000 -type f -print 2>/dev/null | head -30', "secao": "LOCAL", "alvo": False},
    {"nome": "TCP CONNECT TEST", "desc": "Tests TCP connection to host:port.", "cmd": "nc -vz -w 5 {alvo} {portas}", "secao": "LOCAL", "alvo": True, "portas": True},

    {"nome": "AUTO PENTEST", "desc": "Full automated recon: discover, ports, services, HTTP, enum.", "cmd": "echo 'Run recon.sh manually from terminal'", "secao": "AUTO", "alvo": True},
]

MEDIA_COMMANDS = [
    ("PREV", "\ue045", ["playerctl", "previous"]),
    ("PLAY", "\ue037", ["playerctl", "play-pause"]),
    ("NEXT", "\ue044", ["playerctl", "next"]),
    ("VOL-", "\ue04d", ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%-"]),
    ("VOL+", "\ue050", ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%+"]),
]

NETWORK_COMMANDS = [
    ("INTERFACES", "\ue80b", "ip -br addr"),
    ("ROUTES", "\ue55b", "ip route"),
    ("DNS", "\ue8b6", "resolvectl status 2>/dev/null || cat /etc/resolv.conf"),
    ("PORTS", "\ue335", "ss -tlnp"),
    ("TAILSCALE", "\ue894", "tailscale status 2>/dev/null || echo 'tailscale not running'"),
    ("PUBLIC IP", "\ue80b", "curl -s --max-time 5 https://ifconfig.me || echo 'offline'"),
]

SYSTEM_COMMANDS = [
    ("LOCK", "\ue897", "loginctl lock-session", False),
    ("SCREENSHOT", "\ue412", "grim -g '$(slurp)' /tmp/spook-screenshot.png 2>/dev/null && notify-send 'Screenshot saved' || echo 'grim not installed'", False),
    ("RELOAD WM", "\ue5d5", "hyprctl reload", False),
    ("SUSPEND", "\ue8ac", "systemctl suspend", True),
    ("REBOOT", "\ue5d5", "systemctl reboot", True),
    ("SHUTDOWN", "\ue8ac", "systemctl poweroff", True),
]


class SpookOverlay(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="com.taylor.spook.overlay")
        self._chat_msgs = {}   # id -> msg (cache vivo; socket + espelho reconciliam)
        self._tasks_cache = {}   # id -> task (socket do relay; o PAD desenha)
        self._finance_cache = {}  # id -> expense (socket do relay; o PAD desenha)
        self._chat_last_merge = ""
        self._chat_last_draw = ""
        self._socket_online = False
        self._presenca_celular = False  # celular com socket ativo no servidor (via rede, nao adb USB)
        self.arch_status_label = Gtk.Label(xalign=0)
        self.arch_metrics_label = Gtk.Label(xalign=0)
        self.arch_bat_label = Gtk.Label(xalign=0)
        self.arch_ram_label = Gtk.Label(xalign=0)
        self.arch_disk_label = Gtk.Label(xalign=0)
        self.arch_cpu_label = Gtk.Label(xalign=0)
        self.arch_temp_label = Gtk.Label(xalign=0)
        self.arch_load_label = Gtk.Label(xalign=0)
        self.android_online_label = Gtk.Label(xalign=0)
        self.android_bat_label = Gtk.Label(xalign=0)
        self.android_ram_label = Gtk.Label(xalign=0)
        self.android_disk_label = Gtk.Label(xalign=0)
        self.android_cpu_label = Gtk.Label(xalign=0)
        self.android_temp_label = Gtk.Label(xalign=0)
        self.android_load_label = Gtk.Label(xalign=0)
        self.umbrel_status_label = Gtk.Label(xalign=0)
        self.umbrel_bat_label = Gtk.Label(xalign=0)
        self.umbrel_ram_label = Gtk.Label(xalign=0)
        self.umbrel_disk_label = Gtk.Label(xalign=0)
        self.umbrel_cpu_label = Gtk.Label(xalign=0)
        self.umbrel_temp_label = Gtk.Label(xalign=0)
        self.umbrel_load_label = Gtk.Label(xalign=0)
        self._ips_visiveis = True
        self.stop_threads = False
        self._enviando_arquivo = False
        self.local_label = Gtk.Label(xalign=0, wrap=True)
        self.local_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.home_local_label = Gtk.Label(xalign=0, wrap=True)
        self.home_local_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.home_arch_label = Gtk.Label(xalign=0, wrap=True)
        self.home_arch_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.home_arch_label.add_css_class("spook-loc")
        self.home_cel_label = Gtk.Label(xalign=0, wrap=True)
        self.home_cel_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.home_cel_label.add_css_class("spook-loc")
        self._dados_local = {}
        self.home_map_arch = self._btn_icone("\ue89e", "OPEN ARCH MAPS", horizontal=True)
        self.home_map_arch.add_css_class("spook-btn")
        self.home_map_arch.connect("clicked", lambda *_: self._abrir_mapa("arch"))
        self.home_map_cel = self._btn_icone("\ue89e", "OPEN ANDROID MAPS", horizontal=True)
        self.home_map_cel.add_css_class("spook-btn")
        self.home_map_cel.connect("clicked", lambda *_: self._abrir_mapa("celular"))
        self.home_map_refresh = self._btn_icone("\ue5d5", "REFRESH")
        self.home_map_refresh.add_css_class("spook-btn")
        self.home_map_refresh.connect("clicked", lambda *_: (self._atualizar_local(), self._bg(self._update_local_arch)))
        self.chat_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.chat_box.set_hexpand(True)
        self.chat_status_label = Gtk.Label(xalign=1, label="")
        self.chat_status_label.add_css_class("spook-note")
        self.chat_entry = None
        self.scan_output_label = Gtk.Label(xalign=0, wrap=True)
        self.scan_output_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.cmd_output_label = Gtk.Label(xalign=0, wrap=True)
        self.cmd_output_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.ai_chat_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.ai_entry = None
        self.ai_loading = False
        self.ai_session_id = ""
        self.status_label = None
        self.hub_sub_tabs = None
        self.hub_pages = None
        self.janela = None
        self._mostrar_ao_pronto = (
            os.environ.get("SPOOK_PANEL_SHOW") == "1"
            or Path("/tmp/spook-panel-show").exists()
        )
        if self._mostrar_ao_pronto:
            try:
                Path("/tmp/spook-panel-show").unlink()
            except OSError:
                pass
        if PANEL_MODE:
            # SIGUSR1 = mostrar/esconder o painel (o atalho do Hyprland manda isso)
            signal.signal(signal.SIGUSR1, lambda *_: GLib.idle_add(self._alternar_painel))

    def do_activate(self):
        if self.janela is not None:
            self.janela.present()
            return
        display = Gdk.Display.get_default()
        css = Gtk.CssProvider()
        css.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(
            display, css, Gtk.STYLE_PROVIDER_PRIORITY_USER + 10
        )
        if PANEL_MODE:
            css_painel = Gtk.CssProvider()
            css_painel.load_from_data(CSS_PAINEL.encode())
            Gtk.StyleContext.add_provider_for_display(
                display, css_painel, Gtk.STYLE_PROVIDER_PRIORITY_USER + 100
            )

        janela = Gtk.ApplicationWindow(application=self)
        janela.set_title("SPOOK")
        janela.set_default_size(640, 800)
        janela.set_resizable(True)
        janela.add_css_class("spook")
        if PANEL_MODE:
            self._configurar_painel(janela)
        if ICON.exists():
            try:
                pix = GdkPixbuf.Pixbuf.new_from_file_at_size(str(ICON), 64, 64)
                janela.set_icon(Gdk.Texture.new_for_pixbuf(pix))
            except Exception:
                janela.set_icon_name("spook")
        self.janela = janela

        raiz = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        raiz.add_css_class("spook-root")
        if PANEL_MODE:
            raiz.add_css_class("spook-panel-root")
        raiz.set_hexpand(True)
        raiz.set_vexpand(True)

        cabeca = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if ICON.exists():
            try:
                img = Gtk.Image.new_from_file(str(ICON))
                img.set_pixel_size(24)
                cabeca.append(img)
            except Exception:
                pass
        titulo = Gtk.Label(label="SPOOK", xalign=0)
        titulo.add_css_class("spook-title")
        titulo.set_hexpand(True)
        titulo.set_ellipsize(Pango.EllipsizeMode.END)
        cabeca.append(titulo)
        status = Gtk.Label(label="SPOOK // OFFLINE", xalign=1)
        status.add_css_class("spook-sub")
        status.add_css_class("spook-status")
        status.set_ellipsize(Pango.EllipsizeMode.END)
        status.set_margin_end(10)
        self.status_label = status
        cabeca.append(status)
        raiz.append(cabeca)

        fio = Gtk.Box()
        fio.add_css_class("spook-neon")
        fio.set_size_request(-1, 2)
        raiz.append(fio)

        if not PANEL_MODE:
            # tornar a janela arrastável clicando no cabeçalho
            # (GTK4 não tem gtk_window_begin_move; arraste manual via janela.move)
            drag_origem = {}

            def _on_drag_begin(gesture, x, y):
                drag_origem.update(px=self.janela.get_position())

            def _on_drag_update(gesture, dx, dy):
                self.janela.move(int(drag_origem["px"][0] + dx), int(drag_origem["px"][1] + dy))

            gesto_arraste = Gtk.GestureDrag()
            gesto_arraste.set_button(Gdk.BUTTON_PRIMARY)
            gesto_arraste.connect("drag-begin", _on_drag_begin)
            gesto_arraste.connect("drag-update", _on_drag_update)
            cabeca.add_controller(gesto_arraste)

        tabs = Gtk.Notebook()
        tabs.add_css_class("spook-tabs")
        tabs.set_vexpand(True)
        if PANEL_MODE:
            # se as abas nao couberem, rolam em vez de alargar o painel
            tabs.set_scrollable(True)

        # Abas com ícones SVG (estilo Android bottom nav)
        def _aba_icone_texto(icone_nome, texto):
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            img = self._icone_svg(icone_nome, 16)
            box.append(img)
            lbl = Gtk.Label(label=texto)
            box.append(lbl)
            return box

        tabs.append_page(self._pagina_home(), _aba_icone_texto("notebook", "HOME"))
        pagina_hub = self._pagina_hub()
        self._pagina_hub_widget = pagina_hub
        tabs.append_page(pagina_hub, _aba_icone_texto("chat", "CHAT"))
        self.leitor_mgr = SpookLeitorManager(self)
        pagina_leitor = self.leitor_mgr.criar_pagina()
        tabs.append_page(pagina_leitor, _aba_icone_texto("book", "READER"))
        # PAD: notas cross-device (robô: relay -> SPOOK_DADOS/pad)
        self.pad_mgr = SpookPadManager(self)
        self.pad_mgr.task_listar_cb = self._tarefas_pedir
        self.pad_mgr.task_add_cb = self._tarefa_adicionar
        self.pad_mgr.task_toggle_cb = self._tarefa_marcar
        self.pad_mgr.task_del_cb = self._tarefa_apagar
        self.pad_mgr.task_due_cb = self._tarefa_atualizar_due_date
        self.pad_mgr.finance_listar_cb = self._finance_pedir
        self.pad_mgr.finance_parcela_cb = self._finance_parcela_toggle
        pagina_pad = self.pad_mgr.criar_pagina()
        tabs.append_page(pagina_pad, _aba_icone_texto("note", "PAD"))
        # IA: chat com memória compartilhada via relay (/ia namespace)
        # Shared session ID for memory sync with phone IA
        self.ia_sessao_id = "taylor-persistent"
        pagina_ia = self._criar_pagina_ia()
        tabs.append_page(pagina_ia, _aba_icone_texto("robot", "IA"))
        # RADAR: dashboard web de scans do Umbrel embutido no overlay
        # (WebKitGTK 6.0 quando disponivel; senao resumo nativo via API).
        pagina_radar = self._pagina_radar()
        tabs.append_page(pagina_radar, _aba_icone_texto("radar", "RADAR"))
        self._pagina_radar = pagina_radar
        self._pagina_leitor = pagina_leitor
        self._pagina_pad = pagina_pad
        self._pagina_ia = pagina_ia
        self._tabs = tabs
        tabs.connect("switch-page", self._ao_trocar_aba)
        if PANEL_MODE and os.environ.get("SPOOK_PANEL_PAGE"):
            try:
                tabs.set_current_page(int(os.environ["SPOOK_PANEL_PAGE"]))
            except ValueError:
                pass
        raiz.append(tabs)
        self._init_socketio()
        self._iniciar_watcher_notificacoes()

        janela.set_child(raiz)
        if PANEL_MODE:
            if self._mostrar_ao_pronto:
                janela.present()
            else:
                janela.set_visible(False)
        else:
            janela.present()
        self._atualizar()
        GLib.timeout_add_seconds(2, self._atualizar)
        GLib.timeout_add_seconds(6, self._merge_chat_espelho)
        teclado = Gtk.EventControllerKey()
        teclado.connect("key-pressed", self._tecla)
        janela.add_controller(teclado)


    def _configurar_painel(self, janela):
        """Transforma a janela num painel layer-shell (fora das workspaces)."""
        try:
            gi.require_version("Gtk4LayerShell", "1.0")
            from gi.repository import Gtk4LayerShell as LayerShell
            LayerShell.init_for_window(janela)
            LayerShell.set_namespace(janela, "spook-panel")
            LayerShell.set_layer(janela, LayerShell.Layer.TOP)
            for edge in (LayerShell.Edge.TOP, LayerShell.Edge.BOTTOM, LayerShell.Edge.RIGHT):
                LayerShell.set_anchor(janela, edge, True)
                LayerShell.set_margin(janela, edge, 8)
            LayerShell.set_exclusive_zone(janela, 0)
            LayerShell.set_keyboard_mode(janela, LayerShell.KeyboardMode.ON_DEMAND)
            print("[OVERLAY] painel layer-shell ativo", flush=True)
        except Exception as e:
            # X11/teste: segue como janela normal, mas com o tamanho do painel
            print(f"[OVERLAY] layer-shell indisponivel: {e}", flush=True)
        janela.set_decorated(False)
        janela.set_default_size(460, 1064)
        janela.add_css_class("spook-panel")

    def _alternar_painel(self):
        """Mostra/esconde o painel; chamado pelo SIGUSR1 do atalho."""
        if not PANEL_MODE:
            return False
        if self.janela is None:
            # sinal chegou antes da janela existir: mostra assim que criar
            self._mostrar_ao_pronto = True
            return False
        if self.janela.get_visible():
            self.janela.set_visible(False)
        else:
            self._mostrar_ao_pronto = False
            self.janela.present()
        return False

    def _pagina_radar(self):
        """Aba RADAR: dashboard de scans (Umbrel :8400) dentro do overlay.

        Com webkitgtk-6.0 instalado (WebKit 6.0, GTK4) o dashboard web roda
        embutido via WebView (atalhos, graficos e filtros incluidos). Sem o
        pacote, cai para um resumo nativo (Gtk) alimentado por /api/summary,
        com botoes de atualizar e de abrir o dashboard no navegador.
        """
        caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        caixa.set_hexpand(True)
        caixa.set_vexpand(True)
        cab = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cab.set_margin_start(8)
        cab.set_margin_end(8)
        cab.set_margin_top(6)
        titulo = Gtk.Label(label="RADAR — dashboard de scans", xalign=0)
        try:
            titulo.add_css_class("spook-section-title")
        except Exception:
            pass
        cab.append(titulo)
        self._radar_view = None
        self._radar_atualizar = None
        btn_nav = Gtk.Button(label="Abrir no navegador")
        btn_nav.connect("clicked", lambda _b: subprocess.Popen(["xdg-open", DASHBOARD_URL]))
        btn_att = Gtk.Button(label="↻ Atualizar")
        cab.append(btn_att)
        cab.append(btn_nav)
        caixa.append(cab)

        view = None
        try:
            gi.require_version("WebKit", "6.0")
            from gi.repository import WebKit
            view = WebKit.WebView()
            view.set_hexpand(True)
            view.set_vexpand(True)
            try:
                view.set_background_color(Gdk.RGBA(red=0.02, green=0.03, blue=0.04, alpha=1.0))
            except Exception:
                pass
            try:
                view.get_settings().set_property("enable-developer-extras", False)
            except Exception:
                pass

            def _download_started(_view, download):
                try:
                    nome = download.get_suggested_filename() or "spook-export.csv"
                    destino = Path.home() / "Downloads" / nome
                    destino.parent.mkdir(parents=True, exist_ok=True)
                    download.set_destination("file://" + str(destino))
                except Exception:
                    pass

            try:
                view.connect("download-started", _download_started)
            except Exception:
                pass

            def _decidir_policy(_view, decision, tipo):
                try:
                    if tipo == WebKit.PolicyDecisionType.NAVIGATION_ACTION:
                        uri = decision.get_request().get_uri() or ""
                        if uri and not uri.startswith(DASHBOARD_URL):
                            subprocess.Popen(["xdg-open", uri])
                            decision.ignore()
                            return True
                    decision.use()
                except Exception:
                    pass
                return False

            try:
                view.connect("decide-policy", _decidir_policy)
            except Exception:
                pass
            view.load_uri(DASHBOARD_URL)
            self._radar_view = view
            btn_att.connect("clicked", lambda _b: view.reload())
            caixa.append(view)
            return caixa
        except Exception:
            pass

        # Fallback nativo (sem WebKitGTK 6.0): resumo via API do dashboard.
        lbl = Gtk.Label(label="Carregando resumo do dashboard…", xalign=0, valign=Gtk.Align.START)
        lbl.set_wrap(True)
        try:
            lbl.add_css_class("spook-note")
        except Exception:
            pass
        caixa.append(self._scroll(lbl))

        def _formatar(d):
            t = d.get("totais") or {}
            linhas = [
                "RADAR — resumo ao vivo do dashboard (Umbrel)",
                "",
                f"Relatórios: {t.get('relatorios', '?')} · Dispositivos: {t.get('hosts', '?')} "
                f"(descobertos na LAN: {t.get('descobertos', 0)}, sem scan: {t.get('hosts_sem_scan', 0)})",
                f"Portas abertas: {t.get('portas_abertas', '?')} · Findings: {t.get('findings', '?')} "
                f"· Investigações: {t.get('investigacoes', '?')}",
                f"Último scan: {t.get('ultimo_scan') or '—'}",
                "",
                "FINDINGS",
            ]
            for f in (d.get("findings") or [])[:15]:
                linhas.append(f"• [{f.get('sev', '?')}] {f.get('titulo', '')} — {f.get('alvo', '')}: {f.get('detalhe', '')}")
            if not d.get("findings"):
                linhas.append("• nenhum finding")
            linhas += ["", "HOSTS"]
            for h in d.get("hosts") or []:
                portas = ", ".join(f"{p.get('porta')}/{p.get('proto')} {p.get('servico', '')}" for p in (h.get("portas") or []))
                rot = h.get("ip", "?") + (f" ({h['nome']})" if h.get("nome") else "")
                estado = " · sem scan" if h.get("sem_scan") else ""
                linhas.append(f"• {rot} — último: {h.get('ultimo') or '—'} · scans: {h.get('scans', 0)}{estado}")
                if portas:
                    linhas.append(f"    {portas}")
            invs = d.get("investigacoes") or []
            if invs:
                linhas += ["", "INVESTIGAÇÕES"]
                for i in invs[:10]:
                    linhas.append(f"• {i.get('nome', '')} — {i.get('total', 0)} scan(s), último {i.get('ultimo', '')}")
            linhas += ["",
                       "Para o dashboard completo (mapa, gráficos, filtros e atalhos), instale o pacote webkitgtk-6.0 "
                       "e reinicie o overlay — ou use “Abrir no navegador”. "
                       "(sudo pacman -S webkitgtk-6.0)"]
            return "\n".join(linhas)

        def _atualizar_nativo(*_a):
            def _busca():
                try:
                    with urllib.request.urlopen(DASHBOARD_URL + "api/summary", timeout=10) as r:
                        dados = json.loads(r.read().decode("utf-8", "replace"))
                    texto = _formatar(dados)
                except Exception as e:
                    texto = (f"Dashboard indisponível em {DASHBOARD_URL}\n({e})\n\n"
                             "Confira se o spook-dashboard está ativo no Umbrel e a tailnet está conectada.")
                GLib.idle_add(lambda: lbl.set_text(texto))

            threading.Thread(target=_busca, daemon=True).start()

        self._radar_atualizar = _atualizar_nativo
        btn_att.connect("clicked", _atualizar_nativo)
        _atualizar_nativo()
        return caixa

    def _ao_trocar_aba(self, _nb, pagina, _indice):
        # entrar na aba PAD ja' mostra o estado mais novo (o poll de 20 s cobre o resto)
        try:
            if pagina is self._pagina_pad:
                self.pad_mgr.sincronizar()
                self.pad_mgr.pedir_tarefas()
        except Exception:
            pass
        # o chat abre sempre na mensagem mais nova
        try:
            if pagina is getattr(self, "_pagina_hub_widget", None):
                self._scroll_chat_fim(force=True)
        except Exception:
            pass
        # RADAR: ao voltar, o dashboard embutido rebusca sem perder filtros;
        # no fallback nativo, recarrega o resumo via API.
        try:
            if pagina is getattr(self, "_pagina_radar", None):
                view_r = getattr(self, "_radar_view", None)
                if view_r is not None:
                    if not view_r.get_uri():
                        view_r.load_uri(DASHBOARD_URL)
                    else:
                        def _cb_radar(_v, _res, _u):
                            try:
                                _v.evaluate_javascript_finish(_res)
                            except Exception:
                                pass

                        view_r.evaluate_javascript(
                            "try{renderDash();loadReports();}catch(e){}", -1, None,
                            None, None, _cb_radar, None)
                elif getattr(self, "_radar_atualizar", None):
                    self._radar_atualizar()
        except Exception:
            pass

    def _tecla(self, _ctrl, keyval, _code, _state):
        if keyval == Gdk.KEY_Escape:
            if PANEL_MODE:
                self.janela.set_visible(False)
            else:
                self.janela.close()
            return True
        return False

    def _fluxo(self, filhos, max_por_linha=4, espaco=6):
        """Fileira de botoes que quebra linha (cabe no painel de 460 px)."""
        fluxo = Gtk.FlowBox()
        fluxo.set_selection_mode(Gtk.SelectionMode.NONE)
        fluxo.set_max_children_per_line(max_por_linha)
        fluxo.set_min_children_per_line(1)
        fluxo.set_homogeneous(False)
        fluxo.set_row_spacing(espaco)
        fluxo.set_column_spacing(espaco)
        fluxo.set_valign(Gtk.Align.CENTER)
        for filho in filhos:
            fluxo.append(filho)
        return fluxo

    def _card(self, titulo, filhos):
        caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        caixa.add_css_class("spook-card")
        rotulo = Gtk.Label(label=titulo, xalign=0)
        rotulo.add_css_class("spook-card-title")
        caixa.append(rotulo)
        for filho in filhos:
            caixa.append(filho)
        return caixa

    def _scroll(self, filho):
        s = Gtk.ScrolledWindow()
        s.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        s.set_vexpand(True)
        s.set_hexpand(True)
        s.set_child(filho)
        return s

    def _clear(self, box):
        while (c := box.get_first_child()):
            box.remove(c)

    def _bg(self, fn):
        threading.Thread(target=lambda: self._safe(fn), daemon=True).start()

    def _safe(self, fn):
        try:
            fn()
        except Exception:
            # Background failures go to the journal; the ARCH label shows real
            # metrics only (an exception used to replace its status text).
            print("[OVERLAY] background error:", flush=True)
            traceback.print_exc()

    def _baixar_midia_http(self, nome):
        try:
            destino = MIDIA_OVERLAY_DIR / nome
            if destino.exists() and destino.stat().st_size > 0:
                return str(destino)
            destino.parent.mkdir(parents=True, exist_ok=True)
            url = _hub_url() + "/media/" + urllib.request.quote(nome)
            token = None
            arquivo_token = Path.home() / ".pentestlink" / "token_sessao.txt"
            if arquivo_token.exists():
                token = arquivo_token.read_text().strip() or None
            cab = {"Authorization": f"Bearer {token}"} if token else {}
            req = urllib.request.Request(url, headers=cab)
            tmp = destino.parent / (destino.name + ".dl")
            with urllib.request.urlopen(req, timeout=60) as r, open(str(tmp), "wb") as f:
                shutil.copyfileobj(r, f)
            tmp.rename(destino)
            if destino.exists() and destino.stat().st_size > 0:
                return str(destino)
        except urllib.error.HTTPError as e:
            # 404 = arquivo nao existe no hub (nao e hub morto): nao derruba
            # o HubRouter p/ reserva por causa de uma midia faltante.
            if e.code != 404:
                hub_router.mark_hub_unhealthy()
        except Exception:
            hub_router.mark_hub_unhealthy()
        return None

    def _abrir_midia_baixada(self, nome):
        path = self._baixar_midia_http(nome) or hub_store.baixar_midia(nome)
        if path:
            executar(["gio", "open", path])

    # ── notificacoes PC -> celular ──
    def _iniciar_watcher_notificacoes(self):
        """Encaminha notificacoes do desktop para o celular (via relay).

        Escuta as chamadas Notify no DBus do sistema (dbus-monitor) e manda
        app/titulo/texto como `notificacao_pc`; o relay repassa ao celular como
        `pc_notificacao`. O popup que o overlay mostra para notificacoes DO
        CELULAR e uma janela GTK (nao uma notificacao do sistema), entao nao e
        recapturado aqui: sem eco entre os dois lados.
        """
        if getattr(self, "_watcher_notif_ativo", False):
            return
        self._watcher_notif_ativo = True
        self._fila_notif_pc = []
        self._ultimas_notif_pc = []

        def _loop():
            import subprocess as sp
            while not self.stop_threads:
                try:
                    p = sp.Popen(
                        ["dbus-monitor", "--session",
                         "interface='org.freedesktop.Notifications',member='Notify'"],
                        stdout=sp.PIPE, stderr=sp.DEVNULL, text=True, bufsize=1,
                    )
                except Exception as e:
                    print(f"[OVERLAY] watcher de notificacoes: {e}", flush=True)
                    return
                bloco, dentro = [], False
                for linha in p.stdout:
                    if self.stop_threads:
                        p.terminate()
                        return
                    s = linha.strip()
                    if "member=Notify" in s:
                        dentro, bloco = True, []
                        continue
                    if not dentro:
                        continue
                    if s.startswith("string "):
                        v = s[len("string "):]
                        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                            v = v[1:-1]
                        bloco.append(v)
                    elif s.startswith("array ["):
                        # Fim dos argumentos basicos: app, replaces_id,
                        # icone, resumo, corpo. Depois vem o array de acoes.
                        if len(bloco) >= 3:
                            self._enviar_notificacao_pc(
                                bloco[0], bloco[2], bloco[3] if len(bloco) > 3 else ""
                            )
                        dentro, bloco = False, []
                p.wait()

        threading.Thread(target=_loop, daemon=True).start()

    def _enviar_notificacao_pc(self, app, titulo, texto):
        titulo = (titulo or "").strip()
        texto = (texto or "").strip()
        if not titulo and not texto:
            return
        agora = time.time()
        chave = (app, titulo, texto)
        ultimas = getattr(self, "_ultimas_notif_pc", [])
        if any(k == chave and agora - ts < 5 for k, ts in ultimas[-10:]):
            return  # apps costumam reenviar a mesma notificacao varias vezes
        ultimas.append((chave, agora))
        self._ultimas_notif_pc = ultimas[-20:]
        dados = {"app": app or "arch", "titulo": titulo, "texto": texto, "origem": "arch"}
        try:
            if self.sio and self.sio.connected:
                self.sio.emit("notificacao_pc", dados)
                return
        except Exception:
            pass
        fila = getattr(self, "_fila_notif_pc", None)
        if fila is None:
            fila = self._fila_notif_pc = []
        fila.append(dados)
        del fila[:-20]

    def _descarregar_notificacoes_pc(self):
        fila = list(getattr(self, "_fila_notif_pc", []) or [])
        self._fila_notif_pc = []
        for dados in fila:
            try:
                self.sio.emit("notificacao_pc", dados)
            except Exception:
                self._fila_notif_pc.append(dados)
                return

    def _escolher_arquivo(self, callback):
        dialog = Gtk.FileDialog()
        dialog.open(self.janela, None, lambda d, res: self._abrir_escolha(d, res, callback))

    def _abrir_escolha(self, dialog, res, callback):
        try:
            f = dialog.open_finish(res)
            if f:
                self._bg(lambda: callback(f.get_path()))
        except Exception:
            pass

    def _show_output_dialog(self, titulo, texto):
        win = Gtk.Window(title=titulo, transient_for=self.janela, modal=True)
        win.set_default_size(600, 400)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class("spook-root")
        lab = Gtk.Label(label=texto, xalign=0, wrap=True)
        lab.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        scroll = Gtk.ScrolledWindow()
        scroll.set_child(lab)
        scroll.set_vexpand(True)
        box.append(scroll)
        btn = self._btn_icone("\ue5cd", "CLOSE")
        btn.add_css_class("spook-btn")
        btn.add_css_class("spook-accent")
        btn.connect("clicked", lambda _: win.close())
        box.append(btn)
        win.set_child(box)
        win.present()

    def _ask_confirm(self, titulo, msg, on_yes):
        win = Gtk.Window(title="CONFIRM", transient_for=self.janela, modal=True)
        win.set_default_size(350, 150)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.add_css_class("spook-root")
        lab = Gtk.Label(label=msg, wrap=True)
        box.append(lab)
        row = Gtk.Box(spacing=8)
        yes = self._btn_icone("\ue037", "EXECUTE")
        yes.add_css_class("spook-err-btn")
        no = self._btn_icone("\ue5cd", "CANCEL")
        no.add_css_class("spook-btn")
        yes.connect("clicked", lambda _: (win.close(), on_yes()))
        no.connect("clicked", lambda _: win.close())
        row.append(yes)
        row.append(no)
        box.append(row)
        win.set_child(box)
        win.present()

    # ── HOME ──

    def _btn_icone(self, glyph, texto, horizontal=False, texto_css="spook-btn-text"):
        btn = Gtk.Button()
        box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL if horizontal else Gtk.Orientation.VERTICAL,
            spacing=3,
        )
        if glyph:
            ic = Gtk.Label(label=glyph)
            ic.add_css_class("spook-msi-btn")
            box.append(ic)
        tx = Gtk.Label(label=texto)
        tx.add_css_class(texto_css)
        box.append(tx)
        btn.set_child(box)
        return btn

    def _icone_svg(self, nome, tamanho=18, cor="#F4F1FF"):
        """Carrega um ícone SVG dos assets SPOOK (para abas de navegação).

        Os SVGs usam fill="currentColor", que o GTK nao resolve (viraria uma
        mancha preta). Grava uma copia com a cor fixa em ~/.cache e carrega.
        """
        path = Path.home() / ".local/share/icons/spook" / f"{nome}.svg"
        try:
            cache = Path.home() / ".cache" / "spook-icones"
            cache.mkdir(parents=True, exist_ok=True)
            alvo = cache / f"{nome}-{cor.lstrip('#')}.svg"
            if not alvo.exists():
                alvo.write_text(
                    path.read_text(encoding="utf-8").replace("currentColor", cor),
                    encoding="utf-8",
                )
            img = Gtk.Image.new_from_file(str(alvo))
            img.set_pixel_size(tamanho)
            return img
        except Exception:
            return Gtk.Label(label="")

    def _icone_msi(self, glifo, *classes):
        """Label com um glifo Material Symbols Rounded (mesmo ícone do app Android)."""
        lbl = Gtk.Label(label=glifo)
        lbl.add_css_class("fin-ico")
        for classe in classes:
            lbl.add_css_class(classe)
        return lbl

    def _icone_metric(self, chave, tamanho=18):
        """Cria um label com ícone Material Symbols para métricas (como no app Android)."""
        ic = Gtk.Label(label=self._MSI.get(chave, "\ue322"))
        ic.add_css_class("spook-msi")
        return ic

    # Ícones de métricas usam Material Symbols (igual ao app Android)
    # Ícones de navegação (abas) usam SVGs customizados da SPOOK
    _MSI = {
        "bat": "\ue1a5",
        "ram": "\ue322",
        "disk": "\uf3da",
        "cpu": "\ue30d",
        "temp": "\ue1ff",
        "load": "\ue9e4",
        "loc": "\ue0c8",  # Material Symbols "place" (pin)
        "server": "\ue2bd",
        "hub": "\ue875",
        "status": "\ue63e",
        "report": "\ue873",
        "media": "\ue413",
    }

    _NAV_ICONS = {
        "home": "notebook",    # HOME = notebook (notebook+celular no app)
        "chat": "chat",        # CHAT = nuvem de conversa
        "reader": "book",      # READER = livro
        "pad": "note",         # PAD = nota
        "galeria": "media",    # GALLERY = media
        "ghost": "ghost",      # SCANS = fantasminha
        "robot": "robot",      # IA = robozinho
    }

    def _linha_metrica(self, prefixo, chave, nome, lbl_valor):
        """Uma linha de metrica no estilo do GridMetricas do app Android:
        icone + (titulo / valor) + LinearProgressIndicator de 60dp."""
        if not hasattr(self, "_progs"):
            self._progs = {}
        linha = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        linha.set_margin_top(2)
        linha.set_margin_bottom(2)
        ic = self._icone_metric(chave)
        ic.set_valign(Gtk.Align.CENTER)
        linha.append(ic)

        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        col.set_hexpand(True)
        col.set_valign(Gtk.Align.CENTER)
        tit = Gtk.Label(label=nome, xalign=0)
        tit.add_css_class("spook-metric-title")
        col.append(tit)
        lbl_valor.add_css_class("spook-metric-value")
        col.append(lbl_valor)
        linha.append(col)

        prog = Gtk.ProgressBar()
        prog.add_css_class("spook-prog")
        prog.set_size_request(60, -1)
        prog.set_valign(Gtk.Align.CENTER)
        prog.set_fraction(0.0)
        linha.append(prog)
        self._progs[f"{prefixo}-{chave}"] = prog
        return linha

    def _set_prog(self, chave, frac, classe=""):
        prog = getattr(self, "_progs", {}).get(chave)
        if prog is None:
            return
        try:
            valor = max(0.0, min(1.0, float(frac or 0.0)))
        except (TypeError, ValueError):
            valor = 0.0
        prog.set_fraction(valor)
        for css in ("spook-prog-ok", "spook-prog-warn", "spook-prog-err", "spook-prog-pink"):
            prog.remove_css_class(css)
        if classe:
            prog.add_css_class(classe)

    def _rich_card(self, titulo, status_label, linhas, acento_css=""):
        prefixo = titulo.lower()
        caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        caixa.add_css_class("spook-rich-card")
        if acento_css:
            caixa.add_css_class(acento_css)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        rotulo = Gtk.Label(label=titulo, xalign=0)
        rotulo.add_css_class("spook-card-title")
        rotulo.set_hexpand(True)
        hdr.append(rotulo)
        status_label.add_css_class("spook-status")
        hdr.append(status_label)
        caixa.append(hdr)

        grade = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for chave, nome, texto_widget in linhas:
            if isinstance(texto_widget, str):
                tx = Gtk.Label(label=texto_widget, xalign=0)
                grade.append(self._linha_metrica(prefixo, chave, nome, tx))
            else:
                grade.append(self._linha_metrica(prefixo, chave, nome, texto_widget))
        caixa.append(grade)
        return caixa

    def _pagina_home(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        titulo = Gtk.Label(label="SYSTEM STATUS", xalign=0)
        titulo.add_css_class("spook-section-title")
        box.append(titulo)

        # no painel (460 px) os dois cards ficam um embaixo do outro
        colunas = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL if PANEL_MODE else Gtk.Orientation.HORIZONTAL,
            spacing=10,
        )
        android_card = self._rich_card(
            "ANDROID",
            self.android_online_label,
            [
                ("bat", "Battery", self.android_bat_label),
                ("ram", "RAM", self.android_ram_label),
                ("disk", "Disk", self.android_disk_label),
                ("cpu", "CPU", self.android_cpu_label),
                ("temp", "CPU Temp", self.android_temp_label),
                ("load", "Load", self.android_load_label),
            ],
            acento_css="spook-card-android",
        )
        android_card.set_hexpand(True)
        arch_card = self._rich_card(
            "ARCH",
            self.arch_status_label,
            [
                ("bat", "Battery", self.arch_bat_label),
                ("ram", "RAM", self.arch_ram_label),
                ("disk", "Disk", self.arch_disk_label),
                ("cpu", "CPU", self.arch_cpu_label),
                ("temp", "CPU Temp", self.arch_temp_label),
                ("load", "Load", self.arch_load_label),
            ],
            acento_css="spook-card-arch",
        )
        arch_card.set_hexpand(True)
        umbrel_card = self._rich_card(
            "UMBREL",
            self.umbrel_status_label,
            [
                ("bat", "Battery", self.umbrel_bat_label),
                ("ram", "RAM", self.umbrel_ram_label),
                ("disk", "Disk", self.umbrel_disk_label),
                ("cpu", "CPU", self.umbrel_cpu_label),
                ("temp", "CPU Temp", self.umbrel_temp_label),
                ("load", "Load", self.umbrel_load_label),
            ],
            acento_css="spook-card-arch",
        )
        umbrel_card.set_hexpand(True)
        colunas.append(android_card)
        colunas.append(arch_card)
        colunas.append(umbrel_card)
        box.append(colunas)

        # SERVER + IPS lado a lado: empilhados o home passa da altura da
        # janela e o card LOCATION fica cortado no rodape
        linha_infra = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL if PANEL_MODE else Gtk.Orientation.HORIZONTAL,
            spacing=10,
        )
        card_server = self._card_oracle_relay()
        card_ips = self._card_ips()
        card_server.set_hexpand(True)
        card_ips.set_hexpand(True)
        linha_infra.append(card_server)
        linha_infra.append(card_ips)
        box.append(linha_infra)
        box.append(self._card_local())
        box.set_margin_bottom(8)
        if not PANEL_MODE:
            # Responsivo ao tile: com a janela dividindo a tela (<1100px) os
            # cards empilham; tela inteira voltam lado a lado. Sem isso o
            # minimo de largura da HOME cortava a janela no tile.
            def _ajusta_home(_c=colunas, _i=linha_infra):
                try:
                    w = self.janela.get_allocation().width
                except Exception:
                    return True
                orient = Gtk.Orientation.VERTICAL if w < 1100 else Gtk.Orientation.HORIZONTAL
                for bx in (_c, _i):
                    if bx.get_orientation() != orient:
                        print(f"[OVERLAY] home responsiva: largura={w} -> {'vertical' if orient == Gtk.Orientation.VERTICAL else 'horizontal'}", flush=True)
                        bx.set_orientation(orient)
                return True
            GLib.timeout_add(500, _ajusta_home)
        GLib.timeout_add_seconds(10, self._refrescar_umbrel)
        self._bg(self._atualizar_umbrel)
        return self._scroll(box)

    def _card_oracle_relay(self):
        """Card de status do Spook Server (hub primario = Umbrel, reserva = Oracle)."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("spook-card")
        card.add_css_class("spook-rich-card")
        card.add_css_class("spook-card-arch")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ic = self._icone_metric("hub")
        ic.add_css_class("spook-msi-arch")
        hdr.append(ic)
        titulo = Gtk.Label(label="SPOOK SERVER", xalign=0)
        titulo.add_css_class("spook-card-title")
        titulo.add_css_class("spook-msg-h-arch")
        titulo.set_hexpand(True)
        hdr.append(titulo)
        card.append(hdr)

        self.relay_status_label = Gtk.Label(label="CHECKING…", xalign=0)
        self.relay_status_label.add_css_class("spook-status")
        self.relay_reports_label = Gtk.Label(label="—", xalign=0)
        self.relay_media_label = Gtk.Label(label="—", xalign=0)

        grade = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for chave, nome, lbl_valor in (
            ("status", "Status", self.relay_status_label),
            ("report", "Reports", self.relay_reports_label),
            ("media", "Media", self.relay_media_label),
        ):
            grade.append(self._linha_metrica("server", chave, nome, lbl_valor))
        card.append(grade)
        self._set_prog("server-status", 0.0, "spook-prog-err")
        self._set_prog("server-report", 0.0, "spook-prog-warn")
        self._set_prog("server-media", 0.0, "spook-prog-ok")

        self._bg(self._atualizar_oracle_relay)
        GLib.timeout_add_seconds(30, self._refrescar_status_relay)
        return card

    def _refrescar_status_relay(self):
        """Status do Oracle Relay: Online/Offline + connected clients via /api/connected."""
        def _fazer():
            try:
                import urllib.request, json, ssl
                tok = None
                tf = Path.home() / ".pentestlink" / "token_sessao.txt"
                if tf.exists():
                    tok = tf.read_text().strip() or None
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                req = urllib.request.Request(f"{_hub_url()}/healthz")
                if tok:
                    req.add_header("Authorization", f"Bearer {tok}")
                with urllib.request.urlopen(req, timeout=8, context=ctx) as r:
                    if r.status != 200:
                        cod = r.status
                        GLib.idle_add(lambda c=cod: self.relay_status_label.set_text(f"HTTP {c}"))
                        return
                # Check connected clients
                android_online = False
                try:
                    ireq = urllib.request.Request(f"{_hub_url()}/api/connected")
                    if tok:
                        ireq.add_header("Authorization", f"Bearer {tok}")
                    with urllib.request.urlopen(ireq, timeout=8, context=ctx) as ri:
                        conn = json.loads(ri.read().decode())
                    for info in conn.get("clients", {}).values():
                        if info.get("device") == "android":
                            android_online = True
                            break
                except Exception:
                    pass
                texto = "ONLINE"
                if android_online:
                    texto += " · Android"
                def _ok():
                    self.relay_status_label.set_text(texto)
                    self.relay_status_label.remove_css_class("spook-err")
                    self.relay_status_label.add_css_class("spook-ok")
                GLib.idle_add(_ok)
                GLib.idle_add(lambda: self._set_prog("server-status", 1.0, "spook-prog-ok"))
                GLib.idle_add(lambda: self._atualizar_status(android_online))
            except Exception:
                hub_router.mark_hub_unhealthy()

                def _err():
                    self.relay_status_label.set_text("OFFLINE")
                    self.relay_status_label.remove_css_class("spook-ok")
                    self.relay_status_label.add_css_class("spook-err")
                GLib.idle_add(_err)
                GLib.idle_add(lambda: self._set_prog("server-status", 0.0, "spook-prog-err"))
        self._bg(_fazer)
        return True

    def _atualizar_oracle_relay(self):
        """Queries /media and /relatorios on the Oracle Relay."""
        self._refrescar_status_relay()

        def _fazer():
            try:
                tok = None
                tf = Path.home() / ".pentestlink" / "token_sessao.txt"
                if tf.exists():
                    tok = tf.read_text().strip() or None
                url = f"{_hub_url()}/relatorios"
                req = urllib.request.Request(url)
                if tok:
                    req.add_header("Authorization", f"Bearer {tok}")
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                with urllib.request.urlopen(req, timeout=8, context=ctx) as r:
                    if r.status == 200:
                        data = json.loads(r.read().decode())
                        qtd = len(data.get("relatorios", []))
                        GLib.idle_add(lambda: self.relay_reports_label.set_text(f"{qtd} files"))
                        GLib.idle_add(lambda q=qtd: self._set_prog(
                            "server-report", 0.5 if q > 0 else 0.0, "spook-prog-warn"))
            except Exception:
                GLib.idle_add(lambda: self.relay_reports_label.set_text("—"))
                GLib.idle_add(lambda: self._set_prog("server-report", 0.0, "spook-prog-warn"))
                hub_router.mark_hub_unhealthy()

            try:
                tok = None
                tf = Path.home() / ".pentestlink" / "token_sessao.txt"
                if tf.exists():
                    tok = tf.read_text().strip() or None
                url = f"{_hub_url()}/media"
                req = urllib.request.Request(url)
                if tok:
                    req.add_header("Authorization", f"Bearer {tok}")
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                with urllib.request.urlopen(req, timeout=8, context=ctx) as r:
                    if r.status == 200:
                        data = json.loads(r.read().decode())
                        qtd = len(data.get("items", []))
                        GLib.idle_add(lambda: self.relay_media_label.set_text(f"{qtd} files"))
                        GLib.idle_add(lambda q=qtd: self._set_prog(
                            "server-media", 0.25 if q > 0 else 0.0, "spook-prog-ok"))
            except Exception:
                GLib.idle_add(lambda: self.relay_media_label.set_text("—"))
                GLib.idle_add(lambda: self._set_prog("server-media", 0.0, "spook-prog-ok"))
                hub_router.mark_hub_unhealthy()
        self._bg(_fazer)

    # ── SCANS ──

    def _pagina_scans(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        hdr = Gtk.Box(spacing=8)
        lbl = Gtk.Label(label="Local Scans", xalign=0)
        lbl.add_css_class("spook-title")
        lbl.set_hexpand(True)
        hdr.append(lbl)
        box.append(hdr)
        desc = Gtk.Label(label="Execute pentest commands directly on Arch.", xalign=0)
        desc.add_css_class("spook-note")
        box.append(desc)
        scan_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        last_secao = ""
        for perfil in PERFIS_SCAN:
            secao = perfil["secao"]
            if secao != last_secao:
                last_secao = secao
                sec_lbl = Gtk.Label(label=f"[ {secao} ]", xalign=0)
                sec_lbl.add_css_class("spook-scan-section")
                scan_list.append(sec_lbl)
            card_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            card_box.add_css_class("spook-scan-card")
            nome_lbl = Gtk.Label(label=perfil["nome"], xalign=0)
            nome_lbl.add_css_class("spook-ok")
            card_box.append(nome_lbl)
            desc_lbl = Gtk.Label(label=perfil["desc"], xalign=0, wrap=True)
            desc_lbl.add_css_class("spook-note")
            card_box.append(desc_lbl)
            cmd_lbl = Gtk.Label(label=perfil["cmd"], xalign=0)
            cmd_lbl.add_css_class("spook-note")
            card_box.append(cmd_lbl)
            evt = Gtk.GestureClick()
            evt.connect("pressed", lambda _c, _n, _x, _y, __p=perfil: self._abrir_scan_dialog(__p))
            card_box.add_controller(evt)
            scan_list.append(card_box)
        box.append(scan_list)
        sep = Gtk.Separator()
        box.append(sep)
        out_lbl = Gtk.Label(label="OUTPUT", xalign=0)
        out_lbl.add_css_class("spook-card-title")
        box.append(out_lbl)
        self.scan_output_label.set_text("Select a scan above.")
        box.append(self.scan_output_label)
        return self._scroll(box)

    def _abrir_scan_dialog(self, perfil):
        win = Gtk.Window(title=perfil["nome"], transient_for=self.janela, modal=True)
        win.set_default_size(500, 300)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        vbox.add_css_class("spook-root")
        vbox.append(Gtk.Label(label=perfil["desc"], xalign=0, wrap=True))
        cmd_preview = Gtk.Label(label=perfil["cmd"], xalign=0)
        cmd_preview.add_css_class("spook-note")
        vbox.append(cmd_preview)
        target_entry = None
        ports_entry = None
        if perfil.get("alvo"):
            target_entry = Gtk.Entry()
            target_entry.add_css_class("spook-input")
            target_entry.set_placeholder_text("Target (IP/domain/URL)")
            vbox.append(target_entry)
        if perfil.get("portas"):
            ports_entry = Gtk.Entry()
            ports_entry.add_css_class("spook-input")
            ports_entry.set_placeholder_text("Ports (e.g. 22,80,443)")
            vbox.append(ports_entry)
        row = Gtk.Box(spacing=8)
        run_btn = self._btn_icone("\ue037", "EXECUTE")
        run_btn.add_css_class("spook-ok-btn")
        cancel_btn = self._btn_icone("\ue5cd", "CANCEL")
        cancel_btn.add_css_class("spook-btn")

        def do_run():
            alvo = target_entry.get_text().strip() if target_entry else ""
            portas = ports_entry.get_text().strip() if ports_entry else ""
            cmd = perfil["cmd"]
            if "{alvo}" in cmd:
                cmd = cmd.replace("{alvo}", alvo)
            elif alvo:
                cmd += f" {alvo}"
            if "{portas}" in cmd:
                cmd = cmd.replace("{portas}", portas)
            elif portas:
                cmd += f" -p {portas}"
            win.close()
            self.scan_output_label.set_text(f"> {cmd}\nRunning...")
            self._bg(lambda: self._exec_scan(cmd))

        run_btn.connect("clicked", lambda _: do_run())
        cancel_btn.connect("clicked", lambda _: win.close())
        row.append(run_btn)
        row.append(cancel_btn)
        vbox.append(row)
        win.set_child(vbox)
        win.present()

    def _exec_scan(self, cmd):
        resultado = executar_output(cmd, timeout=120)
        GLib.idle_add(lambda: self.scan_output_label.set_text(f"$ {cmd}\n\n{resultado}"))

    # ── COMMANDS ──

    def _pagina_commands(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        lb = Gtk.Label(label="Commands", xalign=0)
        lb.add_css_class("spook-title")
        box.append(lb)
        lb = Gtk.Label(label="Execute system commands on Arch.", xalign=0)
        lb.add_css_class("spook-note")
        box.append(lb)

        media_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        media_card.add_css_class("spook-card")
        lb = Gtk.Label(label="MEDIA PLAYER", xalign=0)
        lb.add_css_class("spook-card-title")
        media_card.append(lb)
        media_row = Gtk.Box(spacing=6)
        for label, glyph, cmd in MEDIA_COMMANDS:
            btn = self._btn_icone(glyph, label)
            btn.add_css_class("spook-btn")
            btn.connect("clicked", lambda _, c=cmd: executar(c))
            media_row.append(btn)
        media_card.append(media_row)
        box.append(media_card)

        net_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        net_card.add_css_class("spook-card")
        lb = Gtk.Label(label="NETWORK INFO", xalign=0)
        lb.add_css_class("spook-card-title")
        net_card.append(lb)
        net_grid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for label, glyph, cmd in NETWORK_COMMANDS:
            row = Gtk.Box(spacing=6)
            btn = self._btn_icone(glyph, label, horizontal=True)
            btn.add_css_class("spook-btn")
            btn.set_size_request(140, -1)

            def make_net_cb(c=cmd, l=label):
                def cb(_):
                    r = executar_output(c, timeout=15)
                    self._show_output_dialog(l, r)
                return cb

            btn.connect("clicked", make_net_cb())
            row.append(btn)
            net_grid.append(row)
        net_card.append(net_grid)
        box.append(net_card)

        sys_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sys_card.add_css_class("spook-card")
        lb = Gtk.Label(label="SYSTEM", xalign=0)
        lb.add_css_class("spook-card-title")
        sys_card.append(lb)
        sys_grid = Gtk.Box(spacing=8)
        for label, glyph, cmd, danger in SYSTEM_COMMANDS:
            btn = self._btn_icone(glyph, label, texto_css="spook-btn-text-sm")
            btn.add_css_class("spook-cmd-card")
            btn.set_hexpand(True)

            def make_sys_cb(c=cmd, l=label, d=danger):
                def cb(_):
                    if d:
                        self._ask_confirm(l, f"Execute {l}?", lambda: (executar(c), self.cmd_output_label.set_text(f"> {l} sent")))
                    else:
                        executar(c)
                        self.cmd_output_label.set_text(f"> {l} sent")
                return cb

            btn.connect("clicked", make_sys_cb())
            sys_grid.append(btn)
        sys_card.append(sys_grid)
        box.append(sys_card)

        self.cmd_output_label.set_text("")
        box.append(self.cmd_output_label)
        return self._scroll(box)

    # ── HUB (Chat / Tasks / AI) ──

    def _pagina_hub(self):
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        tab_bar = Gtk.Box(spacing=8)
        self.hub_sub_tabs = {}
        self.hub_pages = Gtk.Stack()
        self.hub_pages.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        pages = [
            ("chat", "CHAT", "chat"),
            ("galeria", "GALLERY", "media"),
        ]
        for key, label, icon_name in pages:
            btn = Gtk.Button()
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            img = self._icone_svg(icon_name, 16)
            box.append(img)
            lbl = Gtk.Label(label=label)
            box.append(lbl)
            btn.set_child(box)
            btn.add_css_class("spook-tab" if key != "chat" else "spook-tab-on")
            self.hub_sub_tabs[key] = btn
            tab_bar.append(btn)

        self.hub_pages.add_named(self._hub_chat_page(), "chat")
        self.hub_pages.add_named(self._hub_galeria_page(), "galeria")

        def switch_tab(key):
            def cb(_):
                for k, b in self.hub_sub_tabs.items():
                    b.remove_css_class("spook-tab-on")
                    b.add_css_class("spook-tab" if k != key else "spook-tab-on")
                self.hub_pages.set_visible_child_name(key)
            return cb

        for key in pages:
            self.hub_sub_tabs[key[0]].connect("clicked", switch_tab(key[0]))

        vbox.append(tab_bar)
        vbox.append(self.hub_pages)
        return vbox

    def _hub_chat_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_hexpand(True)
        box.set_margin_start(16)
        box.set_margin_end(16)
        hdr = Gtk.Box(spacing=8)
        hdr.set_margin_top(4)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        col.set_hexpand(True)
        titulo = Gtk.Label(label="CHAT", xalign=0)
        titulo.add_css_class("spook-section-title")
        col.append(titulo)
        sub = Gtk.Label(label="Arch + Poco", xalign=0)
        sub.add_css_class("spook-note")
        col.append(sub)
        hdr.append(col)
        hdr.append(self.chat_status_label)
        # Tela de tablet centralizada: o chat inteiro (header+msgs+input) vive
        # dentro desta moldura com borda neon; fora dela fica o fundo do app.
        device = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        device.add_css_class("spook-device")
        device.set_hexpand(True)
        device.set_vexpand(True)
        device.append(hdr)
        centro = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        centro.set_hexpand(True)
        centro.set_vexpand(True)
        esp1 = Gtk.Box(); esp1.set_hexpand(True)
        esp2 = Gtk.Box(); esp2.set_hexpand(True)
        centro.append(esp1); centro.append(device); centro.append(esp2)
        box.append(centro)
        if not PANEL_MODE:
            # Moldura responsiva: 600px no maximo, encolhe junto quando a
            # janela divide a tela (senão o minimo de 600 estoura o tile).
            def _ajusta_device_hub(_dev=device):
                # GTK4 nao tem sinal size-allocate: polling da largura alocada.
                try:
                    w = centro.get_allocated_width()
                except Exception:
                    return True
                if w > 0:
                    alvo = min(600, max(260, w - 32))
                    if getattr(_dev, "_largura_alvo", None) != alvo:
                        _dev._largura_alvo = alvo
                        _dev.set_size_request(alvo, -1)
                return True
            GLib.timeout_add(500, _ajusta_device_hub)
        chat_scroll = Gtk.ScrolledWindow()
        chat_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        chat_scroll.set_vexpand(True)
        chat_scroll.set_hexpand(True)
        chat_scroll.set_child(self.chat_box)
        device.append(chat_scroll)
        self.chat_scroll = chat_scroll
        input_row = Gtk.Box(spacing=4)
        self.chat_entry = Gtk.Entry()
        self.chat_entry.add_css_class("spook-input")
        self.chat_entry.set_hexpand(True)
        self.chat_entry.set_placeholder_text("Message...")
        self.chat_entry.connect("activate", lambda e: self._enviar_chat(e))
        file_btn = Gtk.Button(label="\ue226")
        file_btn.add_css_class("spook-btn")
        file_btn.add_css_class("spook-msi-btn")
        file_btn.add_css_class("spook-msi-attach")
        self._tint_button(file_btn, "spook-msi-attach")
        file_btn.set_tooltip_text("Attach file")
        file_btn.connect("clicked", lambda *_: self._escolher_arquivo(self._upload_chat))
        send_btn = Gtk.Button(label="\ue163")
        send_btn.add_css_class("spook-btn")
        send_btn.add_css_class("spook-msi-btn")
        send_btn.add_css_class("spook-msi-send")
        self._tint_button(send_btn, "spook-msi-send")
        send_btn.set_tooltip_text("Send")
        send_btn.connect("clicked", lambda *_: self._enviar_chat(self.chat_entry))
        input_row.append(file_btn)
        input_row.append(self.chat_entry)
        input_row.append(send_btn)
        device.append(input_row)
        return box

    def _hub_galeria_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.galeria_items = []
        self.galeria_filtro = "all"
        self.galeria_filter_btns = {}
        hdr = Gtk.Box(spacing=8)
        lb = Gtk.Label(label="GALLERY", xalign=0)
        lb.add_css_class("spook-card-title")
        hdr.append(lb)
        self.galeria_count_label = Gtk.Label(label="0", xalign=0)
        self.galeria_count_label.add_css_class("spook-gal-badge")
        self.galeria_count_label.add_css_class("spook-gal-badge-all")
        hdr.append(self.galeria_count_label)
        refresh_btn = self._btn_icone("\ue5d5", "REFRESH")
        refresh_btn.add_css_class("spook-btn")
        refresh_btn.connect("clicked", lambda *_: self._carregar_galeria())
        hdr.append(refresh_btn)
        box.append(hdr)

        filtros = [
            ("all", "ALL"), ("image", "IMG"), ("video", "VIDEO"),
            ("audio", "AUDIO"), ("file", "FILE"),
        ]
        filtro_row = Gtk.Box(spacing=6)
        for chave, rotulo in filtros:
            b = Gtk.Button(label=rotulo)
            b.add_css_class("spook-gal-filter")
            b.add_css_class(f"spook-gal-filter-{chave}")
            b.connect("clicked", lambda _b, c=chave: self._filtrar_galeria(c))
            self.galeria_filter_btns[chave] = b
            filtro_row.append(b)
        box.append(filtro_row)
        self._atualizar_botoes_filtro()

        self.galeria_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        galeria_scroll = Gtk.ScrolledWindow()
        galeria_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        galeria_scroll.set_vexpand(True)
        galeria_scroll.set_child(self.galeria_box)
        box.append(galeria_scroll)

        self._carregar_galeria()
        return box

    def _carregar_galeria(self):
        def _fazer():
            try:
                import urllib.request, json, ssl
                tok = None
                tf = Path.home() / ".pentestlink" / "token_sessao.txt"
                if tf.exists():
                    tok = tf.read_text().strip() or None
                url = f"{_hub_url()}/media"
                req = urllib.request.Request(url)
                if tok:
                    req.add_header("Authorization", f"Bearer {tok}")
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
                    if r.status == 200:
                        data = json.loads(r.read().decode())
                        items = data.get("items", [])
                        GLib.idle_add(lambda: self._popular_galeria(items))
                    else:
                        GLib.idle_add(lambda: self._popular_galeria([]))
            except Exception:
                hub_router.mark_hub_unhealthy()
                GLib.idle_add(lambda: self._popular_galeria([]))
        self._bg(_fazer)

    def _popular_galeria(self, items):
        self.galeria_items = items
        if hasattr(self, "galeria_count_label"):
            self.galeria_count_label.set_text(str(len(items)))
        self._render_galeria()

    def _filtrar_galeria(self, chave):
        self.galeria_filtro = chave
        self._atualizar_botoes_filtro()
        self._render_galeria()

    # =========================================================== IA PAGE
    def _criar_pagina_ia(self):
        """IA chat page with shared memory via relay (/ia namespace) - matches Android TelaChatIa.kt."""
        caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        caixa.add_css_class("spook-root")
        caixa.set_margin_start(16)
        caixa.set_margin_end(16)
        caixa.set_margin_top(16)
        caixa.set_margin_bottom(16)
        caixa.set_hexpand(True)

        # Header with title, connection status, and Clear button
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header.set_valign(Gtk.Align.CENTER)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_box.set_hexpand(True)

        titulo = Gtk.Label(label="SPOOK AI", xalign=0)
        titulo.add_css_class("ia-title")
        title_box.append(titulo)

        self.ia_status_label = Gtk.Label(label="notebook offline", xalign=0)
        self.ia_status_label.add_css_class("ia-status-offline")
        title_box.append(self.ia_status_label)

        header.append(title_box)

        # Clear button
        self.ia_clear_btn = self._btn_icone("\ue872", "CLEAR")
        self.ia_clear_btn.add_css_class("ia-clear-btn")
        self.ia_clear_btn.set_sensitive(False)
        self.ia_clear_btn.connect("clicked", lambda *_: self._ia_limpar())
        header.append(self.ia_clear_btn)

        # Tela de tablet centralizada (mesma moldura do chat entre dispositivos).
        device = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        device.add_css_class("spook-device")
        device.set_hexpand(True)
        device.set_vexpand(True)
        device.append(header)
        centro = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        centro.set_hexpand(True)
        centro.set_vexpand(True)
        esp1 = Gtk.Box(); esp1.set_hexpand(True)
        esp2 = Gtk.Box(); esp2.set_hexpand(True)
        centro.append(esp1); centro.append(device); centro.append(esp2)
        caixa.append(centro)
        if not PANEL_MODE:
            # Moldura responsiva: 600px no maximo, encolhe junto quando a
            # janela divide a tela (senão o minimo de 600 estoura o tile).
            def _ajusta_device_ia(_dev=device):
                # GTK4 nao tem sinal size-allocate: polling da largura alocada.
                try:
                    w = centro.get_allocated_width()
                except Exception:
                    return True
                if w > 0:
                    alvo = min(600, max(260, w - 32))
                    if getattr(_dev, "_largura_alvo", None) != alvo:
                        _dev._largura_alvo = alvo
                        _dev.set_size_request(alvo, -1)
                return True
            GLib.timeout_add(500, _ajusta_device_ia)

        # Chat area (ScrolledWindow with vertical Box for messages)
        self.ia_scrolled = Gtk.ScrolledWindow()
        self.ia_scrolled.set_vexpand(True)
        self.ia_scrolled.set_hexpand(True)
        self.ia_scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.ia_chat_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.ia_chat_box.set_hexpand(True)
        self.ia_chat_box.set_margin_top(8)
        self.ia_chat_box.set_margin_bottom(8)
        self.ia_scrolled.set_child(self.ia_chat_box)
        device.append(self.ia_scrolled)

        # Thinking indicator (initially hidden)
        self.ia_thinking_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.ia_thinking_box.set_visible(False)
        thinking_lbl = Gtk.Label(label="SPOOK is thinking...")
        thinking_lbl.add_css_class("ia-thinking")
        self.ia_thinking_box.append(thinking_lbl)
        device.append(self.ia_thinking_box)

        # Input area
        input_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        input_box.add_css_class("ia-input-box")
        self.ia_entry = Gtk.Entry()
        self.ia_entry.set_hexpand(True)
        self.ia_entry.set_placeholder_text("Ask SPOOK...")
        self.ia_entry.add_css_class("ia-input")
        self.ia_entry.connect("activate", lambda *_: self._ia_enviar())
        input_box.append(self.ia_entry)

        self.ia_send_btn = Gtk.Button()
        self.ia_send_btn.add_css_class("spook-btn")
        self.ia_send_btn.add_css_class("spook-accent")
        self.ia_send_btn.add_css_class("ia-send-btn")
        self.ia_send_btn.set_child(self._icone_msi("\ue163", "fin-ico-send"))
        self.ia_send_btn.connect("clicked", lambda *_: self._ia_enviar())
        input_box.append(self.ia_send_btn)

        device.append(input_box)

        # Initialize message list and loading state
        self.ia_mensagens = []  # list of dicts: {"texto": str, "usuario": bool}
        self.ia_carregando = False
        self._ia_render_mensagens()

        return caixa

    def _ia_limpar(self):
        """Clear all messages."""
        self.ia_mensagens.clear()
        self._ia_render_mensagens()
        self.ia_clear_btn.set_sensitive(False)

    def _ia_enviar(self):
        texto = (self.ia_entry.get_text() or "").strip()
        if not texto or self.ia_carregando:
            return
        # Add user message
        self.ia_mensagens.append({"texto": texto, "usuario": True})
        self.ia_entry.set_text("")
        self._ia_render_mensagens()
        self.ia_clear_btn.set_sensitive(True)
        self.ia_carregando = True
        self.ia_send_btn.set_sensitive(False)
        self.ia_entry.set_sensitive(False)
        self.ia_thinking_box.set_visible(True)
        self._ia_scroll_fim()

        if hasattr(self, "sio") and getattr(self.sio, "connected", False):
            print(f"[OVERLAY] Sending chat_ia_perguntar: {texto}", flush=True)
            self.sio.emit("chat_ia_perguntar", {
                "pergunta": texto,
                "sessao_id": self.ia_sessao_id,
                "usuario": "arch"
            }, namespace="/ia")
            print(f"[OVERLAY] Event sent, sio.connected={self.sio.connected}", flush=True)
            # Check namespace connection
            if hasattr(self.sio, 'namespaces') and '/ia' in self.sio.namespaces:
                ns = self.sio.namespaces['/ia']
                print(f"[OVERLAY] /ia namespace connected: {getattr(ns, 'connected', 'unknown')}", flush=True)
        else:
            self._ia_on_resposta({"ok": False, "resposta": "Socket not connected", "motor": ""})

    def _ia_render_mensagens(self):
        """Re-render all messages as cards (like LazyColumn in Android)."""
        # Clear existing children
        child = self.ia_chat_box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            self.ia_chat_box.remove(child)
            child = next_child

        if not self.ia_mensagens and not self.ia_carregando:
            vazio = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            vazio.set_halign(Gtk.Align.CENTER)
            vazio.set_margin_top(56)
            av_vazio = Gtk.Label(label="S")
            av_vazio.add_css_class("ia-avatar")
            av_vazio.add_css_class("ia-avatar-grande")
            av_vazio.add_css_class("ia-avatar-ia")
            av_vazio.add_css_class("ia-avatar-lbl")
            av_vazio.add_css_class("ia-avatar-lbl-ia")
            av_vazio.set_halign(Gtk.Align.CENTER)
            av_vazio.set_size_request(44, 44)
            av_vazio.set_xalign(0.5)
            av_vazio.set_yalign(0.5)
            lbl_tit_vazio = Gtk.Label(label="SPOOK IA")
            lbl_tit_vazio.add_css_class("ia-empty-title")
            lbl_hint_vazio = Gtk.Label(label="Mande uma pergunta para comecar.")
            lbl_hint_vazio.add_css_class("ia-empty-hint")
            vazio.append(av_vazio)
            vazio.append(lbl_tit_vazio)
            vazio.append(lbl_hint_vazio)
            self.ia_chat_box.append(vazio)

        for idx, msg in enumerate(self.ia_mensagens):
            self._ia_adicionar_mensagem_card(msg["texto"], msg["usuario"], idx)

        # Add thinking indicator as a "message" if loading
        if self.ia_carregando:
            linha_think = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            linha_think.set_halign(Gtk.Align.START)
            linha_think.set_margin_end(110)
            av_think = Gtk.Label(label="S")
            av_think.add_css_class("ia-avatar")
            av_think.add_css_class("ia-avatar-ia")
            av_think.add_css_class("ia-avatar-lbl")
            av_think.add_css_class("ia-avatar-lbl-ia")
            av_think.set_valign(Gtk.Align.START)
            av_think.set_size_request(28, 28)
            av_think.set_xalign(0.5)
            av_think.set_yalign(0.5)
            thinking_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            thinking_box.add_css_class("ia-msg-card")
            thinking_box.set_hexpand(True)
            thinking_lbl = Gtk.Label(label="SPOOK is thinking...")
            thinking_lbl.add_css_class("ia-thinking")
            thinking_box.append(thinking_lbl)
            linha_think.append(av_think)
            linha_think.append(thinking_box)
            self.ia_chat_box.append(linha_think)

    def _ia_adicionar_mensagem_card(self, texto, usuario, idx):
        """Add a single message as a card with header (YOU/SPOOK), copy/delete actions, and text."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("ia-msg-card")
        card.set_hexpand(True)
        if usuario:
            card.add_css_class("ia-msg-card-user")

        avatar = Gtk.Label(label="Y" if usuario else "S")
        avatar.add_css_class("ia-avatar")
        avatar.add_css_class("ia-avatar-lbl")
        avatar.add_css_class("ia-avatar-user" if usuario else "ia-avatar-ia")
        avatar.add_css_class("ia-avatar-lbl-user" if usuario else "ia-avatar-lbl-ia")
        avatar.set_valign(Gtk.Align.START)
        avatar.set_size_request(28, 28)
        avatar.set_xalign(0.5)
        avatar.set_yalign(0.5)

        linha = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        linha.set_halign(Gtk.Align.END if usuario else Gtk.Align.START)
        if usuario:
            linha.set_margin_start(110)
        else:
            linha.set_margin_end(110)

        # Header row: label (YOU/SPOOK) + actions (copy, delete)
        header_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        header_row.set_hexpand(True)

        lbl_header = Gtk.Label(label="YOU" if usuario else "SPOOK", xalign=0)
        lbl_header.add_css_class("ia-msg-header")
        lbl_header.add_css_class("ia-msg-header-user" if usuario else "ia-msg-header-ia")
        header_row.append(lbl_header)

        # Spacer to push actions to the right
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header_row.append(spacer)

        # Copy button
        copy_btn = Gtk.Button()
        copy_btn.add_css_class("ia-msg-action-btn")
        copy_btn.set_child(self._icone_msi("\ue14d", "fin-ico"))  # content_copy
        copy_btn.set_tooltip_text("Copy")
        copy_btn.connect("clicked", lambda _, t=texto: self._copiar_clipboard(t))
        header_row.append(copy_btn)

        # Delete button
        del_btn = Gtk.Button()
        del_btn.add_css_class("ia-msg-action-btn")
        del_btn.add_css_class("ia-msg-action-btn-del")
        del_btn.set_child(self._icone_msi("\ue872", "fin-ico-del"))  # delete
        del_btn.set_tooltip_text("Delete")
        del_btn.connect("clicked", lambda _, i=idx: self._ia_apagar_mensagem(i))
        header_row.append(del_btn)

        card.append(header_row)

        # Message text
        lbl_text = Gtk.Label(label=texto, xalign=0, wrap=True)
        lbl_text.add_css_class("ia-msg-text")
        lbl_text.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl_text.set_max_width_chars(72)
        lbl_text.set_selectable(True)
        card.append(lbl_text)

        if usuario:
            linha.append(card)
            linha.append(avatar)
        else:
            linha.append(avatar)
            linha.append(card)
        self.ia_chat_box.append(linha)

    def _ia_apagar_mensagem(self, idx):
        """Delete a message by index."""
        if 0 <= idx < len(self.ia_mensagens):
            self.ia_mensagens.pop(idx)
            self._ia_render_mensagens()
            if not self.ia_mensagens:
                self.ia_clear_btn.set_sensitive(False)

    def _copiar_clipboard(self, texto):
        """Copy text to clipboard."""
        try:
            clipboard = self.get_clipboard()
            clipboard.set_text(texto)
        except Exception:
            pass

    def _ia_scroll_fim(self):
        """Auto-scroll to bottom."""
        def _scroll():
            adj = self.ia_scrolled.get_vadjustment()
            if adj:
                adj.set_value(adj.get_upper())
        GLib.idle_add(_scroll)

    def _ia_on_resposta(self, dados):
        """Handler para chat_ia_resposta no namespace /ia."""
        self.ia_carregando = False
        self.ia_send_btn.set_sensitive(True)
        self.ia_entry.set_sensitive(True)
        self.ia_thinking_box.set_visible(False)

        ok = (dados or {}).get("ok", False)
        resposta = (dados or {}).get("resposta", "")
        motor = (dados or {}).get("motor", "")

        if ok:
            # Append motor info if available
            if motor:
                resposta = f"{resposta}  [{motor}]"
            self.ia_mensagens.append({"texto": resposta, "usuario": False})
        else:
            self.ia_mensagens.append({"texto": f"⚠ {resposta}", "usuario": False})

        self._ia_render_mensagens()
        self.ia_clear_btn.set_sensitive(True)
        self._ia_scroll_fim()

    def _ia_atualizar_status_conexao(self, online):
        """Update IA header connection status."""
        if not hasattr(self, "ia_status_label") or not self.ia_status_label:
            return
        if online:
            self.ia_status_label.set_text("notebook conectado")
            self.ia_status_label.remove_css_class("ia-status-offline")
            self.ia_status_label.add_css_class("ia-status-online")
        else:
            self.ia_status_label.set_text("notebook offline")
            self.ia_status_label.remove_css_class("ia-status-online")
            self.ia_status_label.add_css_class("ia-status-offline")

    def _atualizar_botoes_filtro(self):
        for chave, btn in getattr(self, "galeria_filter_btns", {}).items():
            cls = f"spook-gal-filter-{chave}-on"
            if chave == getattr(self, "galeria_filtro", "all"):
                btn.add_css_class(cls)
            else:
                btn.remove_css_class(cls)

    def _render_galeria(self):
        self._clear(self.galeria_box)
        items = getattr(self, "galeria_items", [])
        filtro = getattr(self, "galeria_filtro", "all")
        _icone = {"image": "\ue3f4", "video": "\ue04d", "audio": "\ue04f", "file": "\ue8e7"}
        _rotulo = {"image": "IMG", "video": "VIDEO", "audio": "AUDIO", "file": "FILE"}
        visiveis = 0
        for item in items:
            nome = item.get("name", "")
            bytes_ = item.get("bytes", 0)
            ext = nome.rsplit(".", 1)[-1].lower() if "." in nome else ""
            tipo = "file"
            if ext in ("png","jpg","jpeg","webp","gif","bmp","heic","heif","avif"):
                tipo = "image"
            elif ext in ("mp4","webm","mkv","mov","m4v"):
                tipo = "video"
            elif ext in ("mp3","m4a","ogg","wav","aac","opus"):
                tipo = "audio"
            if filtro != "all" and tipo != filtro:
                continue
            visiveis += 1
            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            card.add_css_class("spook-card")
            card.add_css_class(f"spook-gal-{tipo}")
            card.set_margin_top(4)
            card.set_margin_bottom(4)
            ic = Gtk.Label(label=_icone[tipo])
            ic.add_css_class("spook-msi-btn")
            ic.add_css_class(f"spook-gal-ico-{tipo}")
            card.append(ic)
            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            info.set_hexpand(True)
            lbl_nome = Gtk.Label(label=nome, xalign=0)
            lbl_nome.add_css_class("spook-msg-txt")
            lbl_nome.set_ellipsize(Pango.EllipsizeMode.END)
            info.append(lbl_nome)
            meta = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            badge = Gtk.Label(label=_rotulo[tipo], xalign=0)
            badge.add_css_class("spook-gal-badge")
            badge.add_css_class(f"spook-gal-badge-{tipo}")
            meta.append(badge)
            lbl_sz = Gtk.Label(label=_fmt_bytes(bytes_), xalign=0)
            lbl_sz.add_css_class("spook-note")
            meta.append(lbl_sz)
            info.append(meta)
            card.append(info)
            btn = self._btn_icone("\ue89e", "")
            btn.add_css_class("spook-btn")
            btn.add_css_class("spook-msi-btn")
            btn.connect("clicked", lambda _, n=nome, t=tipo: self._abrir_galeria_item(n, t))
            card.append(btn)
            self.galeria_box.append(card)
        if visiveis == 0:
            lbl = Gtk.Label(
                label="No files in the gallery" if not items else "No files in this category",
                xalign=0,
            )
            lbl.add_css_class("spook-note")
            self.galeria_box.append(lbl)

    def _abrir_galeria_item(self, nome, tipo):
        def _fazer():
            path = self._baixar_midia_http(nome) or hub_store.baixar_midia(nome)
            if path:
                executar(["gio", "open", path])
        self._bg(_fazer)

    def _hub_ai_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        hdr = Gtk.Box(spacing=8)
        lb = Gtk.Label(label="SPOOK AI", xalign=0)
        lb.add_css_class("spook-card-title")
        hdr.append(lb)
        clear_btn = self._btn_icone("\ue872", "CLEAR")
        clear_btn.add_css_class("spook-err-btn")
        clear_btn.connect("clicked", lambda *_: (self._clear(self.ai_chat_box), setattr(self, 'ai_messages', [])))
        hdr.append(clear_btn)
        box.append(hdr)
        self.ai_messages = []
        ai_scroll = Gtk.ScrolledWindow()
        ai_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        ai_scroll.set_vexpand(True)
        ai_scroll.set_child(self.ai_chat_box)
        box.append(ai_scroll)
        input_row = Gtk.Box(spacing=4)
        self.ai_entry = Gtk.Entry()
        self.ai_entry.add_css_class("spook-input")
        self.ai_entry.set_hexpand(True)
        self.ai_entry.set_placeholder_text("Ask SPOOK...")
        self.ai_entry.connect("activate", lambda e: self._enviar_ai(e))
        send_btn = self._btn_icone("\ue163", "SEND")
        send_btn.add_css_class("spook-accent")
        send_btn.connect("clicked", lambda *_: self._enviar_ai(self.ai_entry))
        input_row.append(self.ai_entry)
        input_row.append(send_btn)
        box.append(input_row)
        return box

    def _enviar_chat(self, entry):
        texto = entry.get_text().strip()
        if not texto:
            return
        entry.set_text("")
        # Otimista: mostra ja (o eco do relay deduplica pelo mesmo id). Sem
        # isso, qualquer perda do eco (failover/desconexao) fazia a propria
        # mensagem sumir do chat do Arch ate o proximo chat_listar.
        mid = str(uuid.uuid4())
        self._chat_msgs[mid] = {
            "id": mid, "ts": int(time.time() * 1000), "from": "arch",
            "tipo": "texto", "texto": texto, "arquivo": "",
        }
        self._refresh_chat(force_scroll=True)
        payload = {"id": mid, "texto": texto, "from": "arch"}
        try:
            conectado = bool(self.sio and self.sio.connected)
        except Exception:
            conectado = False
        if self._socket_online and conectado:
            try:
                self.sio.emit("chat_enviar", payload)
                return
            except Exception:
                pass  # caiu no meio do envio: fila abaixo reenvia no reconnect
        if not self._socket_online and not conectado:
            self._bg(lambda: (hub_store.enviar_texto_id(texto, origem="arch", msg_id=mid), self._refresh_chat()))
            return
        # Socket morto no meio do envio: fila p/ flush no on_connect (o relay
        # deduplica por id se o emit tiver chegado antes da queda).
        fila = getattr(self, "_chat_fila_envio", None)
        if fila is None:
            fila = self._chat_fila_envio = []
        fila.append(payload)
        print(f"[OVERLAY] chat_enviar em fila (socket caiu): {mid}", flush=True)

    def _upload_chat(self, path):
        if getattr(self, "_enviando_arquivo", False):
            self._flash_chat("ENVIANDO... AGUARDE")
            return
        self._enviando_arquivo = True
        nome = path.rsplit("/", 1)[-1]
        GLib.idle_add(lambda: self._flash_chat(f"SENDING {nome}..."))

        mid = str(uuid.uuid4())

        def _env():
            ok = False
            try:
                if self._socket_online:
                    self._upload_relay(path, nome, mid)
                    # Otimista pos-upload: o relay emite chat_nova, mas se o
                    # eco se perder (failover) a bolha some igual ao texto.
                    self._chat_msgs[mid] = {
                        "id": mid, "ts": int(time.time() * 1000), "from": "arch",
                        "tipo": "arquivo", "texto": "",
                        "arquivo": f"media/{nome.replace(' ', '_')}",
                    }
                else:
                    msg_local = hub_store.enviar_arquivo(path, tipo="arquivo", msg_id=mid)
                    if msg_local.get("id"):
                        self._chat_msgs[msg_local["id"]] = msg_local
                ok = True
            except Exception:
                ok = False
            finally:
                self._enviando_arquivo = False
                GLib.idle_add(lambda: (
                    self._flash_chat(f"FILE SENT ✓ {nome}") if ok else self._flash_chat(f"FILE FAILED {nome}"),
                    self._refresh_chat(force_scroll=True),
                    False,
                )[-1])

        self._bg(_env)

    def _upload_relay(self, path, nome, msg_id=None):
        token = None
        try:
            arquivo_token = Path.home() / ".pentestlink" / "token_sessao.txt"
            if arquivo_token.exists():
                token = arquivo_token.read_text().strip() or None
        except Exception:
            token = None
        boundary = uuid.uuid4().hex
        with open(path, "rb") as f:
            dados = f.read()
        corpo = b""
        corpo += f'--{boundary}\r\nContent-Disposition: form-data; name="id"\r\n\r\n{msg_id or str(uuid.uuid4())}\r\n'.encode()
        corpo += f'--{boundary}\r\nContent-Disposition: form-data; name="from"\r\n\r\narch\r\n'.encode()
        corpo += f'--{boundary}\r\nContent-Disposition: form-data; name="tipo"\r\n\r\narquivo\r\n'.encode()
        corpo += f'--{boundary}\r\nContent-Disposition: form-data; name="texto"\r\n\r\n\r\n'.encode()
        corpo += f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{nome}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
        corpo += dados
        corpo += f'\r\n--{boundary}--\r\n'.encode()
        ultima_falha = None
        for tentativa in range(2):
            req = urllib.request.Request(
                _hub_url() + "/upload",
                data=corpo,
                method="POST",
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "Authorization": f"Bearer {token}" if token else token or "",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    r.read()
                return
            except Exception as erro:
                ultima_falha = erro
                # Hub ativo caiu: marca a falha; a proxima volta ja tenta o reserva.
                if tentativa == 0:
                    hub_router.mark_hub_unhealthy()
        if ultima_falha:
            raise ultima_falha

    def _refresh_chat(self, fonte_espelho=None, force_scroll=False):
        # Reconciliar o cache vivo com o espelho local (fonte de verdade p/ msgs
        # que chegaram enquanto estava offline). Nao apaga o que o socket ja viu.
        if not self._socket_online:
            if fonte_espelho is None:
                fonte_espelho = hub_store.listar_mensagens()
            for m in fonte_espelho:
                if m.get("id") and m["id"] not in self._chat_msgs:
                    self._chat_msgs[m["id"]] = m
        ordem = sorted(self._chat_msgs.values(), key=lambda m: m.get("ts", 0))
        ids_pendentes = hub_store.pendentes_ids()
        self._chat_last_merge = "p:{}".format(len(ordem))
        GLib.idle_add(lambda: self._fill_chat(ordem, ids_pendentes, force_scroll))

    def _merge_chat_espelho(self):
        """Reconciliação periódica espelho -> cache vivo. Quando o socket do relay
        está online, o cache vivo É a fonte de verdade (chat_lista/chat_nova/chat_apagada)
        — reconciliação com o espelho local do Hub só roda offline, senão removeria
        msgs válidas que o relay mandou e o mirror local (morto) não possui."""
        if self._socket_online:
            return True
        try:
            ids_pend = hub_store.pendentes_ids()
            espelho = {m["id"]: m for m in hub_store.listar_mensagens() if m.get("id")}
            mudou = False
            agora = time.time()
            for mid, m in espelho.items():
                if mid not in self._chat_msgs:
                    self._chat_msgs[mid] = m
                    mudou = True
            for mid in list(self._chat_msgs.keys()):
                if mid in espelho:
                    continue
                if mid in ids_pend:
                    continue
                ts = (self._chat_msgs[mid].get("ts") or 0) / 1000
                if agora - ts < 30:
                    continue
                del self._chat_msgs[mid]
                mudou = True
            if mudou:
                fonte = sorted(self._chat_msgs.values(), key=lambda m: m.get("ts", 0))
                GLib.idle_add(lambda f=fonte: self._fill_chat(f, ids_pend))
        except Exception:
            pass
        return True

    @staticmethod
    def _tint_button(btn, classe):
        """GTK4: CSS `color` no nó do Button NÃO tinge o label interno (o tema
        o pinta). Aplica a classe também no child (Gtk.Label) — só assim as cores
        do app (copiar rosa / lixeira vermelha) aparecem de verdade."""
        child = btn.get_child()
        if child is not None:
            child.add_css_class(classe)

    def _rodape_msg(self, msg, pend=False):
        """Rodape da mensagem estilo Android: icones copiar/lixeira DENTRO da
        bolha, alinhados a direita. Ficam 16px longe da borda => nunca debaixo
        da scrollbar (o botao antigo ficava no fim da linha, sob o scrollbar,
        e o clique rolava a conversa em vez de apagar)."""
        texto = msg.get("texto", "")
        rodape = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        rodape.set_halign(Gtk.Align.END)
        if pend:
            p = Gtk.Label(label="\u23f3")
            p.add_css_class("spook-note")
            p.set_tooltip_text("sending...")
            rodape.append(p)
        if texto:
            copy_btn = Gtk.Button(label="\ue14d")
            copy_btn.add_css_class("spook-btn")
            copy_btn.add_css_class("spook-msi-btn")
            copy_btn.add_css_class("spook-msi-copy")
            self._tint_button(copy_btn, "spook-msi-copy")
            copy_btn.set_tooltip_text("Copy text")
            copy_btn.connect("clicked", lambda _, t=texto: self._copiar_texto(t) if t else None)
            rodape.append(copy_btn)
        del_btn = Gtk.Button(label="\ue92e")
        del_btn.add_css_class("spook-btn")
        del_btn.add_css_class("spook-msi-btn")
        del_btn.add_css_class("spook-msi-del")
        self._tint_button(del_btn, "spook-msi-del")
        del_btn.set_tooltip_text("Delete")
        del_btn.connect("clicked", lambda _, m=msg: self._bg(lambda: self._apagar_msg_thread(m)))
        rodape.append(del_btn)
        return rodape

    def _render_msg(self, msg, pend=False):
        """Roda fora da thread principal? NAO: chamado do idle. Monta o widget de 1 msg."""
        from_raw = (msg.get('from') or msg.get('autor') or '').lower()
        quem = 'POCO' if from_raw == 'android' else 'ARCH' if from_raw == 'arch' else (msg.get('from') or msg.get('autor') or '?').upper()
        texto = msg.get("texto", "")
        arq = msg.get("arquivo", "")
        ts = hora(msg.get("ts", 0))
        tipo = (msg.get("tipo") or "texto").lower()
        ext = (arq or "").rsplit(".", 1)[-1].lower() if arq else ""

        bolha = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        if quem == 'ARCH':
            bolha.add_css_class("spook-msg-arch")
            bolha.add_css_class("spook-bubble-r")
            bolha.add_css_class("spook-bubble-mine")
            bolha.set_halign(Gtk.Align.END)
            bolha.set_margin_start(110)
        elif quem == 'POCO':
            bolha.add_css_class("spook-msg-phone")
            bolha.add_css_class("spook-bubble-l")
            bolha.add_css_class("spook-bubble-theirs")
            bolha.set_halign(Gtk.Align.START)
            bolha.set_margin_end(110)
        else:
            bolha.add_css_class("spook-msg-arch")
            bolha.add_css_class("spook-bubble-l")
            bolha.add_css_class("spook-bubble-theirs")
            bolha.set_halign(Gtk.Align.START)
            bolha.set_margin_end(110)
        bolha.set_hexpand(False)
        cab = Gtk.Label(label=f"{quem} · {ts}", xalign=0)
        cab.add_css_class("spook-note")
        cab.add_css_class("spook-msg-h")
        if quem == 'ARCH':
            cab.add_css_class("spook-msg-h-arch")
        elif quem == 'POCO':
            cab.add_css_class("spook-msg-h-phone")
        else:
            cab.add_css_class("spook-msg-h-arch")
        bolha.append(cab)
        if texto:
            lab = Gtk.Label(label=texto, xalign=0, wrap=True)
            lab.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            lab.set_max_width_chars(72)
            lab.add_css_class("spook-msg-txt")
            bolha.append(lab)
        if arq:
            nome = arq.rsplit("/", 1)[-1]
            t_audio = tipo in ("audio", "audio_record", "sound")
            t_video = tipo in ("video", "video_record")
            t_imagem = tipo in ("image", "imagem", "foto", "photo", "picture", "imagens")
            if t_audio or t_video or ext in ("mp3", "m4a", "ogg", "opus", "wav", "aac", "webm", "mp4", "mkv", "mov"):
                sub = "audio" if t_audio else "video" if t_video else ("audio" if ext in ("mp3", "m4a", "ogg", "opus", "wav", "aac") else "video")
                bolha.append(self._player_midia(nome, sub))
            elif t_imagem or ext in ("png", "jpg", "jpeg", "gif", "webp", "bmp", "heic", "heif", "avif"):
                bolha.append(self._imagem_midia(nome))
            else:
                bolha.append(self._arquivo_previa(nome, ext))
        bolha.append(self._rodape_msg(msg, pend))
        return bolha

    _TEXTO_EXTS = {
        "txt", "md", "log", "json", "csv", "tsv", "xml", "yaml", "yml", "ini",
        "conf", "py", "sh", "js", "ts", "html", "css", "c", "cpp", "h", "java",
        "kt", "rs", "go", "sql", "toml", "env",
    }

    def _arquivo_previa(self, nome, ext):
        """Arquivo generico no chat: mostra o CONTEUDO quando da (texto, 1a
        pagina de PDF) em vez de so um botao para abrir fora."""
        caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        caixa.add_css_class("spook-card")
        carg = Gtk.Label(label="download...", xalign=0)
        carg.add_css_class("spook-note")
        caixa.append(carg)

        def _carregar():
            path = self._baixar_midia_http(nome) or hub_store.baixar_midia(nome)
            if not path:
                GLib.idle_add(lambda: carg.set_text("file unavailable"))
                return
            if ext in self._TEXTO_EXTS or ext == "":
                try:
                    texto = Path(path).read_text(errors="replace")
                    GLib.idle_add(lambda: self._monta_arquivo_texto(caixa, carg, path, texto))
                    return
                except Exception:
                    pass
            if ext == "pdf":
                try:
                    import fitz
                    with fitz.open(path) as doc:
                        pix = doc[0].get_pixmap(matrix=fitz.Matrix(1.1, 1.1))
                        png = pix.tobytes("png")
                    loader = GdkPixbuf.PixbufLoader()
                    loader.write(png)
                    loader.close()
                    pb = loader.get_pixbuf()
                    GLib.idle_add(lambda: self._monta_arquivo_pdf(caixa, carg, path, pb))
                    return
                except Exception:
                    pass
            GLib.idle_add(lambda: self._monta_arquivo_botao(caixa, carg, path, nome))

        self._bg(_carregar)
        return caixa

    def _monta_arquivo_texto(self, caixa, carg, path, texto):
        linhas = (texto or "").splitlines()[:14]
        corpo = "\n".join(linhas) or "(empty file)"
        if len(texto.splitlines()) > 14:
            corpo += "\n…"
        lbl = Gtk.Label(label=corpo, xalign=0)
        lbl.add_css_class("spook-msg-filetext")
        lbl.set_wrap(True)
        lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_selectable(True)
        caixa.remove(carg)
        caixa.append(lbl)
        abrir = Gtk.Button(label="\u2197 Open externally")
        abrir.add_css_class("spook-loc")
        abrir.connect("clicked", lambda *_a: executar(["gio", "open", path]))
        caixa.append(abrir)

    def _monta_arquivo_pdf(self, caixa, carg, path, pb):
        # Pagina em tamanho real estoura a bolha: reduz p/ 360px.
        if pb.get_width() > 360:
            pb = pb.scale_simple(360, max(1, int(360 * pb.get_height() / pb.get_width())), GdkPixbuf.InterpType.BILINEAR)
        img = Gtk.Picture.new_for_pixbuf(pb)
        img.set_can_shrink(True)
        img.set_content_fit(Gtk.ContentFit.CONTAIN)
        img.set_tooltip_text("Open PDF")
        evt = Gtk.GestureClick()
        evt.connect("pressed", lambda *_a: executar(["gio", "open", path]))
        img.add_controller(evt)
        img.set_cursor_from_name("pointer")
        caixa.remove(carg)
        caixa.append(img)
        abrir = Gtk.Button(label="\u2197 Open PDF")
        abrir.add_css_class("spook-loc")
        abrir.connect("clicked", lambda *_a: executar(["gio", "open", path]))
        caixa.append(abrir)

    def _monta_arquivo_botao(self, caixa, carg, path, nome):
        caixa.remove(carg)
        bot = Gtk.Button(label=f"\u2197 {nome}")
        bot.add_css_class("spook-btn")
        bot.add_css_class("spook-btn-text-sm")
        bot.connect("clicked", lambda *_a: executar(["gio", "open", path]))
        caixa.append(bot)

    def _player_midia(self, nome, tipo):
        caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        caixa.add_css_class("spook-card")
        carg = Gtk.Label(label="download...", xalign=0)
        carg.add_css_class("spook-note")
        caixa.append(carg)

        def _carregar():
            path = self._baixar_midia_http(nome) or hub_store.baixar_midia(nome)
            if not path:
                GLib.idle_add(lambda: (carg.set_text("media unavailable"), False)[0] if False else carg.set_text("media unavailable"))
                return
            GLib.idle_add(lambda: self._monta_player(caixa, path, tipo, carg, nome))

        self._bg(_carregar)
        return caixa

    def _monta_player(self, caixa, path, tipo, carg, nome):
        try:
            mfile = Gtk.MediaFile.new_for_filename(path)
            if tipo == "video":
                video = Gtk.Video()
                video.set_media_stream(mfile)
                video.set_hexpand(True)
                caixa.append(video)
            controles = Gtk.MediaControls()
            controles.set_media_stream(mfile)
            controles.set_hexpand(True)
            caixa.append(controles)
            abrir = Gtk.Button(label="\u2197 Open externally")
            abrir.add_css_class("spook-loc")
            abrir.connect("clicked", lambda *_a: executar(["gio", "open", path]))
            caixa.append(abrir)
            caixa.remove(carg)
        except Exception as e:
            carg.set_text(f"player: {e}")

    def _imagem_midia(self, nome):
        caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        caixa.add_css_class("spook-card")
        carg = Gtk.Label(label="download...", xalign=0)
        carg.add_css_class("spook-note")
        caixa.append(carg)

        def _abrir():
            path = self._baixar_midia_http(nome) or hub_store.baixar_midia(nome)
            if path:
                executar(["gio", "open", path])

        evt = Gtk.GestureClick()
        evt.connect("pressed", lambda *_a: self._bg(_abrir))
        caixa.add_controller(evt)
        caixa.set_tooltip_text("Open image")
        caixa.set_cursor_from_name("pointer")

        def _carregar():
            path = self._baixar_midia_http(nome) or hub_store.baixar_midia(nome)
            if not path:
                GLib.idle_add(lambda: carg.set_text("media unavailable"))
                return
            try:
                # Sem InterpType: este PyGObject nao aceita o 5o argumento e
                # TODA imagem caia no except ("image unavailable").
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 360, 360, True)
                # GtkPicture (GTK4): new_from_pixbuf e deprecado e o widget
                # pode nao pintar; Picture com content-fit contem na bolha.
                img = Gtk.Picture.new_for_pixbuf(pb)
                img.set_can_shrink(True)
                img.set_content_fit(Gtk.ContentFit.CONTAIN)

                def _mostrar():
                    if carg.get_parent() is caixa:
                        caixa.remove(carg)
                    caixa.append(img)
                    return False

                GLib.idle_add(_mostrar)
            except Exception:
                GLib.idle_add(lambda: carg.set_text("image unavailable"))

        self._bg(_carregar)
        return caixa

    def _nome_app(self, pacote):
        """com.spotify.music -> MUSIC (o pacote cru no popup fica feio)."""
        try:
            return str(pacote or "celular").split(".")[-1].upper()
        except Exception:
            return "PHONE"

    def _mostrar_notificacao(self, app, titulo, texto):
        """Popup da notificacao do celular, no mesmo visual do app Android."""
        try:
            popup = Gtk.Window()
            popup.set_title("SPOOK")
            popup.set_default_size(340, 118)
            popup.set_resizable(False)
            popup.add_css_class("spook")
            popup.set_transient_for(self.janela)
            popup.set_hide_on_close(True)

            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            box.add_css_class("spook-root")
            box.set_margin_top(14)
            box.set_margin_bottom(14)
            box.set_margin_start(16)
            box.set_margin_end(16)

            hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            icone = Gtk.Label(label="\ue7f4")          # sino dos Material Symbols
            icone.add_css_class("spook-msi")
            icone.add_css_class("spook-msi-btn")
            hdr.append(icone)

            lbl_app = Gtk.Label(label=self._nome_app(app), xalign=0)
            lbl_app.add_css_class("spook-card-title")
            lbl_app.set_hexpand(True)
            hdr.append(lbl_app)

            btn_fechar = Gtk.Button(label="\ue92e")
            btn_fechar.add_css_class("spook-btn")
            btn_fechar.add_css_class("spook-msi-btn")
            btn_fechar.add_css_class("spook-msi-del")
            btn_fechar.connect("clicked", lambda _: popup.close())
            hdr.append(btn_fechar)
            box.append(hdr)

            if titulo:
                lbl_tit = Gtk.Label(label=titulo, xalign=0, wrap=True)
                lbl_tit.add_css_class("spook-msg-txt")
                lbl_tit.set_max_width_chars(36)
                box.append(lbl_tit)

            if texto:
                lbl_txt = Gtk.Label(label=texto, xalign=0, wrap=True)
                lbl_txt.add_css_class("spook-note")
                lbl_txt.set_max_width_chars(36)
                box.append(lbl_txt)

            popup.set_child(box)
            popup.present()

            # canto superior direito, empilhando cada notificacao nova
            self._popups_abertos = [p for p in getattr(self, "_popups_abertos", []) if p.get_visible()]
            fila = len(self._popups_abertos)
            self._popups_abertos.append(popup)
            GLib.idle_add(self._posicionar_popup, popup, fila)
            GLib.timeout_add_seconds(8, lambda: (popup.close(), False)[1])
        except Exception as e:
            print(f"[OVERLAY] popup falhou: {e}", flush=True)

    def _posicionar_popup(self, popup, fila):
        try:
            display = self.janela.get_display()
            monitor = display.get_monitors().get_item(0)
            g = monitor.get_geometry()
            popup.set_position(Gtk.WindowPosition.NONE)
            popup.move(g.x + g.width - 372, g.y + 48 + fila * 132)
        except Exception:
            pass
        return False

    def _fill_chat(self, msgs, ids_pendentes=(), force_scroll=False):
        # evita redraw desnecessario (era isso q fazia a tela "mexer" e re-baixar midia)
        fp = "{}|{}".format(
            "|".join("{}:{}:{}".format(m.get("id", ""), m.get("ts", 0), (m.get("texto") or "")[:24]) for m in msgs[-60:]),
            "|".join(sorted(ids_pendentes)),
        )
        # Se force_scroll=True, sempre redesenha e scrolla (nova mensagem remota)
        if not force_scroll and fp == self._chat_last_draw:
            return
        self._chat_last_draw = fp
        self._clear(self.chat_box)
        for msg in msgs[-60:]:
            # Bolha filha direta da coluna vertical: so assim o halign
            # END/START encosta cada pessoa no seu lado da tela.
            self.chat_box.append(self._render_msg(msg, msg.get("id") in ids_pendentes))
        self._scroll_chat_fim(force=force_scroll or bool(ids_pendentes))

    def _scroll_chat_fim(self, force=False):
        s = getattr(self, "chat_scroll", None)
        if s is None:
            return
        v0 = s.get_vadjustment()
        if v0 is None:
            return
        # Decide AGORA, com a geometria ANTES da mensagem nova entrar. Se isso
        # for calculado no _aplicar (depois do relayout) o "perto do fim" ja'
        # virou falso para qualquer mensagem maior que 60 px -> o chat ficava
        # parado na mensagem velha.
        perto_do_fim = v0.get_value() >= v0.get_upper() - v0.get_page_size() - 60

        def _aplicar():
            v = s.get_vadjustment()
            if v is None:
                return False
            if force or perto_do_fim:
                v.set_value(v.get_upper())
            return False

        # A altura nova do conteudo so existe DEPOIS que o GTK realoca os
        # widgets. Setar o adjustment na mesma hora usava o "upper" antigo e
        # nao rolava nada (o chat do overlay ficava parado na mensagem velha).
        GLib.idle_add(_aplicar)
        GLib.timeout_add(60, _aplicar)
        GLib.timeout_add(250, _aplicar)
        if force:
            GLib.timeout_add(600, _aplicar)
            GLib.timeout_add(1200, _aplicar)

    def _copiar_texto(self, texto):
        disp = Gdk.Display.get_default()
        if disp is not None:
            try:
                disp.get_clipboard().set_text(texto)
                self._flash_chat("COPIED ✓")
                return
            except Exception:
                pass
        def _fallback():
            ok = False
            try:
                p = subprocess.run(["wl-copy"], input=texto.encode(), capture_output=True, timeout=5)
                ok = p.returncode == 0
            except Exception:
                pass
            GLib.idle_add(lambda: self._flash_chat("COPIED ✓" if ok else "COPY FAILED"))
        self._bg(_fallback)

    def _apagar_msg_thread(self, m):
        def _apagar():
            if self._socket_online:
                self.sio.emit("chat_apagar", {"id": m.get("id", "")})
                ok = True
            else:
                ok = hub_store.apagar_mensagem(m.get("id", ""))
            GLib.idle_add(lambda: (self._refresh_chat(), self._flash_chat("DELETE ✓" if ok else "DELETE FAILED"), False)[-1])
        self._bg(_apagar)

    def _init_socketio(self):
        try:
            import socketio
            token = None
            try:
                arquivo_token = Path.home() / ".pentestlink" / "token_sessao.txt"
                if arquivo_token.exists():
                    token = arquivo_token.read_text().strip() or None
            except Exception:
                token = None
            # Desabilita reconexao automatica: nos reconectamos manualmente via
            # hub_router.set_failover_callback() para apontar para o hub ativo.
            self.sio = socketio.Client(reconnection=False)
            auth = {"token": token, "device": "overlay"} if token else None

            def _conectar_socket():
                try:
                    # WebSocket first: polling sessions are dropped by the relay
                    # after ~93s (ping timeout), websocket stays up (verified).
                    self.sio.connect(_hub_url(), auth=auth, wait_timeout=10, namespaces=["/", "/ia"], transports=["websocket", "polling"])
                    self._socket_online = True
                    self._bg(self._puxar_lists)
                except Exception:
                    self._socket_online = False

            # Registra callback de failover: reconecta ao novo hub ativo
            def _on_failover(_is_reserve: bool):
                print(f"[OVERLAY] Failover callback: reconnecting to {_hub_url()}", flush=True)
                try:
                    if self.sio and self.sio.connected:
                        self.sio.disconnect()
                except Exception:
                    pass
                _conectar_socket()

            hub_router.set_failover_callback(_on_failover)

            # Os handlers TEM que existir ANTES do connect: o relay manda
            # `celular_presenca` (e o estado atual) no instante do handshake; o
            # evento chegava antes do registro e era descartado (PHONE OFF falso).
            @self.sio.on("chat_nova")
            def on_chat_nova(msg):
                if isinstance(msg, dict) and msg.get("id"):
                    self._chat_msgs[msg["id"]] = msg
                # Nova mensagem remota recebida: sempre rola pro fim (igual ao app Android)
                self._bg(lambda: self._refresh_chat(force_scroll=True))

            @self.sio.on("chat_lista")
            def on_chat_lista(d):
                msgs = (d or {}).get("mensagens", [])
                for m in msgs:
                    if isinstance(m, dict) and m.get("id"):
                        self._chat_msgs[m["id"]] = m
                self._bg(self._refresh_chat)

            @self.sio.on("chat_apagada")
            def on_chat_apagada(msg):
                if isinstance(msg, dict) and msg.get("id"):
                    self._chat_msgs.pop(msg["id"], None)
                self._bg(self._refresh_chat)

            @self.sio.on("task_lista")
            def on_task_lista(d):
                tasks = (d or {}).get("tasks", [])
                self._tasks_cache = {
                    t.get("id"): t for t in tasks
                    if isinstance(t, dict) and t.get("id")
                }
                _medir("task_lista", lambda: self.pad_mgr.aplicar_tarefas(list(self._tasks_cache.values())))

            @self.sio.on("task_nova")
            def on_task_nova(msg):
                if isinstance(msg, dict) and msg.get("id"):
                    self._tasks_cache[msg["id"]] = msg
                self.pad_mgr.aplicar_tarefas(list(self._tasks_cache.values()))

            @self.sio.on("task_atualizada")
            def on_task_atualizada(msg):
                if isinstance(msg, dict) and msg.get("id"):
                    self._tasks_cache[msg["id"]] = msg
                self.pad_mgr.aplicar_tarefas(list(self._tasks_cache.values()))

            @self.sio.on("task_apagada")
            def on_task_apagada(msg):
                if isinstance(msg, dict) and msg.get("id"):
                    self._tasks_cache.pop(msg["id"], None)
                self.pad_mgr.aplicar_tarefas(list(self._tasks_cache.values()))

            @self.sio.on("notificacao_nova")
            def on_notificacao_nova(dados):
                if isinstance(dados, dict):
                    app = dados.get("app", "celular")
                    titulo = dados.get("titulo", "")
                    texto = dados.get("texto", "")
                    print(f"[OVERLAY] notificacao_nova: {app} | {titulo} | {texto}", flush=True)
                    # Entrega somente ao centro nativo de notificações do ii.
                    try:
                        subprocess.Popen(
                            ["notify-send", "-a", "spook", "-u", "normal",
                             "-h", "string:x-canonical-private-synchronous:false",
                             self._nome_app(app), (titulo or "") + (
                                 "\n" + texto if texto else "")],
                            env=dict(os.environ),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        )
                    except Exception as e:
                        print(f"[OVERLAY] notify-send falhou: {e}", flush=True)

            @self.sio.on("celular_presenca")
            def on_celular_presenca(dados):
                self._presenca_celular = bool((dados or {}).get("online"))
                GLib.idle_add(self._aplicar_presenca)

            @self.sio.on("celular_presenca_resposta")
            def on_celular_presenca_resposta(dados):
                self._presenca_celular = bool((dados or {}).get("online"))
                GLib.idle_add(self._aplicar_presenca)

            # ── FINANCE: o relay responde `finance_lista`/`finance_atualizada`;
            #    sem estes handlers o PAD ficava vazio mesmo com socket ligado.
            def _aplicar_finance_cache():
                self.pad_mgr.aplicar_finance(list(self._finance_cache.values()))

            @self.sio.on("finance_lista")
            def on_finance_lista(d):
                print(f"finance_lista received: {len((d or {}).get('expenses',[]))} expenses", flush=True)
                exps = (d or {}).get("expenses", [])
                self._finance_cache = {
                    e.get("id"): e for e in exps
                    if isinstance(e, dict) and e.get("id")
                }
                _aplicar_finance_cache()

            @self.sio.on("finance_nova")
            def on_finance_nova(e):
                if isinstance(e, dict) and e.get("id"):
                    self._finance_cache[e["id"]] = e
                _aplicar_finance_cache()

            @self.sio.on("finance_atualizada")
            def on_finance_atualizada(e):
                if isinstance(e, dict) and e.get("id"):
                    self._finance_cache[e["id"]] = e
                _aplicar_finance_cache()

            @self.sio.on("finance_apagada")
            def on_finance_apagada(d):
                fid = (d or {}).get("id")
                if fid:
                    self._finance_cache.pop(fid, None)
                _aplicar_finance_cache()

            # ── PAD: socket = sync instantaneo entre celular e overlay ──
            def _medir(nome, fn):
                # Diagnostico: o handler roda na thread de leitura do socket.
                # Se demorar mais que o ping, a conexao cai (transport error).
                t0 = time.monotonic()
                try:
                    return fn()
                finally:
                    dt = time.monotonic() - t0
                    if dt > 2:
                        print(f"[OVERLAY] handler {nome} bloqueou {dt:.1f}s", flush=True)

            @self.sio.on("pad_lista")
            def on_pad_lista(d):
                _medir("pad_lista", lambda: self.pad_mgr.aplicar_lista((d or {}).get("notas", [])))

            @self.sio.on("pad_atualizada")
            def on_pad_atualizada(nota):
                if isinstance(nota, dict) and nota.get("id"):
                    _medir("pad_atualizada", lambda: self.pad_mgr.aplicar_remoto(nota))
                    GLib.idle_add(self.pad_mgr._pos_sync)

            @self.sio.on("pad_apagada")
            def on_pad_apagada(d):
                nid = (d or {}).get("id")
                if nid:
                    self.pad_mgr.marcar_removida(nid, (d or {}).get("removido_em", 0))

            # IA namespace handler (for _ia_enviar responses)
            @self.sio.on("chat_ia_resposta", namespace="/ia")
            def on_chat_ia_resposta(dados):
                print(f"[OVERLAY] Received chat_ia_resposta: {dados}", flush=True)
                GLib.idle_add(lambda: self._ia_on_resposta(dados))

            @self.sio.on("connect", namespace="/ia")
            def on_ia_connect():
                print(f"[OVERLAY] /ia namespace connected", flush=True)
                GLib.idle_add(lambda: self._ia_atualizar_status_conexao(True))

            @self.sio.on("disconnect", namespace="/ia")
            def on_ia_disconnect():
                print(f"[OVERLAY] /ia namespace disconnected", flush=True)
                GLib.idle_add(lambda: self._ia_atualizar_status_conexao(False))

            @self.sio.on("*", namespace="/ia")
            def on_ia_catch_all(event, data):
                if DEBUG_EVENTOS:
                    print(f"[OVERLAY] /ia catch-all: {event} = {str(data)[:200]}", flush=True)

            @self.sio.on("*")
            def on_catch_all(event, data):
                if DEBUG_EVENTOS:
                    print(f"[OVERLAY] default catch-all: {event} = {str(data)[:200]}", flush=True)

            @self.sio.on("connect")
            def on_connect():
                print("[OVERLAY] socket connected", flush=True)
                self._socket_online = True
                # Header and AI label reflect the real socket state (before,
                # the header stayed OFFLINE if presence was missed at handshake).
                GLib.idle_add(lambda: self._atualizar_status(self._presenca_celular))
                if hasattr(self, "ia_status_label") and self.ia_status_label:
                    GLib.idle_add(lambda: self._ia_atualizar_status_conexao(True))
                # Request current phone presence state (relay emits celular_presenca on connect,
                # but we also explicitly ask in case it was missed during handshake)
                try:
                    self.sio.emit("celular_presenca_pedir", {})
                except Exception:
                    pass
                self._bg(self._puxar_lists)
                # Reenvia texto que ficou na fila durante a queda do socket.
                fila = getattr(self, "_chat_fila_envio", None) or []
                self._chat_fila_envio = []
                for payload in fila:
                    try:
                        self.sio.emit("chat_enviar", payload)
                    except Exception:
                        self._chat_fila_envio.append(payload)
                # PAD also has an HTTP sync path; use it on connect as a
                # fallback for the (large) pad_lista socket payload.
                GLib.idle_add(lambda: (self.pad_mgr.sincronizar(), False)[1])
                # Notificacoes do desktop que chegaram enquanto offline.
                self._descarregar_notificacoes_pc()

            @self.sio.on("disconnect")
            def on_disconnect(reason=None):
                print(f"[OVERLAY] socket disconnected: {reason}", flush=True)
                self._socket_online = False
                GLib.idle_add(lambda: self._atualizar_status(False))
                if hasattr(self, "ia_status_label") and self.ia_status_label:
                    GLib.idle_add(lambda: self._ia_atualizar_status_conexao(False))

            _conectar_socket()

            # Manual reconnect: the client uses reconnection=False so failover
            # can switch hubs. Without this watchdog a dropped socket (or the
            # relay still starting at boot) left the overlay OFFLINE forever.
            def _watchdog_socket():
                if self.stop_threads:
                    return False
                if getattr(self, "_reconectando", False):
                    return True
                try:
                    conectado = bool(self.sio and self.sio.connected)
                except Exception:
                    conectado = False
                if conectado:
                    return True
                print("[OVERLAY] watchdog: socket offline, reconnecting", flush=True)
                self._reconectando = True

                def _tentar():
                    try:
                        try:
                            if self.sio and self.sio.connected:
                                self.sio.disconnect()
                        except Exception:
                            pass
                        self.sio.connect(
                            _hub_url(),
                            auth=auth,
                            wait_timeout=10,
                            namespaces=["/", "/ia"],
                            transports=["websocket", "polling"],
                        )
                        self._socket_online = True
                        # on_connect fires before the client is marked connected
                        # here, so its _puxar_lists bails with "not connected".
                        # Pull the lists again now that connect() has returned.
                        self._bg(self._puxar_lists)
                        GLib.idle_add(lambda: (self.pad_mgr.sincronizar(), False)[1])
                    except Exception as e:
                        self._socket_online = False
                        print(f"[OVERLAY] reconnect failed: {e}", flush=True)
                    finally:
                        self._reconectando = False
                        GLib.idle_add(
                            lambda: self._atualizar_status(self._presenca_celular)
                        )

                threading.Thread(target=_tentar, daemon=True).start()
                return True

            GLib.timeout_add_seconds(15, _watchdog_socket)
        except Exception:
            self.sio = None
            self._socket_online = False

    def _aplicar_presenca(self):
        """Presenca do celular mudou: reflete no header e na linha ANDROID."""
        if self.status_label is not None:
            self._atualizar_status(self._presenca_celular)
        if self.android_online_label is not None:
            online = self._presenca_celular
            self.android_online_label.set_text("● ONLINE" if online else "○ OFFLINE")
            self.android_online_label.remove_css_class("spook-ok")
            self.android_online_label.remove_css_class("spook-err")
            self.android_online_label.add_css_class("spook-ok" if online else "spook-err")
            self.android_online_label.add_css_class("spook-metric")
        return False

    def _atualizar_status(self, celular_online=False):
        """Cabecalho no mesmo espirito do app: SPOOK // <estado> em mono."""
        if self.status_label is None:
            return
        if not self._socket_online:
            texto, cor = "SPOOK // OFFLINE", "spook-err"
        elif celular_online or self._presenca_celular:
            texto, cor = "SPOOK // ONLINE", "spook-ok"
        else:
            texto, cor = "SPOOK // PHONE OFF", "spook-warn"
        self.status_label.set_text(texto)
        for classe in ("spook-ok", "spook-warn", "spook-err"):
            self.status_label.remove_css_class(classe)
        self.status_label.add_css_class(cor)

    def _flash_chat(self, msg):
        self.chat_status_label.set_text(msg)
        GLib.timeout_add_seconds(3, lambda: (self.chat_status_label.set_text(""), False))

    def _puxar_lists(self):
        # Loga so na MUDANCA de estado; antes imprimia a cada chamada e, com o
        # socket reconectando, virava spam no journal.
        online = bool(self.sio and getattr(self.sio, "connected", False))
        if online != getattr(self, "_lists_estado", None):
            print("_puxar_lists: emitting" if online else "_puxar_lists: socket not connected", flush=True)
            self._lists_estado = online
        if not online:
            return
        try:
            self.sio.emit("chat_listar", {})
            self.sio.emit("task_listar", {})
            self.sio.emit("finance_listar", {})
            # No "pad_listar" socket emit here: the relay's 207KB pad_lista
            # payload wedges the session writer (pings stop, socket dies at
            # ~100s). PAD syncs over HTTP in pad_mgr.sincronizar() instead.
        except Exception as e:
            print(f"_puxar_lists error: {e}", flush=True)

    # ── TAREFAS (dentro do PAD) ──
    def _tarefas_pedir(self):
        try:
            if self.sio and getattr(self.sio, "connected", False):
                self.sio.emit("task_listar", {})
                return
        except Exception:
            pass
        self._tarefas_do_hub()

    def _tarefas_do_hub(self):
        def _ler():
            try:
                tasks = hub_store.listar_tasks()
            except Exception:
                tasks = []
            GLib.idle_add(lambda: (self.pad_mgr.aplicar_tarefas(tasks), False)[1])
        self._bg(_ler)

    def _tarefa_adicionar(self, titulo):
        try:
            if self.sio and getattr(self.sio, "connected", False):
                self.sio.emit("task_nova", {"id": str(uuid.uuid4()), "titulo": titulo})
                return
        except Exception:
            pass
        self._bg(lambda: (hub_store.criar_task(titulo), self._tarefas_do_hub()))

    def _tarefa_marcar(self, task_id, feito):
        try:
            if self.sio and getattr(self.sio, "connected", False):
                self.sio.emit("task_atualizada", {"id": task_id, "feito": bool(feito)})
                return
        except Exception:
            pass
        self._bg(lambda: (hub_store.marcar_task(task_id, bool(feito)), self._tarefas_do_hub()))

    def _tarefa_apagar(self, task_id):
        try:
            if self.sio and getattr(self.sio, "connected", False):
                self.sio.emit("task_apagada", {"id": task_id})
                return
        except Exception:
            pass
        self._bg(lambda: (hub_store.apagar_task(task_id), self._tarefas_do_hub()))

    def _tarefa_atualizar_due_date(self, task_id, due_date):
        # Reflete na hora no cache local (o eco do relay chega depois e confirma)
        try:
            if task_id in self._tasks_cache:
                t = dict(self._tasks_cache[task_id])
                if due_date:
                    t["due_date"] = int(due_date)
                else:
                    t.pop("due_date", None)
                self._tasks_cache[task_id] = t
                self.pad_mgr.aplicar_tarefas(list(self._tasks_cache.values()))
        except Exception:
            pass
        try:
            if self.sio and getattr(self.sio, "connected", False):
                self.sio.emit("task_due_date", {"id": task_id, "due_date": due_date})
                return
        except Exception:
            pass
        self._bg(lambda: (hub_store.atualizar_task_due_date(task_id, due_date), self._tarefas_do_hub()))

    # ── FINANÇAS (dentro do PAD) ──
    def _finance_pedir(self):
        try:
            if self.sio and getattr(self.sio, "connected", False):
                self.sio.emit("finance_listar", {})
                return
        except Exception:
            pass
        self._finance_do_hub()

    def _finance_do_hub(self):
        def _ler():
            try:
                expenses = hub_store.listar_expenses()
            except Exception:
                expenses = []
            GLib.idle_add(lambda: (self.pad_mgr.aplicar_finance(expenses), False)[1])
        self._bg(_ler)

    def _finance_parcela_toggle(self, expense_id, parcela_index, paga):
        try:
            if self.sio and getattr(self.sio, "connected", False):
                self.sio.emit("parcela_atualizada", {"expense_id": expense_id, "parcela_index": parcela_index, "paga": bool(paga)})
                return
        except Exception:
            pass
        self._bg(lambda: (hub_store.atualizar_parcela(expense_id, parcela_index, {"paga": bool(paga)}), self._finance_do_hub()))

    def _enviar_ai(self, entry):
        texto = entry.get_text().strip()
        if not texto or self.ai_loading:
            return
        entry.set_text("")
        self.ai_messages.append({"role": "user", "text": texto})
        self._fill_ai()
        self.ai_loading = True
        self._bg(lambda: self._send_ai(texto))

    def _send_ai(self, pergunta):
        try:
            import socketio
            sio = socketio.Client(timeout=60, reconnection=False)
            result = [False, ""]

            @sio.on("chat_ia_resposta", namespace="/ia")
            def on_resp(data):
                result[0] = data.get("ok", False)
                result[1] = data.get("resposta", "")
                if data.get("sessao_id"):
                    self.ai_session_id = data["sessao_id"]
                sio.disconnect()

            # o /ia do relay exige o mesmo token do app (tool_call roda comando
            # na maquina); sem auth a conexao e recusada.
            token = None
            try:
                arquivo_token = Path.home() / ".pentestlink" / "token_sessao.txt"
                if arquivo_token.exists():
                    token = arquivo_token.read_text().strip() or None
            except Exception:
                token = None
            sio.connect(_ai_url(), auth={"token": token} if token else None, wait_timeout=10, transports=["websocket", "polling"])
            envio = {"pergunta": pergunta, "usuario": "taylor"}
            if self.ai_session_id:
                envio["sessao_id"] = self.ai_session_id
            sio.emit("chat_ia_perguntar", envio, namespace="/ia")
            sio.wait(timeout=240)  # agente local pode rodar scans longos
            self.ai_messages.append({"role": "ai", "text": result[1] if result[0] else f"Error: {result[1]}"})
        except ImportError:
            import urllib.request
            req = urllib.request.Request(_ai_url().replace("socket.io", ""), data=b"{}")
            self.ai_messages.append({"role": "ai", "text": "Install python-socketio for AI: pip install python-socketio[client]"})
        except Exception as e:
            self.ai_messages.append({"role": "ai", "text": f"Error: {str(e)[:100]}"})
        finally:
            self.ai_loading = False
            GLib.idle_add(self._fill_ai)

    def _fill_ai(self):
        self._clear(self.ai_chat_box)
        for msg in self.ai_messages:
            is_user = msg["role"] == "user"
            line = f"{'YOU' if is_user else 'SPOOK'}\n{msg['text']}"
            lab = Gtk.Label(label=line, xalign=0, wrap=True)
            lab.set_max_width_chars(72)
            lab.add_css_class("spook-msg-phone" if is_user else "spook-msg-arch")
            lab.add_css_class("spook-bubble-r" if is_user else "spook-bubble-l")
            lab.add_css_class("spook-bubble-mine" if is_user else "spook-bubble-theirs")
            lab.set_halign(Gtk.Align.END if is_user else Gtk.Align.START)
            if is_user:
                lab.set_margin_start(110)
            else:
                lab.set_margin_end(110)
            self.ai_chat_box.append(lab)
        if self.ai_loading:
            lab = Gtk.Label(label="SPOOK is thinking...", xalign=0)
            lab.add_css_class("spook-ok")
            lab.add_css_class("spook-bubble-l")
            lab.set_halign(Gtk.Align.START)
            lab.set_margin_end(110)
            self.ai_chat_box.append(lab)

    # ── NOTES ──

    # ── LOCATION ──

    def _pagina_local(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hdr = Gtk.Box(spacing=8)
        lbl = Gtk.Label(label="DEVICE LOCATION", xalign=0)
        lbl.add_css_class("spook-title")
        lbl.set_hexpand(True)
        hdr.append(lbl)
        refresh = self._btn_icone("\ue5d5", "REFRESH")
        refresh.add_css_class("spook-btn")
        refresh.connect("clicked", lambda *_: (self._atualizar_local(), self._bg(self._update_local_arch)))
        hdr.append(refresh)
        box.append(hdr)
        desc = Gtk.Label(
            label="Location shared via the Hub. Send live GPS from the phone (SPOOK app) ",
            xalign=0, wrap=True,
        )
        desc.add_css_class("spook-note")
        box.append(desc)
        box.append(self.local_label)
        return self._scroll(box)

    def _atualizar_local(self):
        # Lê do arquivo local; renderiza na main via idle.
        def _ler_e_render():
            try:
                import localizacao
                dados = localizacao.estado()
            except Exception:
                dados = {}
            GLib.idle_add(lambda: self._montar_local(dados))
        self._bg(_ler_e_render)

    def _montar_local(self, dados):
        self._dados_local = dados
        arq = dados.get("arch") or {}
        cel = dados.get("celular") or {}

        # Phone GPS (precisão ~14m) é o canônico. Arch e celular ficam juntos,
        # então a posição mostrada vem do GPS do celular, não da geolocalização
        # por IP do Arch (que pode errar dezenas de km).
        if cel.get("lat") is not None and cel.get("lon") is not None:
            cidade = cel.get("cidade") or arq.get("cidade") or ""
            self.home_arch_label.set_text(
                f"ARCH   {cidade}\n"
                f"       {cel.get('lat')},{cel.get('lon')}   [{cel.get('hora', '')}]"
            )
            self.home_map_arch.set_sensitive(True)
        elif arq.get("lat") and arq.get("lon"):
            self.home_arch_label.set_text(
                f"ARCH   {arq.get('cidade', '')} · {arq.get('regiao', '')} · {arq.get('pais', '')}\n"
                f"       {arq.get('lat')},{arq.get('lon')}   [{arq.get('hora', '')}]"
            )
            self.home_map_arch.set_sensitive(True)
        else:
            self.home_arch_label.set_text("ARCH   no location yet — press REFRESH")
            self.home_map_arch.set_sensitive(False)

        if cel.get("lat") is not None:
            self.home_cel_label.set_text(
                f"ANDROID  {cel.get('lat')},{cel.get('lon')}"
                f"  [precisão {cel.get('precisao', '--')} m · {cel.get('provedor', '')}]"
                f"\n       [{cel.get('hora', '')}]"
            )
            self.home_map_cel.set_sensitive(True)
        else:
            self.home_cel_label.set_text("ANDROID  no GPS yet — open the SPOOK app on the phone")
            self.home_map_cel.set_sensitive(False)

        self.local_label.set_text(
            f"{self.home_arch_label.get_text()}\n{self.home_cel_label.get_text()}"
        )

    def _abrir_mapa(self, chave):
        dados = self._dados_local or {}
        cel = dados.get("celular") or {}
        d = dados.get(chave) or {}
        lat, lon = d.get("lat"), d.get("lon")
        # Arch e celular ficam juntos: o GPS do celular é o canônico.
        if chave == "arch" and cel.get("lat") is not None and cel.get("lon") is not None:
            lat, lon = cel.get("lat"), cel.get("lon")
        if lat is None or lon is None:
            return
        executar(["xdg-open", f"https://www.google.com/maps?q={lat},{lon}"])

    def _card_ips(self):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("spook-card")
        card.add_css_class("spook-card-arch")
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ic = self._icone_metric("hub")
        ic.add_css_class("spook-msi-arch")
        hdr.append(ic)
        titulo = Gtk.Label(label="TAILSCALE IPS", xalign=0)
        titulo.add_css_class("spook-card-title")
        titulo.set_hexpand(True)
        hdr.append(titulo)
        self._btn_toggle_ips = Gtk.Button()
        self._btn_toggle_ips.set_child(Gtk.Image.new_from_icon_name("view-reveal-symbolic"))
        self._btn_toggle_ips.set_tooltip_text("Show IPs")
        self._btn_toggle_ips.add_css_class("spook-btn")
        self._btn_toggle_ips.connect("clicked", self._toggle_ips)
        hdr.append(self._btn_toggle_ips)
        card.append(hdr)

        grade = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._ip_value_labels = {}
        for nome, ip, cor_css in (
            ("Arch", IP_ARCH, "spook-ip-arch"),
            ("Umbrel", IP_UMBREL, "spook-ip-umbrel"),
            ("Oracle (reserve)", IP_ORACLE, "spook-ip-oracle"),
            ("Poco X7", IP_POCO, "spook-ip-poco"),
        ):
            linha = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            k = Gtk.Label(label=nome, xalign=0)
            k.add_css_class("spook-metric-key")
            k.add_css_class(cor_css)
            k.set_size_request(140, -1)
            k.set_valign(Gtk.Align.CENTER)
            linha.append(k)
            v = Gtk.Label(label=ip if self._ips_visiveis else "•••.•••.••.••", xalign=0)
            v.add_css_class("spook-metric-val")
            v.set_hexpand(True)
            v.set_valign(Gtk.Align.CENTER)
            v.set_selectable(False)
            linha.append(v)
            btn = Gtk.Button()
            btn.set_child(Gtk.Image.new_from_icon_name("edit-copy-symbolic"))
            btn.set_tooltip_text(f"Copy {nome} IP")
            btn.add_css_class("spook-btn")
            btn.connect("clicked", lambda _b, n=nome, val=ip: self._copiar_ip(n, val))
            linha.append(btn)
            grade.append(linha)
            self._ip_value_labels[nome] = (v, ip)
        card.append(grade)
        return card

    def _toggle_ips(self, *_):
        self._ips_visiveis = not self._ips_visiveis
        icone = "view-conceal-symbolic" if self._ips_visiveis else "view-reveal-symbolic"
        self._btn_toggle_ips.set_child(Gtk.Image.new_from_icon_name(icone))
        self._btn_toggle_ips.set_tooltip_text("Hide IPs" if self._ips_visiveis else "Show IPs")
        for nome, (lbl, ip) in self._ip_value_labels.items():
            lbl.set_text(ip if self._ips_visiveis else "•••.•••.••.••")

    def _copiar_ip(self, nome, ip):
        try:
            display = Gdk.Display.get_default()
            if display:
                display.get_clipboard().set(ip)
        except Exception:
            pass

    def _refrescar_umbrel(self):
        self._bg(self._atualizar_umbrel)
        return True

    def _atualizar_umbrel(self):
        def _fazer():
            try:
                tok = None
                tf = Path.home() / ".pentestlink" / "token_sessao.txt"
                if tf.exists():
                    tok = tf.read_text().strip() or None
                req = urllib.request.Request(f"{hub_router.PRIMARY}/metrics")
                if tok:
                    req.add_header("Authorization", f"Bearer {tok}")
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                with urllib.request.urlopen(req, timeout=8, context=ctx) as r:
                    data = json.loads(r.read().decode())
                if not data.get("ok"):
                    raise RuntimeError("not ok")
                ram_pct = float(data.get("ram_percent", 0) or 0)
                ram_u = int(data.get("ram_used_mb", 0) or 0)
                ram_t = int(data.get("ram_total_mb", 0) or 0)
                disk_pct = float(data.get("disk_percent", 0) or 0)
                disk_u = float(data.get("disk_used_gb", 0) or 0)
                disk_t = float(data.get("disk_total_gb", 0) or 0)
                cpu = float(data.get("cpu_percent", 0) or 0)
                temp = data.get("temp_c")
                load1 = float(data.get("load_1m", 0) or 0)
                if getattr(self, "_umbrel_estado", "") != "online":
                    self._umbrel_estado = "online"
                    print(f"[OVERLAY] umbrel online: cpu={cpu:.1f}% ram={ram_pct:.0f}%", flush=True)
                GLib.idle_add(lambda: self.umbrel_status_label.set_text("ONLINE"))
                GLib.idle_add(lambda: self.umbrel_bat_label.set_text("100% (AC power)"))
                GLib.idle_add(lambda: self.umbrel_ram_label.set_text(f"{ram_pct:.0f}% ({ram_u}/{ram_t} MB)"))
                GLib.idle_add(lambda: self.umbrel_disk_label.set_text(f"{disk_pct:.1f}% ({disk_u:.1f}/{disk_t:.1f} GB)"))
                GLib.idle_add(lambda: self.umbrel_cpu_label.set_text(f"{cpu:.1f}%"))
                GLib.idle_add(lambda: self.umbrel_temp_label.set_text(f"{float(temp):.1f}°C" if temp is not None else "N/A"))
                GLib.idle_add(lambda: self.umbrel_load_label.set_text(f"{load1:.2f}"))
                GLib.idle_add(lambda: self._set_prog("umbrel-ram", ram_pct/100, "spook-prog-ok"))
                GLib.idle_add(lambda: self._set_prog("umbrel-disk", disk_pct/100, "spook-prog-warn" if disk_pct > 85 else "spook-prog-ok"))
                GLib.idle_add(lambda: self._set_prog("umbrel-cpu", cpu/100, "spook-prog-warn" if cpu > 80 else "spook-prog-ok"))
                GLib.idle_add(lambda: self._set_prog("umbrel-temp", (float(temp or 0)/100), "spook-prog-ok"))
                GLib.idle_add(lambda: self._set_prog("umbrel-load", min(load1/4, 1.0), "spook-prog-ok"))
            except Exception as e:
                if getattr(self, "_umbrel_estado", "") != "offline":
                    self._umbrel_estado = "offline"
                    print(f"[OVERLAY] umbrel /metrics falhou: {e}", flush=True)
                GLib.idle_add(lambda: self.umbrel_status_label.set_text("OFFLINE"))
                GLib.idle_add(lambda: self.umbrel_bat_label.set_text("—"))
                for name in ("umbrel_ram_label","umbrel_disk_label","umbrel_cpu_label","umbrel_temp_label","umbrel_load_label"):
                    GLib.idle_add(lambda n=name: getattr(self, n).set_text("—"))
                for k in ("umbrel-ram","umbrel-disk","umbrel-cpu","umbrel-temp","umbrel-load"):
                    GLib.idle_add(lambda kk=k: self._set_prog(kk, 0.0, "spook-prog-err"))
        self._bg(_fazer)

    def _card_local(self):
        caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        caixa.add_css_class("spook-rich-card")
        caixa.add_css_class("spook-card-android")
        rotulo = Gtk.Label(label="LOCATION", xalign=0)
        rotulo.add_css_class("spook-card-title")
        caixa.append(rotulo)

        # pin do Arch (ciano) + pin do Android (pink): dizem de quem e a posicao
        row_arch = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ic_arch = self._icone_metric("loc")
        ic_arch.add_css_class("spook-msi-arch")
        row_arch.append(ic_arch)
        self.home_arch_label.set_hexpand(True)
        row_arch.append(self.home_arch_label)
        caixa.append(row_arch)

        row_cel = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ic_cel = self._icone_metric("loc")
        ic_cel.add_css_class("spook-msi-android")
        row_cel.append(ic_cel)
        self.home_cel_label.set_hexpand(True)
        row_cel.append(self.home_cel_label)
        caixa.append(row_cel)
        caixa.append(self._fluxo([self.home_map_arch, self.home_map_cel, self.home_map_refresh], 3))
        return caixa

    def _update_local_arch(self):
        try:
            import localizacao
            localizacao.atualizar_arch()
        except Exception:
            pass
        GLib.idle_add(self._atualizar_local)

    # ── REFRESH ──

    def _atualizar(self):
        if PANEL_MODE:
            # o atalho cria este flag antes de subir o servico; mostra ao acordar
            _flag = Path("/tmp/spook-panel-show")
            if _flag.exists():
                try:
                    _flag.unlink()
                except OSError:
                    pass
                if self.janela is not None and not self.janela.get_visible():
                    self._mostrar_ao_pronto = False
                    self.janela.present()
        bat, bat_status, ram_pct, ram_used, ram_total, load, cpu_temp, cpu_pct, disk_pct, disk_used, disk_total = metricas_arch()
        bat_color = "spook-ok" if int(bat) >= 20 else "spook-warn" if int(bat) >= 10 else "spook-err"
        def _esc(s):
            return GLib.markup_escape_text(str(s))

        self.arch_status_label.set_markup(
            f'ONLINE  <span font_family="Material Symbols Rounded">\ue1a5</span> {_esc(bat)}% {_esc(str(bat_status).upper())}'
        )
        self.arch_status_label.remove_css_class("spook-metric")
        self.arch_status_label.add_css_class("spook-metric")
        self.arch_status_label.add_css_class(bat_color)
        self.arch_bat_label.set_text(f"{bat}% {str(bat_status).upper()}")
        self.arch_ram_label.set_text(f"{ram_pct}% ({ram_used}/{ram_total} MB)")
        self.arch_disk_label.set_text(f"{disk_pct}% ({disk_used}/{disk_total} GB)")
        self.arch_cpu_label.set_text(f"{cpu_pct}%")
        self.arch_temp_label.set_text(f"{cpu_temp}°C")
        self.arch_load_label.set_text(str(load))

        # Barras de progresso (LinearProgressIndicator do app Android)
        try:
            bat_pct = float(bat)
        except (TypeError, ValueError):
            bat_pct = -1.0
        self._set_prog("arch-bat", max(bat_pct, 0) / 100,
                       "spook-prog-ok" if bat_pct >= 20 else "spook-prog-warn")
        self._set_prog("arch-ram", float(ram_pct or 0) / 100, "spook-prog-ok")
        self._set_prog("arch-disk", float(disk_pct or 0) / 100, "spook-prog-ok")
        self._set_prog("arch-cpu", float(cpu_pct or 0) / 100,
                       "spook-prog-warn" if float(cpu_pct or 0) > 80 else "spook-prog-ok")
        try:
            temp_n = float(cpu_temp or 0)
        except (TypeError, ValueError):
            temp_n = 0.0
        self._set_prog("arch-temp", temp_n / 100,
                       "spook-prog-err" if temp_n > 75 else
                       "spook-prog-warn" if temp_n > 60 else "spook-prog-ok")
        try:
            self._set_prog("arch-load", float(load or 0) / 8, "spook-prog-ok")
        except (TypeError, ValueError):
            self._set_prog("arch-load", 0.0, "spook-prog-ok")
        self.arch_metrics_label.set_text(
            f"RAM {ram_pct}% ({ram_used}/{ram_total} MB)  DISK {disk_pct}% ({disk_used}/{disk_total} GB)\n"
            f"LOAD {load}  CPU TEMP {cpu_temp}°C"
        )
        self.arch_metrics_label.add_css_class("spook-metric")

        cel = {}
        try:
            cel = json.loads(CELULAR_STATUS.read_text(encoding="utf-8"))
        except OSError:
            pass
        except json.JSONDecodeError:
            pass
        online = bool(cel.get("online")) or self._presenca_celular
        bat_cel = cel.get("bateria")
        self.android_online_label.set_text("● ONLINE" if online else "○ OFFLINE")
        self.android_online_label.remove_css_class("spook-ok")
        self.android_online_label.remove_css_class("spook-err")
        self.android_online_label.add_css_class("spook-ok" if online else "spook-err")
        self.android_online_label.add_css_class("spook-metric")
        estado = "CHARGING" if cel.get("carregando") else "DISCHARGING"

        def _v(x):
            return "—" if x is None else x

        self.android_bat_label.set_text(
            f"{bat_cel}% {estado}" if bat_cel is not None else "—"
        )
        self.android_ram_label.set_text(
            f"{_v(cel.get('ram_pct'))}% "
            f"({_v(cel.get('ram_usado_mb'))}/{_v(cel.get('ram_total_mb'))} MB)"
        )
        # Socket do app manda float longo; ADB mandava int. Formata os dois.
        try:
            _dpct = f"{float(cel.get('disco_pct')):.0f}"
            _duso = f"{float(cel.get('disco_usado_gb')):.1f}"
            _dtot = f"{float(cel.get('disco_total_gb')):.1f}"
        except (TypeError, ValueError):
            _dpct, _duso, _dtot = _v(cel.get('disco_pct')), _v(cel.get('disco_usado_gb')), _v(cel.get('disco_total_gb'))
        self.android_disk_label.set_text(f"{_dpct}% ({_duso}/{_dtot} GB)")
        self.android_cpu_label.set_text(f"{_v(cel.get('cpu_pct'))}%")
        self.android_temp_label.set_text(f"{_v(cel.get('temp_c'))}°C")
        self.android_load_label.set_text(f"{_v(cel.get('load1'))}")

        # Barras de progresso do card ANDROID
        for chave, valor, aviso in (
            ("bat", bat_cel, 20),
            ("ram", cel.get("ram_pct"), None),
            ("disk", cel.get("disco_pct"), None),
            ("cpu", cel.get("cpu_pct"), 80),
            ("temp", cel.get("temp_c"), 60),
            ("load", cel.get("load1"), None),
        ):
            try:
                num = float(valor)
            except (TypeError, ValueError):
                self._set_prog(f"android-{chave}", 0.0, "spook-prog-ok")
                continue
            classe = "spook-prog-ok"
            if aviso == 20 and num < 20:
                classe = "spook-prog-warn"
            elif aviso == 80 and num > 80:
                classe = "spook-prog-warn"
            elif aviso == 60 and num > 75:
                classe = "spook-prog-err"
            elif aviso == 60 and num > 60:
                classe = "spook-prog-warn"
            escala = 100.0 if chave != "load" else 8.0
            self._set_prog(f"android-{chave}", num / escala, classe)
        self._atualizar_status(online)

        enviando = getattr(self, "_enviando_arquivo", False)
        if not enviando:
            self._bg(lambda: self._coletar_celular_periodico())
            self._bg(self._refresh_chat)
            self._bg(self._atualizar_local_periodico)
        return True

    def _atualizar_local_periodico(self):
        if self.stop_threads or getattr(self, "_local_atualizando", False):
            return
        agora = time.time()
        if agora - getattr(self, "_local_ultimo", 0) < 15:
            return
        self._local_ultimo = agora
        self._local_atualizando = True
        try:
            import localizacao
            dados = localizacao.estado()
            GLib.idle_add(lambda: self._render_local(dados))
        except Exception:
            pass
        finally:
            self._local_atualizando = False

    def _render_local(self, dados):
        try:
            self._montar_local(dados)
        except Exception:
            pass

    def _coletar_celular_periodico(self):
        if self.stop_threads or getattr(self, "_celular_coletando", False) or not CELULAR_STATUS_PY.exists():
            return
        # Status fresco via socket do app (servidor gravou ha <45s) dispensa
        # o ADB: sem cabo conetado o script gravaria online=False por cima.
        try:
            if CELULAR_STATUS.exists() and time.time() - CELULAR_STATUS.stat().st_mtime < 45:
                return
        except OSError:
            pass
        self._celular_coletando = True
        try:
            executar_output(["python3", str(CELULAR_STATUS_PY)], timeout=15)
        finally:
            self._celular_coletando = False


if __name__ == "__main__":
    SpookOverlay().run(None)
