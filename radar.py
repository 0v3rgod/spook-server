#!/usr/bin/env python3
"""Aba RADAR do SPOOK Overlay: dashboard nativo de scans em Gtk4.

Vive aqui como mixin da SpookOverlay (spook-overlay.py) para manter o overlay
enxuto: busca/filtros, cards, mapa, findings com triagem, relatorios, graficos,
hosts com tags, hub, agendamentos e janelas de detalhe.

Enderecos vem de ~/.config/spook/hosts.json (spook_hosts); a agenda e
compartilhada com o spook-agendador.py (radar_agenda).
"""
import colorsys
import datetime
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk, Pango

try:
    import cairo
    gi.require_foreign("cairo")
except Exception:
    cairo = None

import radar_agenda
from spook_exec import executar
from spook_hosts import ip as _host_ip, valor as _host_valor

# Dashboard web de scans (Umbrel, tailnet) consumido pela aba RADAR.
DASHBOARD_URL = _host_valor("dashboard_url", f"http://{_host_ip('umbrel')}:8400/")


class RadarMixin:
    # ---------- RADAR: dashboard nativo (overlay) ----------
    # Paleta do app Android (Color.kt / Terminal): Primary rosa, Secondary ciano,
    # InfoCyan roxo, NeonLime, Warning laranja; severidade na paleta Terminal.
    _RADAR_CORES_TIPO = {"gateway": "#FF4D9A", "server": "#5CE1E6",
                         "notebook": "#B44AFF", "phone": "#9CFF57",
                         "printer": "#FF7A45", "host": "#B8B4C8"}
    _RADAR_CORES_SEV = {"Crítico": "#FF3B3B", "Alto": "#FF7A45", "Médio": "#FFC400",
                        "Baixo": "#5CE1E6", "Info": "#B44AFF"}
    # Glifos Material Symbols Rounded validados na fonte instalada.
    _RADAR_GLYPH_TIPO = {"gateway": 0xE875, "server": 0xE2BD, "notebook": 0xE31F,
                         "phone": 0xE32C, "printer": 0xE8AD, "host": 0xE1B0}
    _RADAR_CARD_COR = ["#FF4D9A", "#5CE1E6", "#FFC400", "#FF7A45", "#B44AFF", "#9CFF57"]
    _RADAR_CARD_GLYPH = [0xE873, 0xE1B0, 0xE2BD, 0xE002, 0xE8B6, 0xE889]
    _RADAR_SCAN_PRESETS = radar_agenda.SCAN_PRESETS

    def _radar_css(self):
        """Tema Android do RADAR: Press Start 2P nos titulos/valores (fonte do
        app), JetBrains Mono nos dados e botoes no padrao do app."""
        if getattr(self, "_radar_css_on", False):
            return
        self._radar_css_on = True
        try:
            prov = Gtk.CssProvider()
            prov.load_from_data(b"""
.radar-title { font-family: "Press Start 2P"; font-size: 11px; color: #FFD400; letter-spacing: 1px; }
.radar-card-value { font-family: "Press Start 2P"; font-size: 19px; color: #F4F1FF; }
.radar-mono { font-family: "JetBrains Mono", monospace; font-size: 12px; color: #E8F1F5; }
button.radar-btn { background: #1E1C2A; color: #F4F1FF; border: 1px solid #3A3648; border-radius: 10px; padding: 6px 12px; font-weight: 600; }
button.radar-btn:hover { border-color: #FF4D9A; color: #FF4D9A; }
button.radar-btn-primary { background: #5CE1E6; color: #0B0A12; border: none; border-radius: 10px; padding: 6px 12px; }
button.radar-btn-primary:hover { background: #FF4D9A; }
.radar-device { background: #16141F; border: 1px solid #3A3648; border-radius: 14px; }
.radar-device:hover { border-color: #FF4D9A; }
textview.radar-text { background: #05070A; color: #E8F1F5; border: 1px solid #2A2736; border-radius: 10px; font-family: "JetBrains Mono", monospace; font-size: 12px; }
textview.radar-text text { color: #E8F1F5; }
.radar-head { font-family: "Press Start 2P"; font-size: 15px; color: #FF4D9A; letter-spacing: 1px; }
.radar-card:hover { border-color: #FF4D9A; }
.radar-list row:selected { background: rgba(92, 225, 230, 0.14); }
.radar-list row:hover { background: rgba(255, 77, 154, 0.08); }
entry:focus, dropdown:focus { border-color: #FF4D9A; box-shadow: 0 0 0 3px rgba(255, 77, 154, 0.15); }
""")
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        except Exception:
            pass

    def _radar_titulo(self, texto, glyph_cp):
        """Titulo de secao estilo Android: icone Material + Press Start 2P."""
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ic = Gtk.Label()
        ic.set_markup('<span font_family="Material Symbols Rounded" foreground="#FFD400" size="17000">%s</span>' % chr(glyph_cp))
        box.append(ic)
        lbl = Gtk.Label(label=str(texto).upper(), xalign=0)
        lbl.add_css_class("radar-title")
        box.append(lbl)
        return box

    def _radar_cor_hex(self, nome):
        h = 0
        for ch in str(nome or ""):
            h = (h * 31 + ord(ch)) % 360
        r, g, b = colorsys.hls_to_rgb(h / 360.0, 0.65, 0.65)
        return "#%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))

    def _radar_hex(self, nome):
        h = 0
        for ch in str(nome or ""):
            h = (h * 31 + ord(ch)) % 360
        r, g, b = colorsys.hls_to_rgb(h / 360.0, 0.65, 0.70)
        return "#%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))

    def _radar_relativo(self, s):
        if not s:
            return "—"
        dt = None
        for fmt in ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S"):
            try:
                dt = datetime.datetime.strptime(s, fmt)
                break
            except Exception:
                pass
        if dt is None:
            m = __import__("re").match(r"^(\d{2})/(\d{2}) (\d{2}):(\d{2})$", s)
            if not m:
                return s
            try:
                agora = datetime.datetime.now()
                dt = datetime.datetime(agora.year, int(m.group(2)), int(m.group(1)),
                                       int(m.group(3)), int(m.group(4)))
                if dt > agora:
                    dt = dt.replace(year=dt.year - 1)
            except Exception:
                return s
        seg = max(0.0, (datetime.datetime.now() - dt).total_seconds())
        if seg < 60:
            return "just now"
        if seg < 3600:
            return f"{int(seg // 60)}min ago"
        if seg < 86400:
            return f"{int(seg // 3600)}h ago"
        return f"{int(seg // 86400)}d ago"

    def _radar_get_json(self, caminho):
        with urllib.request.urlopen(DASHBOARD_URL + caminho, timeout=15) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def _radar_status(self, texto):
        lbl = (getattr(self, "_radar_u", {}) or {}).get("status")
        if lbl is not None:
            lbl.set_text(texto)

    def _radar_def_status(self, texto):
        self._radar_status(texto)
        return False

    def _radar_copiar(self, texto, msg):
        try:
            Gdk.Display.get_default().get_clipboard().set_text(str(texto))
            self._radar_status(msg)
        except Exception as e:
            self._radar_status(f"Copy failed: {e}")

    def _radar_scan_host(self, perfil):
        try:
            self._abrir_scan_dialog(perfil)
        except Exception as e:
            self._radar_status(f"Could not open scan dialog: {e}")

    def _radar_countdown_tick(self):
        try:
            u = self._radar_u
            if not (self._radar_state or {}).get("auto"):
                u["countdown"].set_text("auto off")
                return True
            self._radar_count -= 1
            if self._radar_count <= 0:
                self._radar_count = 60
                self._radar_refresh()
            u["countdown"].set_text(f"refresh in {self._radar_count}s")
        except Exception:
            pass
        return True

    def _radar_notificar(self, texto):
        try:
            if shutil.which("notify-send"):
                executar(["notify-send", "-a", "SPOOK RADAR", "-u", "critical",
                          "SPOOK RADAR", texto])
                _som = Path("/usr/share/sounds/freedesktop/stereo/dialog-warning.oga")
                if (not getattr(self, "_radar_som_mudo", False)
                        and shutil.which("paplay") and _som.exists()):
                    executar(["paplay", str(_som)])
                return
        except Exception:
            pass
        try:
            self.janela.set_urgency_hint(True)
        except Exception:
            pass
        self._radar_status(texto)

    def _radar_gravar_json(self, caminho, dados):
        try:
            caminho = Path(caminho)
            caminho.parent.mkdir(parents=True, exist_ok=True)
            tmp = caminho.with_name(caminho.name + ".tmp")
            tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, caminho)
            return True
        except Exception:
            return False

    def _radar_som_path(self):
        return Path.home() / ".config" / "spook" / "radar_som.json"

    def _radar_carregar_som(self):
        try:
            dados = json.loads(self._radar_som_path().read_text(encoding="utf-8"))
            return bool(dados.get("mudo", False))
        except Exception:
            return False

    def _radar_salvar_som(self):
        self._radar_gravar_json(self._radar_som_path(),
                                {"mudo": bool(getattr(self, "_radar_som_mudo", False))})

    _RADAR_TRIAGEM = {
        "novo": ("NEW", "#5CE1E6"),
        "reconhecido": ("ACK", "#FFC400"),
        "falso": ("FALSE+", "#90A4AE"),
        "resolvido": ("FIXED", "#00C853"),
    }

    def _radar_findings_path(self):
        return Path.home() / ".config" / "spook" / "radar_findings.json"

    def _radar_carregar_triagem(self):
        try:
            dados = json.loads(self._radar_findings_path().read_text(encoding="utf-8"))
            if isinstance(dados, dict):
                return dados
        except Exception:
            pass
        return {}

    def _radar_salvar_triagem(self):
        self._radar_gravar_json(self._radar_findings_path(),
                                getattr(self, "_radar_triagem", {}) or {})

    def _radar_chave_finding(self, f):
        return "|".join((str(f.get("sev", "")), str(f.get("titulo", "")), str(f.get("alvo", ""))))

    def _radar_estado_finding(self, f):
        item = (getattr(self, "_radar_triagem", {}) or {}).get(self._radar_chave_finding(f)) or {}
        return item.get("estado", "novo")

    def _radar_definir_estado(self, f, estado):
        tri = getattr(self, "_radar_triagem", None)
        if tri is None:
            tri = self._radar_triagem = {}
        chave = self._radar_chave_finding(f)
        if estado == "novo":
            tri.pop(chave, None)
        else:
            tri[chave] = {"estado": estado,
                          "em": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
                          "titulo": str(f.get("titulo", "")), "alvo": str(f.get("alvo", ""))}
        self._radar_salvar_triagem()
        self._radar_refresh()

    def _radar_abrir_finding(self, f):
        if not f:
            return
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tit = Gtk.Label(label=str(f.get("titulo", "")), xalign=0, wrap=True)
        tit.add_css_class("spook-card-title")
        box.append(tit)
        box.append(Gtk.Label(label="%s · %s\n%s" % (f.get("sev", ""), f.get("alvo", ""),
                                                   f.get("detalhe", "")),
                             xalign=0, wrap=True))
        estado_lbl = Gtk.Label(label="Triage: %s" % self._radar_estado_finding(f), xalign=0)
        box.append(estado_lbl)
        linha = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        botoes = {}
        for estado, (rot, _cor) in self._RADAR_TRIAGEM.items():
            b = Gtk.Button(label=rot)
            b.add_css_class("radar-btn")
            botoes[estado] = b
            linha.append(b)

        def _aplicar(estado):
            self._radar_definir_estado(f, estado)
            estado_lbl.set_text("Triage: %s" % estado)
            for e, botao in botoes.items():
                botao.remove_css_class("radar-btn-primary")
                if e == estado:
                    botao.add_css_class("radar-btn-primary")

        for estado, b in botoes.items():
            b.connect("clicked", lambda _b, e=estado: _aplicar(e))
        _aplicar(self._radar_estado_finding(f))
        box.append(linha)
        self._radar_janela("RADAR — finding", box, 600, 280)

    _RADAR_PORTAS_SENSIVEIS = {22, 23, 445, 3389, 5900}

    def _radar_porta_sensivel(self, chave):
        try:
            return int(str(chave).split("/")[0]) in self._RADAR_PORTAS_SENSIVEIS
        except Exception:
            return False

    def _radar_portas_path(self):
        return Path.home() / ".config" / "spook" / "radar_portas_vistas.json"

    def _radar_carregar_portas(self):
        try:
            dados = json.loads(self._radar_portas_path().read_text(encoding="utf-8"))
            vistos = dados.get("vistos")
            if isinstance(vistos, dict):
                return vistos
        except Exception:
            pass
        return {}

    def _radar_salvar_portas(self):
        self._radar_gravar_json(self._radar_portas_path(),
                                {"vistos": getattr(self, "_radar_portas_vistos", {}) or {}})

    def _radar_vigiar_portas(self, resumo):
        """Notifica porta nova aberta; portas sensiveis ganham alerta proprio."""
        eventos = resumo.get("eventos_porta") or []
        if not eventos:
            return
        vistos = getattr(self, "_radar_portas_vistos", None)
        if vistos is None:
            vistos = self._radar_portas_vistos = self._radar_carregar_portas()
        anteriores = set(vistos)
        agora = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        mudou = False
        novos = []
        for ev in eventos:
            host = str(ev.get("host") or "")
            base = str(ev.get("base") or "")
            nome = str(ev.get("nome") or "")
            for porta in (ev.get("abertas") or []):
                chave = f"{host}|{base}|{porta}"
                if chave in vistos:
                    continue
                vistos[chave] = {"porta": porta, "host": host, "nome": nome, "primeiro": agora}
                mudou = True
                if anteriores:
                    novos.append((host, nome, porta))
        if mudou:
            self._radar_salvar_portas()
        for host, nome, porta in novos[:5]:
            sens = self._radar_porta_sensivel(porta)
            self._radar_notificar("%s opened: %s on %s%s" % (
                "SENSITIVE port" if sens else "New port", porta, host,
                (" (%s)" % nome) if nome else ""))

    def _radar_tags_path(self):
        return Path.home() / ".config" / "spook" / "radar_hosts_tags.json"

    def _radar_carregar_tags(self):
        try:
            dados = json.loads(self._radar_tags_path().read_text(encoding="utf-8"))
            if isinstance(dados, dict):
                return {str(k): [str(t) for t in v]
                        for k, v in dados.items() if isinstance(v, list)}
        except Exception:
            pass
        return {}

    def _radar_salvar_tags(self):
        self._radar_gravar_json(self._radar_tags_path(), getattr(self, "_radar_tags", {}) or {})

    def _radar_tags_do(self, ip):
        return list((getattr(self, "_radar_tags", {}) or {}).get(str(ip)) or [])

    def _radar_add_tag(self, ip, tag):
        tag = (tag or "").strip()[:30]
        if not tag:
            return False
        tags = getattr(self, "_radar_tags", None)
        if tags is None:
            tags = self._radar_tags = {}
        atual = tags.setdefault(str(ip), [])
        if tag in atual:
            return False
        atual.append(tag)
        self._radar_salvar_tags()
        return True

    def _radar_del_tag(self, ip, tag):
        tags = getattr(self, "_radar_tags", {}) or {}
        atual = tags.get(str(ip)) or []
        if tag not in atual:
            return False
        atual.remove(tag)
        if not atual:
            tags.pop(str(ip), None)
        self._radar_salvar_tags()
        return True

    def _radar_hosts_path(self):
        return Path.home() / ".config" / "spook" / "radar_hosts_vistos.json"

    def _radar_carregar_hosts(self):
        try:
            dados = json.loads(self._radar_hosts_path().read_text(encoding="utf-8"))
            vistos = dados.get("vistos")
            if isinstance(vistos, dict):
                return vistos
        except Exception:
            pass
        return {}

    def _radar_salvar_hosts(self):
        self._radar_gravar_json(self._radar_hosts_path(),
                                {"vistos": getattr(self, "_radar_hosts_vistos", {}) or {}})

    def _radar_vigiar_hosts(self, resumo):
        """Notifica host novo comparando com os ja vistos (MAC ou IP)."""
        hosts = resumo.get("hosts") or []
        if not hosts:
            return
        vistos = getattr(self, "_radar_hosts_vistos", None)
        if vistos is None:
            vistos = self._radar_hosts_vistos = self._radar_carregar_hosts()
        anteriores = set(vistos)
        agora = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        mudou = False
        novos = []
        for h in hosts:
            ident = str(h.get("mac") or h.get("ip") or "")
            if not ident:
                continue
            nome = str(h.get("nome") or "")
            if ident in vistos:
                if nome and vistos[ident].get("nome") != nome:
                    vistos[ident]["nome"] = nome
                    mudou = True
            else:
                vistos[ident] = {"nome": nome, "primeiro": agora}
                mudou = True
                if anteriores:  # primeira carga = linha de base silenciosa
                    novos.append(ident)
        if mudou:
            self._radar_salvar_hosts()
        for ident in novos[:5]:
            nome = vistos[ident].get("nome") or ""
            self._radar_notificar("New host on the network: %s%s"
                                  % (ident, (" (%s)" % nome) if nome else ""))
        if len(novos) > 5:
            self._radar_notificar("%d more new hosts on the network" % (len(novos) - 5))
        if novos:
            self._radar_status("%d new host(s) on the network" % len(novos))

    def _radar_pins_path(self):
        return Path.home() / ".config" / "spook" / "radar_pins.json"

    def _radar_carregar_pins(self):
        try:
            dados = json.loads(self._radar_pins_path().read_text(encoding="utf-8"))
            if isinstance(dados, dict):
                return {str(k): v for k, v in dados.items() if isinstance(v, dict)}
            if isinstance(dados, list):
                return {str(b): {} for b in dados}
        except Exception:
            pass
        return {}

    def _radar_salvar_pins(self):
        self._radar_gravar_json(self._radar_pins_path(), getattr(self, "_radar_pins", {}) or {})

    def _radar_choose_compare(self, ip_atual):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(Gtk.Label(label=f"Compare {ip_atual} with:", xalign=0))
        for h in ((getattr(self, "_radar_summary", None) or {}).get("hosts") or []):
            ip2 = h.get("ip", "")
            if not ip2 or ip2 == ip_atual:
                continue
            rot = ip2 + (f" ({h['nome']})" if h.get("nome") else "")
            b = Gtk.Button(label=rot)
            b.add_css_class("radar-btn")
            b.connect("clicked", lambda _b, ip2=ip2: self._radar_open_compare(ip_atual, ip2))
            box.append(b)
        self._radar_janela("RADAR — compare hosts", box, 420, 380)

    def _radar_open_compare(self, ip_a, ip_b):
        def _busca():
            try:
                da = self._radar_get_json("api/host?ip=" + urllib.parse.quote(str(ip_a)))
                db = self._radar_get_json("api/host?ip=" + urllib.parse.quote(str(ip_b)))
            except Exception as e:
                da = db = {"erro": str(e)}
            GLib.idle_add(self._radar_mostrar_compare, da, db)

        threading.Thread(target=_busca, daemon=True).start()

    def _radar_mostrar_compare(self, da, db):
        if da.get("erro") or db.get("erro"):
            lbl = Gtk.Label(label=f"Compare failed: {da.get('erro') or db.get('erro')}", xalign=0, wrap=True)
            self._radar_janela("RADAR — compare", lbl, 480, 180)
            return False

        def _mapa(d):
            return {f"{p.get('porta')}/{p.get('proto')}": f"{p.get('servico', '')} {p.get('versao', '')}".strip()
                    for p in (d.get("portas") or [])}

        def _ord(k):
            return int(k.split("/")[0])

        ma, mb = _mapa(da), _mapa(db)
        linhas = []
        for titulo, d, m, outro in (("A", da, ma, mb), ("B", db, mb, ma)):
            linhas.append(f"HOST {titulo}: {d.get('nome') or d.get('ip')} ({d.get('ip')}) · "
                          f"{d.get('tipo')} · scans: {d.get('scans')}")
            for k in sorted(m, key=_ord):
                marca = "only" if k not in outro else "both"
                linhas.append(f"  [{marca}] {k} {m[k]}".rstrip())
            linhas.append("")
        linhas.append(f"Only A: {', '.join(sorted(set(ma) - set(mb), key=_ord)) or '—'}")
        linhas.append(f"Only B: {', '.join(sorted(set(mb) - set(ma), key=_ord)) or '—'}")
        linhas.append(f"Common: {len(set(ma) & set(mb))} port(s)")
        texto = chr(10).join(linhas)
        lbl = Gtk.Label(label=texto, xalign=0, valign=Gtk.Align.START)
        lbl.set_markup('<span font_family="monospace">%s</span>' % GLib.markup_escape_text(texto, -1))
        lbl.set_selectable(True)
        self._radar_janela("RADAR — compare hosts", self._scroll(lbl), 640, 560)
        return False

    def _radar_render_agendados(self):
        u = self._radar_u or {}
        box = u.get("sched_list")
        if box is None:
            return
        self._clear(box)
        itens = radar_agenda.ler_agendados().get("itens") or []
        u["sched_itens"] = itens
        agora = time.time()
        for item in itens:
            restante = max(1, int(round((float(item.get("dispara_em") or 0) - agora) / 60)))
            rec = item.get("recorrencia") or "once"
            linha = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            lbl = Gtk.Label(label=f"{item.get('nome', '?')} · {item.get('alvo', '?')} · in {restante} min"
                                  + (f" · {rec}" if rec != "once" else ""),
                            xalign=0)
            lbl.set_hexpand(True)
            lbl.add_css_class("spook-note")
            b = Gtk.Button(label="×")
            b.add_css_class("radar-btn")
            b.connect("clicked", lambda _b, iid=item.get("id"): self._radar_cancelar_scan(iid))
            linha.append(lbl)
            linha.append(b)
            box.append(linha)

    def _radar_cancelar_scan(self, item_id=None):
        u = self._radar_u or {}
        n = radar_agenda.cancelar(item_id)
        self._radar_render_agendados()
        if u.get("sched_status") is not None:
            if not n:
                u["sched_status"].set_text("No scan scheduled.")
            elif item_id is None:
                u["sched_status"].set_text("All schedules cancelled.")
            else:
                u["sched_status"].set_text("Schedule cancelled.")

    def _radar_restaurar_agendados(self):
        self._radar_render_agendados()

    def _radar_agendar_scan(self, dd, entry_alvo, entry_min, rep=None):
        u = self._radar_u
        try:
            nome = dd.get_model().get_string(dd.get_selected()) or "COMMON PORTS"
            alvo = entry_alvo.get_text().strip() or _host_ip("gateway")
            minutos = int(entry_min.get_text().strip() or "5")
            recorrencia = ("once", "daily", "weekly")[rep.get_selected()] if rep is not None else "once"
        except Exception:
            u["sched_status"].set_text("Invalid target/minutes.")
            return
        minutos = max(1, min(minutos, 1440))
        if not radar_agenda.alvo_permitido(alvo):
            u["sched_status"].set_text(f"Target out of scope: {alvo} (hosts.json allowlist).")
            return
        radar_agenda.adicionar(nome, alvo, minutos, recorrencia)
        self._radar_render_agendados()
        u["sched_status"].set_text(
            f"Scheduled: {nome} on {alvo} in {minutos} min"
            + (f" ({recorrencia})" if recorrencia != "once" else "")
            + f" ({len(u['sched_itens'])} total) - runs even if the overlay closes.")

    def _pagina_radar(self):
        """Aba RADAR: dashboard de scans 100% nativo no overlay (Gtk4).

        Busca/filtros, cards, mapa de rede clicavel, findings com donut,
        investigacoes, relatorios paginados, graficos (perfis, servicos,
        historico barras/area), hosts, estado do hub e exportacao CSV.
        Detalhes abrem em janelas proprias (host/relatorio/ajuda) e as
        secoes secundarias sao retrateis (Gtk.Expander).
        """
        self._radar_css()
        self._radar_state = {"q": "", "perfil": "", "inv": "", "host": "",
                             "sev": "TODAS", "offset": 0, "limite": 25,
                             "auto": True, "hist": "barras"}
        self._radar_u = {}
        self._radar_ocupado = False
        self._radar_summary = None
        self._radar_hist_data = []
        self._radar_report_bases = []
        self._radar_count = 60
        self._radar_wins = []
        self._radar_pins = self._radar_carregar_pins()
        self._radar_som_mudo = self._radar_carregar_som()
        self._radar_hosts_vistos = self._radar_carregar_hosts()
        self._radar_portas_vistos = self._radar_carregar_portas()
        self._radar_tags = self._radar_carregar_tags()
        self._radar_triagem = self._radar_carregar_triagem()
        self._radar_falhas = 0
        self._radar_offline_desde = None
        self._radar_criticos = None
        u = self._radar_u

        caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        caixa.set_hexpand(True)
        caixa.set_vexpand(True)

        cab = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cab.set_margin_start(10)
        cab.set_margin_end(10)
        cab.set_margin_top(8)
        titulo = Gtk.Label(label="RADAR", xalign=0)
        titulo.add_css_class("radar-head")
        cab.append(titulo)
        btn_att = self._btn_icone(chr(0xE5D5), "Refresh (r)", horizontal=True)
        btn_att.add_css_class("radar-btn-primary")
        try:
            _ic_att = btn_att.get_child().get_first_child()
            _ic_att.set_markup('<span font_family="Material Symbols Rounded" foreground="#0B0A12" size="17000">%s</span>' % chr(0xE5D5))
        except Exception:
            pass
        btn_att.connect("clicked", lambda _b: self._radar_refresh())
        btn_auto = self._btn_icone(chr(0xE889), "Auto: on (a)", horizontal=True)
        btn_auto.add_css_class("radar-btn")
        btn_auto.connect("clicked", lambda _b: self._radar_trocar_auto())
        btn_help = self._btn_icone(chr(0xE887), "Help (?)", horizontal=True)
        btn_help.add_css_class("radar-btn")
        btn_help.connect("clicked", lambda _b: self._radar_open_help())
        btn_som = Gtk.ToggleButton(label="Sound: off" if self._radar_som_mudo else "Sound: on")
        btn_som.add_css_class("radar-btn")
        btn_som.set_active(not self._radar_som_mudo)

        def _toggle_som(b):
            self._radar_som_mudo = not b.get_active()
            b.set_label("Sound: off" if self._radar_som_mudo else "Sound: on")
            self._radar_salvar_som()
            self._radar_status("Alert sound muted." if self._radar_som_mudo else "Alert sound enabled.")

        btn_som.connect("toggled", _toggle_som)
        cab.append(btn_att)
        cab.append(btn_auto)
        cab.append(btn_som)
        cab.append(btn_help)
        u["btn_auto"] = btn_auto
        try:
            u["btn_auto_text"] = btn_auto.get_child().get_last_child()
        except Exception:
            u["btn_auto_text"] = None
        countdown_lbl = Gtk.Label(label="refresh in 60s", xalign=0)
        countdown_lbl.add_css_class("spook-note")
        cab.append(countdown_lbl)
        u["countdown"] = countdown_lbl
        caixa.append(cab)

        filtros = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        filtros.set_margin_start(10)
        filtros.set_margin_end(10)
        busca = Gtk.SearchEntry()
        busca.set_size_request(220, -1)
        busca.set_placeholder_text("Search… ( / )")
        busca.set_hexpand(True)
        busca.connect("search-changed", lambda _e: self._radar_agendar_busca())
        busca.connect("activate", lambda _e: self._radar_refresh())
        filtros.append(busca)
        u["busca"] = busca

        def _dropdown(chave, rotulo):
            modelo = Gtk.StringList.new([""])
            dd = Gtk.DropDown(model=modelo)
            dd.set_size_request(150, -1)
            try:
                dd.set_tooltip_text(rotulo)
            except Exception:
                pass
            dd.connect("notify::selected", lambda *_a: self._radar_filtro_mudou(chave))
            u[chave + "_dd"] = dd
            u[chave + "_modelo"] = modelo
            return dd

        filtros.append(_dropdown("perfil", "Scan profile"))
        filtros.append(_dropdown("inv", "Investigation"))
        host_entry = Gtk.Entry()
        host_entry.set_size_request(160, -1)
        host_entry.set_placeholder_text("Target/executor host/IP")
        host_entry.connect("changed", lambda _e: self._radar_agendar_busca())
        filtros.append(host_entry)
        u["host_entry"] = host_entry
        caixa.append(filtros)

        cards_box = Gtk.FlowBox()
        cards_box.set_selection_mode(Gtk.SelectionMode.NONE)
        cards_box.set_max_children_per_line(3)
        cards_box.set_min_children_per_line(2)
        cards_box.set_homogeneous(True)
        cards_box.set_row_spacing(8)
        cards_box.set_column_spacing(8)
        cards_box.set_margin_start(10)
        cards_box.set_margin_end(10)
        u["cards"] = {}
        for _ci, (chave, rotulo) in enumerate((("relatorios", "REPORTS"), ("hosts", "DEVICES"),
                              ("portas_abertas", "OPEN PORTS"), ("findings", "FINDINGS"),
                              ("investigacoes", "INVESTIGATIONS"), ("ultimo_scan", "LAST SCAN"))):
            valor = Gtk.Label(label="—", xalign=0)
            valor.add_css_class("radar-card-value")
            _cor_card = self._RADAR_CARD_COR[_ci % len(self._RADAR_CARD_COR)]
            _ico_card = Gtk.Label()
            _ico_card.set_markup('<span font_family="Material Symbols Rounded" foreground="%s" size="19000">%s</span>' % (
                _cor_card, chr(self._RADAR_CARD_GLYPH[_ci % len(self._RADAR_CARD_GLYPH)])))
            _linha_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            _linha_card.append(_ico_card)
            _linha_card.append(valor)
            card = self._card(rotulo, [_linha_card])
            card.add_css_class("radar-card")
            card.set_size_request(160, -1)
            cards_box.append(card)
            u["cards"][chave] = valor
        caixa.append(cards_box)

        status_lbl = Gtk.Label(label="Loading dashboard…", xalign=0)
        status_lbl.add_css_class("spook-note")
        status_lbl.set_margin_start(10)
        caixa.append(status_lbl)
        u["status"] = status_lbl

        conteudo = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        conteudo.set_margin_start(10)
        conteudo.set_margin_end(10)
        conteudo.set_margin_bottom(12)

        # Mapa de rede (retratil)
        mapa_flow = Gtk.FlowBox()
        mapa_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        mapa_flow.set_max_children_per_line(3)
        mapa_flow.set_min_children_per_line(1)
        mapa_flow.set_homogeneous(True)
        mapa_flow.set_row_spacing(6)
        mapa_flow.set_column_spacing(6)
        mapa_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        rede_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        rede_lbl.add_css_class("spook-note")
        mapa_box.append(mapa_flow)
        mapa_box.append(rede_lbl)
        exp_mapa = Gtk.Expander(label="Network map")
        exp_mapa.set_expanded(True)
        exp_mapa.set_label_widget(self._radar_titulo("Network map", 0xE875))
        exp_mapa.set_child(mapa_box)
        conteudo.append(exp_mapa)
        u["mapa_flow"] = mapa_flow
        u["rede_lbl"] = rede_lbl
        u["sec_mapa"] = exp_mapa

        # Findings (fixo) + donut
        f_titulo = self._radar_titulo("Findings", 0xE002)
        conteudo.append(f_titulo)
        chips = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        conteudo.append(chips)
        u["chips"] = chips
        f_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        findings_lb = Gtk.ListBox()
        findings_lb.set_selection_mode(Gtk.SelectionMode.SINGLE)
        findings_lb.add_css_class("radar-list")
        findings_lb.connect("row-activated", lambda _lb, row: self._radar_abrir_finding(
            ((self._radar_u or {}).get("finding_itens") or [None] * (row.get_index() + 1))[row.get_index()]))
        findings_lb.set_hexpand(True)
        findings_lb.set_size_request(540, -1)
        findings_lb.connect("row-activated", lambda _lb, row: self._radar_ativar_finding(row))
        f_row.append(findings_lb)
        donut = Gtk.DrawingArea()
        donut.set_size_request(132, 132)
        donut.set_draw_func(self._radar_desenhar_donut, None)
        f_row.append(donut)
        u["findings_lb"] = findings_lb
        u["donut"] = donut
        u["finding_bases"] = []
        conteudo.append(f_row)
        u["sec_findings"] = f_titulo

        # Investigações (retratil)
        invest_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        exp_inv = Gtk.Expander(label="Investigations")
        exp_inv.set_expanded(True)
        exp_inv.set_label_widget(self._radar_titulo("Investigations", 0xE8B6))
        exp_inv.set_child(invest_box)
        conteudo.append(exp_inv)
        u["invest_box"] = invest_box
        u["sec_invest"] = exp_inv

        # Relatórios (fixo, paginado)
        r_titulo = self._radar_titulo("Reports", 0xE873)
        conteudo.append(r_titulo)
        reports_lb = Gtk.ListBox()
        reports_lb.set_selection_mode(Gtk.SelectionMode.SINGLE)
        reports_lb.add_css_class("radar-list")
        reports_lb.set_header_func(self._radar_header_data)
        u["report_dates"] = []
        reports_lb.connect("row-activated", lambda _lb, row: self._radar_ativar_report(row))
        conteudo.append(reports_lb)
        u["reports_lb"] = reports_lb
        u["sec_reports"] = r_titulo
        pager = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_prev = Gtk.Button(label="◀ Previous (p)")
        btn_prev.connect("clicked", lambda _b: self._radar_pagina(-1))
        info = Gtk.Label(label="")
        btn_next = Gtk.Button(label="Next (n) ▶")
        btn_next.connect("clicked", lambda _b: self._radar_pagina(1))
        pager.append(btn_prev)
        pager.append(info)
        pager.append(btn_next)
        conteudo.append(pager)
        u["btn_prev"] = btn_prev
        u["btn_next"] = btn_next
        u["reports_info"] = info

        exp_pins = Gtk.Expander(label="Pinned reports")
        exp_pins.set_expanded(False)
        exp_pins.set_label_widget(self._radar_titulo("Pinned reports", 0xE2C8))
        pinned_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        exp_pins.set_child(pinned_box)
        conteudo.append(exp_pins)
        u["pinned_box"] = pinned_box
        u["sec_pinned"] = exp_pins

        # Perfis / Serviços / Histórico (retrateis, lado a lado quando cabe)
        exp_perfis = Gtk.Expander(label="Most used profiles")
        exp_perfis.set_expanded(True)
        exp_perfis.set_label_widget(self._radar_titulo("Most used profiles", 0xE922))
        perfis_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        exp_perfis.set_child(perfis_box)
        u["perfis_box"] = perfis_box

        hist_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        hist_toggle = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._radar_btn_barras = Gtk.Button(label="Bars")
        self._radar_btn_barras.add_css_class("spook-tab-on")
        self._radar_btn_barras.connect("clicked", lambda _b: self._radar_trocar_hist("barras"))
        self._radar_btn_area = Gtk.Button(label="Area (t)")
        self._radar_btn_area.add_css_class("spook-tab")
        self._radar_btn_area.connect("clicked", lambda _b: self._radar_trocar_hist("area"))
        hist_toggle.append(self._radar_btn_barras)
        hist_toggle.append(self._radar_btn_area)
        hist_area = Gtk.DrawingArea()
        hist_area.set_content_height(150)
        hist_area.set_hexpand(True)
        hist_area.set_draw_func(self._radar_desenhar_hist, None)
        hist_box.append(hist_toggle)
        hist_box.append(hist_area)
        exp_hist = Gtk.Expander(label="Scan history (30 days)")
        exp_hist.set_expanded(True)
        exp_hist.set_label_widget(self._radar_titulo("Scan history (30 days)", 0xE889))
        exp_hist.set_child(hist_box)
        u["hist_area"] = hist_area
        u["sec_hist"] = exp_hist

        grade = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        exp_perfis.set_hexpand(True)
        exp_hist.set_hexpand(True)
        grade.append(exp_perfis)
        grade.append(exp_hist)
        conteudo.append(grade)

        exp_serv = Gtk.Expander(label="Most seen services")
        exp_serv.set_expanded(True)
        exp_serv.set_label_widget(self._radar_titulo("Most seen services", 0xE2BD))
        serv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        exp_serv.set_child(serv_box)
        conteudo.append(exp_serv)
        u["serv_box"] = serv_box

        # Hosts (fixo)
        h_titulo = self._radar_titulo("Hosts and ports", 0xE1B0)
        conteudo.append(h_titulo)
        hosts_lb = Gtk.ListBox()
        hosts_lb.set_selection_mode(Gtk.SelectionMode.SINGLE)
        hosts_lb.add_css_class("radar-list")
        hosts_lb.connect("row-activated", lambda _lb, row: self._radar_ativar_host(row))
        conteudo.append(hosts_lb)
        u["hosts_lb"] = hosts_lb
        u["host_ips"] = []
        u["sec_hosts"] = h_titulo

        # Exportar + hub (retratil, comeca fechado)
        exp_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for tipo, rotulo in (("findings", "CSV findings"), ("reports", "CSV reports"),
                             ("hosts", "CSV hosts")):
            b = Gtk.Button(label=rotulo)
            b.add_css_class("radar-btn")
            b.connect("clicked", lambda _b, t=tipo: self._radar_export(t))
            exp_box.append(b)
        b_md = Gtk.Button(label="Investigation MD")
        b_md.add_css_class("radar-btn")
        b_md.connect("clicked", lambda _b: self._radar_exportar_investigacao())
        exp_box.append(b_md)
        hub_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        hub_lbl.add_css_class("spook-note")
        hub_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hub_box.append(exp_box)
        sched_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sched_box.append(Gtk.Label(label="Schedule scan:", xalign=0))
        sched_modelo = Gtk.StringList.new(list(self._RADAR_SCAN_PRESETS.keys()))
        sched_dd = Gtk.DropDown(model=sched_modelo)
        sched_dd.set_size_request(150, -1)
        sched_box.append(sched_dd)
        sched_alvo = Gtk.Entry()
        sched_alvo.set_placeholder_text("Target (IP)")
        sched_alvo.set_size_request(140, -1)
        sched_box.append(sched_alvo)
        sched_min = Gtk.Entry()
        sched_min.set_placeholder_text("min")
        sched_min.set_size_request(56, -1)
        sched_box.append(sched_min)
        rep_dd = Gtk.DropDown(model=Gtk.StringList.new(["Once", "Daily", "Weekly"]))
        rep_dd.set_size_request(96, -1)
        sched_box.append(rep_dd)
        btn_sched = Gtk.Button(label="Schedule")
        btn_sched.add_css_class("radar-btn-primary")
        btn_sched.connect("clicked", lambda _b: self._radar_agendar_scan(sched_dd, sched_alvo, sched_min, rep_dd))
        sched_box.append(btn_sched)
        btn_unsched = Gtk.Button(label="Cancel all")
        btn_unsched.add_css_class("radar-btn")
        btn_unsched.connect("clicked", lambda _b: self._radar_cancelar_scan())
        sched_box.append(btn_unsched)
        hub_box.append(sched_box)
        sched_status = Gtk.Label(label="", xalign=0)
        sched_status.add_css_class("spook-note")
        hub_box.append(sched_status)
        sched_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hub_box.append(sched_list)
        u["sched_status"] = sched_status
        u["sched_list"] = sched_list
        u["sched_itens"] = []
        self._radar_restaurar_agendados()
        hub_box.append(hub_lbl)
        exp_hub = Gtk.Expander(label="Hub status / export CSV")
        exp_hub.set_expanded(False)
        exp_hub.set_label_widget(self._radar_titulo("Hub status / export CSV", 0xE63E))
        exp_hub.set_child(hub_box)
        conteudo.append(exp_hub)
        u["hub_lbl"] = hub_lbl
        u["sec_hub"] = exp_hub

        hints = Gtk.Label(
            label="Keys: / search · ? help · j/k browse reports · Enter open · n/p pages · e export CSV · "
                  "r refresh · a auto · t chart · 1–6 sections · Esc close windows",
            xalign=0, wrap=True)
        hints.add_css_class("spook-note")
        conteudo.append(hints)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        scroll.set_child(conteudo)
        caixa.append(scroll)
        u["scroll"] = scroll

        teclado = Gtk.EventControllerKey()
        teclado.connect("key-pressed", self._radar_tecla)
        caixa.add_controller(teclado)

        GLib.timeout_add(1000, self._radar_countdown_tick)
        self._radar_atualizar = lambda *_a: self._radar_refresh()
        self._radar_refresh()
        return caixa

    def _radar_trocar_auto(self):
        st = self._radar_state
        st["auto"] = not st.get("auto", True)
        lbl = "Auto: on (a)" if st["auto"] else "Auto: off (a)"
        try:
            _txt_auto = (self._radar_u or {}).get("btn_auto_text")
            if _txt_auto is not None:
                _txt_auto.set_text(lbl)
            else:
                self._radar_u["btn_auto"].set_label(lbl)
        except Exception:
            pass
        self._radar_status(lbl)
        if st["auto"]:
            self._radar_refresh()

    def _radar_trocar_hist(self, tipo):
        try:
            self._radar_state["hist"] = tipo
            self._radar_btn_barras.set_css_classes(["spook-tab-on"] if tipo == "barras" else ["spook-tab"])
            self._radar_btn_area.set_css_classes(["spook-tab-on"] if tipo == "area" else ["spook-tab"])
            self._radar_u["hist_area"].queue_draw()
        except Exception:
            pass

    def _radar_agendar_busca(self):
        u = getattr(self, "_radar_u", {}) or {}
        antigo = u.get("debounce")
        if antigo:
            try:
                GLib.source_remove(antigo)
            except Exception:
                pass

        def _dispara():
            u["debounce"] = None
            st = self._radar_state
            try:
                st["q"] = u["busca"].get_text().strip()
            except Exception:
                pass
            try:
                st["host"] = u["host_entry"].get_text().strip()
            except Exception:
                pass
            st["offset"] = 0
            self._radar_refresh()
            return False

        u["debounce"] = GLib.timeout_add(300, _dispara)

    def _radar_filtro_mudou(self, chave):
        u = getattr(self, "_radar_u", {}) or {}
        if u.get("populando"):
            return
        modelo = u.get(chave + "_modelo")
        dd = u.get(chave + "_dd")
        valor = ""
        try:
            valor = "" if dd.get_selected() == 0 else (modelo.get_string(dd.get_selected()) or "")
        except Exception:
            valor = ""
        self._radar_state[chave] = valor
        self._radar_state["offset"] = 0
        self._radar_refresh()

    def _radar_pagina(self, delta):
        st = self._radar_state
        st["offset"] = max(0, int(st.get("offset", 0)) + delta * int(st.get("limite", 25)))
        self._radar_refresh()

    def _radar_refresh(self):
        if getattr(self, "_radar_ocupado", False):
            return
        self._radar_ocupado = True
        self._radar_count = 60
        st = dict(self._radar_state)

        def _busca():
            try:
                qs = urllib.parse.urlencode({
                    "q": st.get("q", ""), "perfil": st.get("perfil", ""),
                    "investigation": st.get("inv", ""), "host": st.get("host", ""),
                    "limite": st.get("limite", 25), "offset": st.get("offset", 0)})
                resumo = self._radar_get_json("api/summary")
                try:
                    status_hub = self._radar_get_json("api/status")
                except Exception:
                    status_hub = {}
                reports = self._radar_get_json("api/reports?" + qs)
                GLib.idle_add(self._radar_aplicar, resumo, status_hub, reports)
            except Exception as e:
                def _falhou(msg=e):
                    self._radar_falhas = getattr(self, "_radar_falhas", 0) + 1
                    if not getattr(self, "_radar_offline_desde", None):
                        self._radar_offline_desde = datetime.datetime.now()
                    espera = min(300, 30 * (2 ** min(self._radar_falhas - 1, 4)))
                    self._radar_count = espera
                    self._radar_def_status(
                        f"API offline since {self._radar_offline_desde:%H:%M} - retry in {espera}s "
                        f"(attempt {self._radar_falhas}): {msg}")
                    return False
                GLib.idle_add(_falhou)
            finally:
                self._radar_ocupado = False

        threading.Thread(target=_busca, daemon=True).start()

    def _radar_popular(self, chave, valores, rotulo="All"):
        u = self._radar_u
        atual = self._radar_state.get(chave, "")
        u["populando"] = True
        try:
            modelo = Gtk.StringList.new([rotulo] + [str(v) for v in valores])
            u[chave + "_modelo"] = modelo
            dd = u[chave + "_dd"]
            dd.set_model(modelo)
            idx = 0
            for i in range(1, modelo.get_n_items()):
                if (modelo.get_string(i) or "") == atual:
                    idx = i
                    break
            dd.set_selected(idx)
        except Exception:
            pass
        finally:
            u["populando"] = False

    def _radar_limpar_lista(self, lb):
        try:
            while True:
                row = lb.get_row_at_index(0)
                if row is None:
                    break
                lb.remove(row)
        except Exception:
            pass

    def _radar_linha(self, textos):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.set_margin_start(8)
        box.set_margin_end(8)
        box.set_margin_top(4)
        box.set_margin_bottom(4)
        for txt, props in textos:
            lbl = Gtk.Label(label=txt or "", xalign=0)
            lbl.add_css_class("radar-mono")
            for k, v in (props or {}).items():
                try:
                    if k == "hexpand":
                        lbl.set_hexpand(bool(v))
                    elif k == "wrap":
                        lbl.set_wrap(bool(v))
                    elif k == "tooltip":
                        lbl.set_tooltip_text(str(v))
                    elif k == "markup":
                        lbl.set_markup(txt if v is True else str(v))
                    elif k == "width":
                        lbl.set_size_request(int(v), -1)
                    elif k == "ellipsize":
                        lbl.set_ellipsize(Pango.EllipsizeMode.END)
                except Exception:
                    pass
            box.append(lbl)
        return box

    def _radar_aplicar(self, resumo, status_hub, reports):
        try:
            self._radar_aplicar_inner(resumo, status_hub, reports)
        except Exception as e:
            self._radar_status(f"Error building RADAR: {e}")
        return False

    def _radar_aplicar_inner(self, resumo, status_hub, reports):
        u = self._radar_u
        st = self._radar_state
        self._radar_summary = resumo
        self._radar_falhas = 0
        self._radar_offline_desde = None
        self._radar_count = 60
        _sev_en = {"Crítico": "Critical", "Alto": "High"}
        _sig = {(f.get("sev", ""), f.get("titulo", ""), f.get("alvo", ""))
                for f in (resumo.get("findings") or []) if f.get("sev") in _sev_en}
        _prev_crit = getattr(self, "_radar_criticos", None)
        self._radar_criticos = _sig
        if _prev_crit is not None:
            for _sev, _tit, _alvo in sorted(_sig - _prev_crit):
                _f = {"sev": _sev, "titulo": _tit, "alvo": _alvo}
                if self._radar_estado_finding(_f) != "novo":
                    continue  # ja triado: nao repete o alerta
                self._radar_notificar(f"New {_sev_en.get(_sev, _sev)} finding: {_tit} — {_alvo}")
        self._radar_hist_data = resumo.get("historico") or []
        t = resumo.get("totais") or {}
        for chave, rotulo in (("relatorios", "REPORTS"), ("hosts", "DEVICES"),
                               ("portas_abertas", "PORTAS"), ("findings", "FINDINGS"),
                               ("investigacoes", "INVESTIGATIONS"), ("ultimo_scan", "")):
            try:
                valor = t.get(chave, "—")
                u["cards"][chave].set_text(str(valor))
            except Exception:
                pass
        rede = resumo.get("rede") or {}
        u["rede_lbl"].set_text(
            (f'{rede.get("total", 0)} device(s) in the LAN snapshot '
             f'(generated {rede.get("gerado_em") or "—"}) · {t.get("hosts_sem_scan", 0)} with no scan yet · '
             f'dashed/no scan = discovered only')
            if rede.get("total") else
            "LAN discovery snapshot not loaded — run atualizar_rede.py on the Arch.")
        meta = (reports or {}).get("meta") or {}
        self._radar_popular("perfil", meta.get("perfis") or [], "All profiles")
        self._radar_popular("inv", meta.get("investigacoes") or [], "All investigations")
        self._radar_reconstruir_mapa(resumo)
        self._radar_reconstruir_findings(resumo)
        self._radar_reconstruir_invest(resumo)
        self._radar_reconstruir_reports(reports or {})
        self._radar_reconstruir_pins()
        self._radar_render_agendados()
        self._radar_vigiar_hosts(resumo)
        self._radar_vigiar_portas(resumo)
        self._radar_reconstruir_barras(u["perfis_box"], resumo.get("perfis") or [], "nome")
        self._radar_reconstruir_barras(u["serv_box"], resumo.get("top_portas") or [], "servico")
        u["hist_area"].queue_draw()
        self._radar_reconstruir_hosts(resumo)
        sh = status_hub or {}
        linhas_hub = [
            f"Umbrel (hub): {'online' if sh.get('umbrel_relay') else 'offline'} · "
            f"Oracle: {'online' if sh.get('oracle') else 'offline'} · "
            f"Arch: {'online' if sh.get('arch') else 'offline'}",
            f"Memory: {sh.get('mem_pct', '?')}% · Disk: {sh.get('disco_pct', '?')}% · "
            f"Load: {', '.join(str(x) for x in (sh.get('load') or []))}",
            f"Report files: {sh.get('relatorios_arquivos', '?')} · "
            f"PAD SCANS notes: {sh.get('notas_scans_pad', '?')} · "
            f"Dashboard up for {(sh.get('uptime_s', 0) or 0) // 3600}h{((sh.get('uptime_s', 0) or 0) % 3600) // 60}m",
        ]
        u["hub_lbl"].set_text(chr(10).join(linhas_hub))
        self._radar_status("Updated " + datetime.datetime.now().strftime("%H:%M:%S"))

    def _radar_reconstruir_mapa(self, resumo):
        flow = self._radar_u["mapa_flow"]
        self._clear(flow)
        hosts = resumo.get("hosts") or []
        gw = next((h for h in hosts if h.get("ip") == _host_ip("gateway")), None)
        outros = [h for h in hosts if h is not gw]
        ordem = ([gw] if gw else []) + outros
        for h in ordem:
            cor = self._RADAR_CORES_TIPO.get(h.get("tipo", "host"), "#90A4AE")
            nome = h.get("nome") or h.get("ip", "?")
            titulo_m = '<span font_family="Material Symbols Rounded" foreground="%s" size="15000">%s</span> <b>%s</b>' % (
                cor, chr(self._RADAR_GLYPH_TIPO.get(h.get("tipo", "host"), 0xE1B0)),
                GLib.markup_escape_text(str(nome), -1))
            if h.get("sem_scan"):
                sub = f"{h.get('ip', '')} · no scan"
            else:
                svcs = " ".join(f"{p.get('porta')}/{p.get('servico', '')}" for p in (h.get("portas") or [])[:3])
                sub = ((h.get("ip", "") + " " + svcs).strip() if h.get("nome") else svcs)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            box.set_size_request(200, -1)
            box.set_margin_start(8)
            box.set_margin_end(8)
            box.set_margin_top(6)
            box.set_margin_bottom(6)
            l1 = Gtk.Label(xalign=0)
            l1.set_markup(titulo_m)
            l1.set_size_request(190, -1)
            l1.set_ellipsize(Pango.EllipsizeMode.END)
            box.append(l1)
            l2 = Gtk.Label(label=sub or "", xalign=0)
            l2.add_css_class("spook-note")
            l2.set_size_request(190, -1)
            l2.set_ellipsize(Pango.EllipsizeMode.END)
            box.append(l2)
            btn = Gtk.Button(child=box)
            btn.add_css_class("radar-device")
            if h.get("sem_scan"):
                prov = Gtk.CssProvider()
                prov.load_from_data(b"button.radar-device { border: 1px dashed #90A4AE; }")
                btn.get_style_context().add_provider(prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            btn.connect("clicked", lambda _b, ip=h.get("ip", ""): self._radar_open_host(ip))
            flow.append(btn)

    def _radar_reconstruir_findings(self, resumo):
        u = self._radar_u
        st = self._radar_state
        cont = resumo.get("findings_por_sev") or {}
        todos = resumo.get("findings") or []
        self._clear(u["chips"])
        _sev_disp = {"TODAS": "ALL", "Crítico": "Critical", "Alto": "High",
                     "Médio": "Medium", "Baixo": "Low", "Info": "Info"}
        for sev in ("TODAS", "Crítico", "Alto", "Médio", "Baixo", "Info"):
            n = len(todos) if sev == "TODAS" else int(cont.get(sev, 0))
            b = Gtk.Button(label=f"{_sev_disp.get(sev, sev)} ({n})")
            b.add_css_class("spook-tab-on" if st.get("sev") == sev else "spook-tab")
            b.connect("clicked", lambda _b, s=sev: self._radar_set_sev(s))
            u["chips"].append(b)
        lb = u["findings_lb"]
        self._radar_limpar_lista(lb)
        u["finding_bases"] = []
        lista = todos if st.get("sev") == "TODAS" else [f for f in todos if f.get("sev") == st.get("sev")]
        _q = (st.get("q") or "").strip().lower()
        if _q:
            lista = [f for f in lista if _q in ((f.get("titulo", "") + " " + f.get("alvo", "") + " " + f.get("detalhe", "")).lower())]
        u["finding_itens"] = lista
        for f in lista:
            cor = self._RADAR_CORES_SEV.get(f.get("sev", ""), "#90A4AE")
            pill = '<span foreground="%s"><b>[%s]</b></span>' % (
                cor, GLib.markup_escape_text(str({"Crítico": "Critical", "Alto": "High", "Médio": "Medium", "Baixo": "Low", "Info": "Info"}.get(f.get("sev", ""), f.get("sev", "?"))), -1))
            rot_est, cor_est = self._RADAR_TRIAGEM.get(self._radar_estado_finding(f), ("NEW", "#5CE1E6"))
            estado_tag = '<span foreground="%s">[%s]</span>' % (cor_est, rot_est)
            txt = "%s %s <b>%s</b> — %s: %s" % (
                pill, estado_tag, GLib.markup_escape_text(str(f.get("titulo", "")), -1),
                GLib.markup_escape_text(str(f.get("alvo", "")), -1),
                GLib.markup_escape_text(str(f.get("detalhe", "")), -1))
            row = Gtk.ListBoxRow()
            _boxf = self._radar_linha([(txt, {"markup": True, "hexpand": True, "ellipsize": True})])
            _icf = Gtk.Label()
            _icf.set_markup('<span font_family="Material Symbols Rounded" foreground="%s">%s</span>' % (cor, chr(0xE002)))
            _boxf.prepend(_icf)
            row.set_child(_boxf)
            lb.append(row)
            u["finding_bases"].append(f.get("evidencia") or "")
        if not lista:
            row = Gtk.ListBoxRow()
            row.set_child(self._radar_linha([("No findings for this filter.", {})]))
            lb.append(row)
            u["finding_bases"].append("")
        try:
            u["donut"].queue_draw()
        except Exception:
            pass

    def _radar_set_sev(self, sev):
        self._radar_state["sev"] = sev
        if self._radar_summary:
            self._radar_reconstruir_findings(self._radar_summary)

    def _radar_ativar_finding(self, row):
        try:
            idx = row.get_index()
            base = (self._radar_u.get("finding_bases") or [])[idx]
        except Exception:
            base = ""
        if base:
            self._radar_open_report(base)

    def _radar_reconstruir_invest(self, resumo):
        box = self._radar_u["invest_box"]
        self._clear(box)
        invs = resumo.get("investigacoes") or []
        if not invs:
            box.append(Gtk.Label(label="No investigations yet — use the Investigation field in the Scans tab.", xalign=0))
            return
        for inv in invs:
            cor = self._radar_hex(inv.get("nome", ""))
            txt = '<span foreground="%s">●</span> <b>%s</b> — %s scan(s) · %s · last %s' % (
                cor, GLib.markup_escape_text(str(inv.get("nome", "")), -1), inv.get("total", 0),
                GLib.markup_escape_text(", ".join(inv.get("perfis") or []), -1),
                GLib.markup_escape_text(str(inv.get("ultimo", "")), -1))
            lbl = Gtk.Label(xalign=0, wrap=True)
            lbl.set_markup(txt)
            btn = Gtk.Button(child=lbl)
            btn.connect("clicked", lambda _b, n=inv.get("nome", ""): self._radar_filtrar_inv(n))
            box.append(btn)

    def _radar_filtrar_inv(self, nome):
        self._radar_state["inv"] = nome
        self._radar_state["offset"] = 0
        u = self._radar_u
        try:
            modelo = u.get("inv_modelo")
            dd = u.get("inv_dd")
            for i in range(modelo.get_n_items()):
                if (modelo.get_string(i) or "") == nome:
                    dd.set_selected(i)
                    break
        except Exception:
            pass
        self._radar_refresh()
        self._radar_ir_para(u.get("sec_reports"))

    def _radar_header_data(self, row, _before, _user=None):
        try:
            datas = (self._radar_u or {}).get("report_dates") or []
            idx = row.get_index()
            if idx < 0 or idx >= len(datas):
                return
            if idx > 0 and datas[idx] == datas[idx - 1]:
                row.set_header(None)
                return
            hoje = datetime.datetime.now().strftime("%d/%m/%Y")
            ontem = (datetime.datetime.now() - datetime.timedelta(days=1)).strftime("%d/%m/%Y")
            rotulo = "Today" if datas[idx] == hoje else ("Yesterday" if datas[idx] == ontem else datas[idx])
            lbl = Gtk.Label(label=rotulo, xalign=0)
            lbl.add_css_class("radar-title")
            lbl.set_margin_start(8)
            lbl.set_margin_top(6)
            lbl.set_margin_bottom(2)
            row.set_header(lbl)
        except Exception:
            pass

    def _radar_reconstruir_pins(self):
        box = (getattr(self, "_radar_u", {}) or {}).get("pinned_box")
        if box is None:
            return
        self._clear(box)
        pins = getattr(self, "_radar_pins", {}) or {}
        if not pins:
            box.append(Gtk.Label(label="No pinned reports yet — open a report and press Pin.", xalign=0))
            return
        for base, meta in pins.items():
            meta = meta or {}
            txt = "★ %s — %s (%s)" % (meta.get("perfil", "Report"), meta.get("alvo", ""), meta.get("data", ""))
            b = Gtk.Button(label=txt.strip())
            b.add_css_class("radar-btn")
            b.connect("clicked", lambda _b, bs=base: self._radar_open_report(bs))
            box.append(b)

    def _radar_reconstruir_reports(self, reports):
        u = self._radar_u
        st = self._radar_state
        lb = u["reports_lb"]
        self._radar_limpar_lista(lb)
        itens = reports.get("itens") or []
        self._radar_report_bases = []
        u["report_dates"] = []
        _pins = getattr(self, "_radar_pins", {}) or {}
        for r in itens:
            cor = self._radar_hex(r.get("perfil", ""))
            perfil_m = '<span foreground="%s"><b>%s</b></span>' % (
                cor, GLib.markup_escape_text(str(r.get("perfil", "")), -1))
            inv_txt = ""
            if r.get("investigacao"):
                inv_txt = '<span foreground="%s">●</span> %s' % (
                    self._radar_hex(r["investigacao"]),
                    GLib.markup_escape_text(str(r["investigacao"]), -1))
            row = Gtk.ListBoxRow()
            row.set_child(self._radar_linha([
                ((("★ " if r.get("base") in _pins else "") + self._radar_relativo(r.get("data", ""))), {"tooltip": r.get("data", ""), "width": 78}),
                (perfil_m, {"markup": True, "width": 150, "ellipsize": True}),
                (str(r.get("alvo", "")), {"width": 230, "ellipsize": True}),
                (inv_txt, {"markup": True, "width": 170, "ellipsize": True}),
                (str(r.get("host_exec", "")), {"width": 110, "ellipsize": True}),
                (str(r.get("portas_abertas", 0)), {"width": 44}),
            ]))
            self._radar_report_bases.append(r.get("base", ""))
            u["report_dates"].append(str(r.get("data", ""))[:10])
            lb.append(row)
        if not itens:
            row = Gtk.ListBoxRow()
            row.set_child(self._radar_linha([("No reports for this filter.", {})]))
            lb.append(row)
            self._radar_report_bases.append("")
        total = int(reports.get("total", 0))
        off = int(st.get("offset", 0))
        ini = off + 1 if total else 0
        fim = off + len(itens)
        u["reports_info"].set_text(f"{ini}–{fim} of {total}")
        u["btn_prev"].set_sensitive(off > 0)
        u["btn_next"].set_sensitive(fim < total)

    def _radar_ativar_report(self, row):
        try:
            base = (self._radar_report_bases or [])[row.get_index()]
        except Exception:
            base = ""
        if base:
            self._radar_open_report(base)

    def _radar_desenhar_barra(self, _area, cr, w, h, dados=None):
        if cairo is None:
            return
        frac, hexcor = dados or (0.0, "#5CE1E6")
        cr.set_source_rgba(0.165, 0.153, 0.212, 1.0)
        try:
            cr.round_rectangle(0, 2, w, h - 4, 4)
        except Exception:
            cr.rectangle(0, 2, w, h - 4)
        cr.fill()
        if frac > 0:
            hx = str(hexcor).lstrip("#")
            try:
                cr.set_source_rgba(int(hx[0:2], 16) / 255, int(hx[2:4], 16) / 255,
                                   int(hx[4:6], 16) / 255, 1.0)
            except Exception:
                cr.set_source_rgba(0.36, 0.88, 0.90, 1.0)
            try:
                cr.round_rectangle(0, 2, max(h - 4, w * frac), h - 4, 4)
            except Exception:
                cr.rectangle(0, 2, w * frac, h - 4)
            cr.fill()

    def _radar_reconstruir_barras(self, destino, itens, chave):
        self._clear(destino)
        if not itens:
            destino.append(Gtk.Label(label="no data", xalign=0))
            return
        mx = max((int(i.get("total", 0)) for i in itens), default=0) or 1
        for item in itens:
            nome = str(item.get(chave, "?"))
            total = int(item.get("total", 0))
            caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            topo = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            l1 = Gtk.Label(label=nome, xalign=0)
            l1.set_hexpand(True)
            l1.set_tooltip_text(nome)
            l2 = Gtk.Label(label=str(total))
            topo.append(l1)
            topo.append(l2)
            barra = Gtk.DrawingArea()
            barra.set_content_height(8)
            barra.set_hexpand(True)
            barra.set_draw_func(self._radar_desenhar_barra, (total / mx, self._radar_cor_hex(nome)))
            caixa.append(topo)
            caixa.append(barra)
            destino.append(caixa)

    def _radar_reconstruir_hosts(self, resumo):
        u = self._radar_u
        lb = u["hosts_lb"]
        self._radar_limpar_lista(lb)
        u["host_ips"] = []
        for h in resumo.get("hosts") or []:
            ip_txt = str(h.get("ip", ""))
            cor = self._RADAR_CORES_TIPO.get(h.get("tipo", "host"), "#90A4AE")
            ip_m = '<span font_family="monospace"><b>%s</b></span>' % GLib.markup_escape_text(ip_txt, -1)
            if h.get("nome"):
                ip_m += ' <span color="#7C8A99">(%s)</span>' % GLib.markup_escape_text(str(h["nome"]), -1)
            _tags_h = self._radar_tags_do(ip_txt)
            if _tags_h:
                ip_m += ' <span color="#FFC400">%s</span>' % GLib.markup_escape_text(
                    " ".join("#" + t for t in _tags_h[:3]), -1)
            if h.get("sem_scan"):
                ip_m += ' <span color="#90A4AE"><i>no scan</i></span>'
            portas = " · ".join(f"{p.get('porta')}/{p.get('proto')} {p.get('servico', '')}"
                                 for p in (h.get("portas") or []))
            row = Gtk.ListBoxRow()
            box = self._radar_linha([
                (ip_m, {"markup": True, "width": 230}),
                (self._radar_relativo(h.get("ultimo", "")), {"tooltip": h.get("ultimo", ""), "width": 80}),
                (str(h.get("scans", 0)), {"width": 44}),
                (portas, {"hexpand": True, "wrap": True}),
            ])
            dot = Gtk.Label(xalign=0)
            dot.set_markup('<span font_family="Material Symbols Rounded" foreground="%s" size="17000">%s</span>' % (
                cor, chr(self._RADAR_GLYPH_TIPO.get(h.get("tipo", "host"), 0xE1B0))))
            box.prepend(dot)
            row.set_child(box)
            lb.append(row)
            u["host_ips"].append(ip_txt)
        if not (resumo.get("hosts") or []):
            row = Gtk.ListBoxRow()
            row.set_child(self._radar_linha([("no hosts recorded", {})]))
            lb.append(row)
            u["host_ips"].append("")

    def _radar_ativar_host(self, row):
        try:
            ip = (self._radar_u.get("host_ips") or [])[row.get_index()]
        except Exception:
            ip = ""
        if ip:
            self._radar_open_host(ip)

    def _radar_desenhar_donut(self, _area, cr, w, h, _user=None):
        if cairo is None:
            return
        cont = (getattr(self, "_radar_summary", None) or {}).get("findings_por_sev") or {}
        total = sum(int(cont.get(s, 0)) for s in self._RADAR_CORES_SEV)
        cx, cy, raio = w / 2.0, h / 2.0, min(w, h) / 2.0 - 8
        cr.set_source_rgba(0.12, 0.16, 0.21, 1.0)
        cr.set_line_width(15)
        cr.arc(cx, cy, raio, 0, 6.2832)
        cr.stroke()
        if not total:
            return
        ini = -1.5708
        for sev, cor in self._RADAR_CORES_SEV.items():
            n = int(cont.get(sev, 0))
            if not n:
                continue
            hexv = cor.lstrip("#")
            cr.set_source_rgba(int(hexv[0:2], 16) / 255, int(hexv[2:4], 16) / 255,
                               int(hexv[4:6], 16) / 255, 1.0)
            cr.set_line_width(15)
            fim = ini + 6.2832 * n / total
            cr.arc(cx, cy, raio, ini, fim)
            cr.stroke()
            ini = fim
        cr.set_source_rgba(0.91, 0.89, 0.96, 1.0)
        cr.select_font_face("Sans", 0, 1)
        cr.set_font_size(20)
        txt = str(total)
        ext = cr.text_extents(txt)
        cr.move_to(cx - ext.width / 2, cy + ext.height / 2)
        cr.show_text(txt)

    def _radar_desenhar_hist(self, _area, cr, w, h, _user=None):
        if cairo is None:
            return
        dados = getattr(self, "_radar_hist_data", []) or []
        base_y = h - 18
        cr.set_source_rgba(0.49, 0.54, 0.60, 1.0)
        cr.set_line_width(1)
        cr.move_to(0, base_y)
        cr.line_to(w, base_y)
        cr.stroke()
        if not dados:
            return
        mx = max((int(d.get("total", 0)) for d in dados), default=0) or 1
        tipo = (getattr(self, "_radar_state", {}) or {}).get("hist", "barras")
        if tipo == "area" and len(dados) > 1:
            pts = []
            passo = w / float(len(dados) - 1)
            for i, d in enumerate(dados):
                x = i * passo
                y = base_y - (int(d.get("total", 0)) / mx) * (h - 34)
                pts.append((x, y))
            cr.move_to(0, base_y)
            for x, y in pts:
                cr.line_to(x, y)
            cr.line_to(w, base_y)
            cr.close_path()
            cr.set_source_rgba(0.0, 0.78, 0.33, 0.18)
            cr.fill()
            cr.move_to(pts[0][0], pts[0][1])
            for x, y in pts[1:]:
                cr.line_to(x, y)
            cr.set_source_rgba(0.0, 0.78, 0.33, 1.0)
            cr.set_line_width(2.5)
            cr.stroke()
            for x, y in pts:
                cr.set_source_rgba(0.0, 0.78, 0.33, 1.0)
                cr.arc(x, y, 3, 0, 6.2832)
                cr.fill()
        else:
            larg = max(2.0, w / float(len(dados)))
            cr.set_source_rgba(0.0, 0.78, 0.33, 0.9)
            for i, d in enumerate(dados):
                bh = (int(d.get("total", 0)) / mx) * (h - 34)
                cr.rectangle(i * larg + 1, base_y - bh, max(1.0, larg - 2), bh)
                cr.fill()
        cr.set_source_rgba(0.49, 0.54, 0.60, 1.0)
        cr.select_font_face("Sans", 0, 0)
        cr.set_font_size(10)
        cr.move_to(2, h - 5)
        cr.show_text(str(dados[0].get("dia", ""))[5:])
        rot = str(dados[-1].get("dia", ""))[5:]
        ext = cr.text_extents(rot)
        cr.move_to(w - ext.width - 2, h - 5)
        cr.show_text(rot)

    def _radar_janela(self, titulo, conteudo, largura=680, altura=560):
        win = Gtk.Window(title=titulo, transient_for=self.janela, modal=True)
        win.set_default_size(largura, altura)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        vbox.add_css_class("spook-root")
        vbox.set_margin_start(12)
        vbox.set_margin_end(12)
        vbox.set_margin_top(10)
        vbox.set_margin_bottom(10)
        vbox.append(conteudo)
        btn_fechar = Gtk.Button(label="Close")
        btn_fechar.add_css_class("radar-btn")
        btn_fechar.connect("clicked", lambda _b, j=win: j.destroy())
        vbox.append(btn_fechar)
        win.set_child(vbox)
        esc = Gtk.EventControllerKey()
        esc.connect("key-pressed", lambda *_a, j=win: (j.destroy(), True)[1])
        win.add_controller(esc)
        wins = getattr(self, "_radar_wins", None)
        if wins is None:
            self._radar_wins = wins = []
        wins.append(win)
        win.connect("destroy", lambda _w, j=win: wins.remove(j) if j in wins else None)
        win.present()
        return win

    def _radar_open_host(self, ip):
        self._radar_status(f"Loading host {ip}…")

        def _busca():
            try:
                dados = self._radar_get_json("api/host?ip=" + urllib.parse.quote(str(ip)))
            except Exception as e:
                dados = {"erro": str(e)}
            GLib.idle_add(self._radar_mostrar_host, dados, str(ip))

        threading.Thread(target=_busca, daemon=True).start()

    def _radar_mostrar_host(self, d, ip):
        if d.get("erro"):
            lbl = Gtk.Label(label=f"Host {ip}: {d.get('erro')}", xalign=0, wrap=True)
            self._radar_janela(f"RADAR — {ip}", lbl, 480, 180)
            return False
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        nome = d.get("nome") or ip
        titulo = Gtk.Label(label=f"{nome} · {ip} ({d.get('tipo', 'host')})", xalign=0)
        titulo.add_css_class("spook-section-title")
        box.append(titulo)
        if d.get("sem_scan"):
            meta = Gtk.Label(label="Discovered on the LAN, no scan yet. "
                                   "Run a scan (e.g. LIVE HOST) to populate ports and history.", xalign=0, wrap=True)
        else:
            meta = Gtk.Label(label=f"First scan: {d.get('primeiro') or '—'} · Last scan: {d.get('ultimo') or '—'} · "
                                   f"Scans involving: {d.get('scans', 0)}", xalign=0, wrap=True)
        meta.add_css_class("spook-note")
        box.append(meta)
        rot_tags = Gtk.Label(label="TAGS", xalign=0)
        rot_tags.add_css_class("spook-card-title")
        box.append(rot_tags)
        tags_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        entry_tag = Gtk.Entry()
        entry_tag.set_placeholder_text("e.g.: router, my phone, critical")
        entry_tag.set_size_request(220, -1)
        btn_tag = Gtk.Button(label="Add tag")
        btn_tag.add_css_class("radar-btn")

        def _render_tags():
            self._clear(tags_box)
            atuais = self._radar_tags_do(ip)
            if not atuais:
                tags_box.append(Gtk.Label(label="no tags", xalign=0))
                return
            for t in atuais:
                b = Gtk.Button(label=f"{t} ×")
                b.add_css_class("radar-btn")
                b.connect("clicked", lambda _b, tt=t: _remover_tag(tt))
                tags_box.append(b)

        def _remover_tag(t):
            self._radar_del_tag(ip, t)
            _render_tags()
            self._radar_refresh()

        def _adicionar_tag(_b=None):
            if self._radar_add_tag(ip, entry_tag.get_text()):
                entry_tag.set_text("")
                _render_tags()
                self._radar_refresh()

        btn_tag.connect("clicked", _adicionar_tag)
        entry_tag.connect("activate", _adicionar_tag)
        linha_tags = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        linha_tags.append(entry_tag)
        linha_tags.append(btn_tag)
        _render_tags()
        box.append(tags_box)
        box.append(linha_tags)
        rot_scan = Gtk.Label(label="SCAN THIS HOST", xalign=0)
        rot_scan.add_css_class("spook-card-title")
        box.append(rot_scan)
        linha_scan = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_copia_ip = self._btn_icone(chr(0xE14D), "Copy IP", horizontal=True)
        btn_copia_ip.add_css_class("radar-btn")
        btn_copia_ip.connect("clicked", lambda _b: self._radar_copiar(ip, f"Copied IP {ip}"))
        linha_scan.append(btn_copia_ip)
        btn_cmp = Gtk.Button(label="Compare…")
        btn_cmp.add_css_class("radar-btn")
        btn_cmp.connect("clicked", lambda _b: self._radar_choose_compare(ip))
        linha_scan.append(btn_cmp)
        btn_copia_resumo = Gtk.Button(label="Copy summary")
        btn_copia_resumo.add_css_class("radar-btn")

        def _copia_resumo(_b):
            _linhas = [f"{nome} ({ip}) — {d.get('tipo', 'host')}",
                       f"Scans: {d.get('scans', 0)} · First: {d.get('primeiro') or '—'} · Last: {d.get('ultimo') or '—'}",
                       "Open ports:"]
            _linhas += [f"  {p.get('porta')}/{p.get('proto')} {p.get('servico', '')} {p.get('versao', '')}".strip()
                        for p in (d.get("portas") or [])]
            self._radar_copiar(chr(10).join(_linhas), "Host summary copied")

        btn_copia_resumo.connect("clicked", _copia_resumo)
        linha_scan.append(btn_copia_resumo)
        btn_filtra_host = Gtk.Button(label="Filter reports")
        btn_filtra_host.add_css_class("radar-btn")

        def _filtra_host(_b):
            try:
                self._radar_u["host_entry"].set_text(str(ip))
            except Exception:
                pass
            self._radar_state["host"] = str(ip)
            self._radar_state["offset"] = 0
            self._radar_refresh()

        btn_filtra_host.connect("clicked", _filtra_host)
        linha_scan.append(btn_filtra_host)
        for _nome, _cmd, _desc in (
                ("COMMON PORTS", "nmap -sT --top-ports 100 {alvo}", "Top 100 TCP ports"),
                ("SERVICE SCAN", "nmap -sT -sV --top-ports 100 {alvo}", "Service versions on common ports"),
                ("COMPLETE SCAN", "nmap -sC -sV {alvo}", "Default scripts + version detection"),
                ("FULL PORTS", "nmap -p- --min-rate 3000 {alvo}", "All 65535 TCP ports")):
            _perfil = {"nome": _nome, "desc": _desc, "cmd": _cmd, "alvo": True,
                       "portas": False, "alvo_padrao": ip}
            _btn = Gtk.Button(label=_nome.title())
            _btn.add_css_class("radar-btn")
            _btn.connect("clicked", lambda _b, pf=_perfil: self._radar_scan_host(pf))
            linha_scan.append(_btn)
        box.append(linha_scan)
        rot = Gtk.Label(label="OPEN PORTS", xalign=0)
        rot.add_css_class("spook-card-title")
        box.append(rot)
        portas = d.get("portas") or []
        if portas:
            for p in portas:
                txt = f"{p.get('porta')}/{p.get('proto')}  {p.get('servico', '')}  {p.get('versao', '')}".strip()
                if p.get("desde"):
                    txt += f"   (since {p['desde']})"
                sens = self._radar_porta_sensivel(f"{p.get('porta')}/{p.get('proto')}")
                if sens:
                    txt += "   SENSITIVE"
                lbl = Gtk.Label(label=txt, xalign=0, wrap=True)
                lbl.set_markup('%s<span font_family="monospace">%s</span>' % (
                    '<span foreground="#FF5C6C"><b>[!]</b></span> ' if sens else "",
                    GLib.markup_escape_text(txt, -1)))
                if p.get("base"):
                    b = Gtk.Button(child=lbl)
                    b.connect("clicked", lambda _bt, base=p["base"]: self._radar_open_report(base))
                    box.append(b)
                else:
                    box.append(lbl)
        else:
            box.append(Gtk.Label(label="No open ports recorded.", xalign=0))
        rot_mud = Gtk.Label(label="PORT CHANGES (full scans)", xalign=0)
        rot_mud.add_css_class("spook-card-title")
        box.append(rot_mud)
        _mudancas = d.get("mudancas") or []
        if _mudancas:
            for _m in _mudancas:
                _prefixo = f"{_m.get('data', '')} {_m.get('perfil', '')}: "
                _partes = []
                if _m.get("abertas"):
                    _partes.append("+ " + ", ".join(
                        ('<span foreground="#FF5C6C"><b>%s</b></span>' % GLib.markup_escape_text(p, -1))
                        if self._radar_porta_sensivel(p) else GLib.markup_escape_text(p, -1)
                        for p in _m["abertas"]))
                if _m.get("fechadas"):
                    _partes.append("- " + ", ".join(
                        GLib.markup_escape_text(p, -1) for p in _m["fechadas"]))
                _txtm = _prefixo + " · ".join(_partes)
                _lblm = Gtk.Label(xalign=0, wrap=True)
                _lblm.set_markup('<span font_family="monospace">%s%s</span>' % (
                    GLib.markup_escape_text(_prefixo, -1), " · ".join(_partes)))
                if _m.get("base"):
                    _btnm = Gtk.Button(child=_lblm)
                    _btnm.add_css_class("radar-btn")
                    _btnm.connect("clicked", lambda _b, bs=_m["base"]: self._radar_open_report(bs))
                    box.append(_btnm)
                else:
                    box.append(_lblm)
        else:
            box.append(Gtk.Label(label="No port changes recorded in full scans.", xalign=0))
        rot2 = Gtk.Label(label="RECENT REPORTS", xalign=0)
        rot2.add_css_class("spook-card-title")
        box.append(rot2)
        lb = Gtk.ListBox()
        lb.set_selection_mode(Gtk.SelectionMode.SINGLE)
        bases = []
        _pins = getattr(self, "_radar_pins", {}) or {}
        for r in d.get("recentes") or []:
            row = Gtk.ListBoxRow()
            row.set_child(self._radar_linha([
                ((("★ " if r.get("base") in _pins else "") + self._radar_relativo(r.get("data", ""))), {"tooltip": r.get("data", ""), "width": 78}),
                (str(r.get("perfil", "")), {"width": 160, "ellipsize": True}),
                (str(r.get("alvo", "")), {"width": 230, "ellipsize": True}),
                (str(r.get("portas_abertas", 0)), {"width": 44}),
            ]))
            lb.append(row)
            bases.append(r.get("base", ""))

        def _ativar(_lb, row):
            try:
                base = bases[row.get_index()]
            except Exception:
                base = ""
            if base:
                self._radar_open_report(base)

        lb.connect("row-activated", _ativar)
        if not bases:
            rot2.set_text("RECENT REPORTS — none yet for this host")
            lb.append(Gtk.ListBoxRow())
        box.append(self._scroll(lb))
        self._radar_janela(f"RADAR — {ip}", box, 680, 580)
        return False

    def _radar_open_report(self, base):
        self._radar_status(f"Loading report {base}…")

        def _busca():
            try:
                dados = self._radar_get_json("api/report?base=" + urllib.parse.quote(str(base)))
            except Exception as e:
                dados = {"erro": str(e)}
            GLib.idle_add(self._radar_mostrar_report, dados, str(base))

        threading.Thread(target=_busca, daemon=True).start()

    def _radar_mostrar_report(self, d, base):
        if d.get("erro"):
            lbl = Gtk.Label(label=f"Report {base}: {d.get('erro')}", xalign=0, wrap=True)
            self._radar_janela(f"RADAR — report", lbl, 520, 180)
            return False
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        titulo = Gtk.Label(label=f"{d.get('perfil') or 'Report'}"
                                 + (f" — {d.get('alvo')}" if d.get("alvo") else ""), xalign=0)
        titulo.add_css_class("spook-section-title")
        box.append(titulo)
        meta_txt = chr(10).join(x for x in [
            f"Date: {d.get('data', '')}",
            f"Execution host: {d.get('host_exec', '')}",
            f"Investigation: {d.get('investigacao', '')}" if d.get("investigacao") else "",
            f"Command: {d.get('comando', '')}" if d.get("comando") else "",
            f"File: {d.get('base', base)}.txt",
        ] if x)
        meta = Gtk.Label(label=meta_txt, xalign=0, wrap=True)
        meta.add_css_class("spook-note")
        box.append(meta)
        estrut = d.get("estruturado") or {}
        achados = estrut.get("findings") or []
        if achados:
            linhas = []
            for f in achados[:60]:
                if f.get("type") == "port":
                    linhas.append(f"{f.get('host', '')}:{f.get('porta')}/{f.get('proto')} "
                                  f"{f.get('servico', '')} {f.get('versao', '')}".strip())
                elif f.get("type") == "host_up":
                    linhas.append(f"host up: {f.get('host', '')}")
                elif f.get("linha"):
                    linhas.append(str(f["linha"]))
            if linhas:
                rot = Gtk.Label(label=f"STRUCTURED FINDINGS ({len(achados)})", xalign=0)
                rot.add_css_class("spook-card-title")
                box.append(rot)
                ls = Gtk.Label(label=chr(10).join(linhas), xalign=0, wrap=True)
                ls.set_markup('<span font_family="monospace">%s</span>' % GLib.markup_escape_text(chr(10).join(linhas), -1))
                box.append(ls)
        tv = Gtk.TextView()
        tv.set_editable(False)
        try:
            tv.set_monospace(True)
        except Exception:
            pass
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        tv.add_css_class("radar-text")
        tv.get_buffer().set_text(d.get("texto") or "(empty)")
        box.append(self._scroll(tv))
        acoes = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_copy = self._btn_icone(chr(0xE14D), "Copy report", horizontal=True)
        btn_copy.add_css_class("radar-btn")
        btn_copy.connect("clicked", lambda _b: self._radar_copiar(
            d.get("texto") or "", "Report copied to clipboard"))
        btn_save = self._btn_icone(chr(0xE161), "Save .txt", horizontal=True)
        btn_save.add_css_class("radar-btn-primary")

        def _salvar(_b):
            try:
                destino = Path.home() / "Downloads" / (str(d.get("base", base)) + ".txt")
                destino.parent.mkdir(parents=True, exist_ok=True)
                destino.write_text(d.get("texto") or "", encoding="utf-8")
                self._radar_status(f"Report saved to {destino}")
            except Exception as e:
                self._radar_status(f"Save failed: {e}")

        btn_save.connect("clicked", _salvar)
        btn_pin = Gtk.Button(label="★ Unpin" if base in (getattr(self, "_radar_pins", {}) or {}) else "☆ Pin")
        btn_pin.add_css_class("radar-btn")

        def _toggle_pin(_b):
            pins = getattr(self, "_radar_pins", None)
            if pins is None:
                pins = self._radar_pins = {}
            if base in pins:
                del pins[base]
                btn_pin.set_label("☆ Pin")
                self._radar_status("Report unpinned.")
            else:
                pins[base] = {"perfil": d.get("perfil", ""), "alvo": d.get("alvo", ""), "data": d.get("data", "")}
                btn_pin.set_label("★ Unpin")
                self._radar_status("Report pinned.")
                try:
                    if self._radar_u.get("sec_pinned") is not None:
                        self._radar_u["sec_pinned"].set_expanded(True)
                except Exception:
                    pass
            self._radar_salvar_pins()
            self._radar_refresh()

        btn_pin.connect("clicked", _toggle_pin)
        acoes.append(btn_pin)
        acoes.append(btn_copy)
        acoes.append(btn_save)
        box.append(acoes)
        self._radar_janela(f"RADAR — {base}", box, 780, 640)
        return False

    def _radar_open_help(self):
        txt = chr(10).join([
            "RADAR — how to read this panel",
            "",
            "Cards: overall totals (reports, devices, ports, findings, investigations).",
            "Network map: click a device for its detail (ports and its reports).",
            "Dashed border and 'no scan' badge = discovered on the LAN, no report yet.",
            "Findings: click a finding with evidence to open its source report.",
            "Investigations: click to filter the reports table by that name.",
            "Reports: click (or Enter) to read the full report in its own window.",
            "Secondary sections (map, investigations, profiles, history, services, hub)",
            "are collapsible — click a title to fold them away and free up screen space.",
            "",
            "Color legend",
            "Severity: Critical red · High orange · Medium yellow · Low cyan · Info gray.",
            "Map: gateway yellow · server cyan · notebook purple · phone green ·",
            "printer pink · generic host gray. Profile/investigation/service colors are",
            "fixed visual IDs derived from the name (recognition only, no risk meaning).",
            "",
            "Keyboard shortcuts (this tab)",
            "/  go to search                 ?  this help",
            "j / k  move in reports list    Enter or o  open selected",
            "n / p  pages                   r  refresh now",
            "a  auto-refresh (60s)          t  history chart bars/area",
            "e  export findings CSV         1-6 jump to sections (see footer)",
            "1-6  sections (see footer)     0  top · Esc  close detail windows",
            "",
            "Shortcuts do not fire while typing in the filters.",
            "All data comes from the Umbrel dashboard API over the tailnet.",
        ])
        lbl = Gtk.Label(label=txt, xalign=0, valign=Gtk.Align.START, wrap=True)
        lbl.set_selectable(True)
        self._radar_janela("RADAR — help", self._scroll(lbl), 640, 560)

    def _radar_export(self, tipo):
        def _busca():
            try:
                with urllib.request.urlopen(DASHBOARD_URL + f"api/export?tipo={tipo}", timeout=30) as r:
                    conteudo = r.read().decode("utf-8", "replace")
                destino = Path.home() / "Downloads" / f"spook-{tipo}.csv"
                destino.parent.mkdir(parents=True, exist_ok=True)
                destino.write_text(conteudo, encoding="utf-8")
                GLib.idle_add(self._radar_def_status, f"CSV saved to {destino}")
            except Exception as e:
                GLib.idle_add(self._radar_def_status, f"Failed to export CSV: {e}")

        threading.Thread(target=_busca, daemon=True).start()

    def _radar_exportar_investigacao(self):
        invs = ((getattr(self, "_radar_summary", None) or {}).get("investigacoes") or [])
        atual = (self._radar_state or {}).get("inv") or ""
        if atual:
            self._radar_gerar_md(atual)
            return
        if not invs:
            self._radar_status("No investigations to export.")
            return
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(Gtk.Label(label="Export which investigation as Markdown?", xalign=0))
        for inv in invs[:30]:
            nome = str(inv.get("nome") or "") if isinstance(inv, dict) else str(inv)
            if not nome:
                continue
            b = Gtk.Button(label=nome)
            b.add_css_class("radar-btn")
            b.connect("clicked", lambda _b, n=nome: self._radar_gerar_md(n))
            box.append(b)
        self._radar_janela("RADAR — export investigation", self._scroll(box), 520, 420)

    def _radar_pdf(self, texto, destino):
        """Gera um PDF simples (Courier 8pt) sem dependencia externa."""
        trocas = {"·": "-", "→": "->", "─": "-", "★": "*", "⚠": "!", "…": "...",
                  "≤": "<=", "≥": ">=", "“": '"', "”": '"', "‘": "'", "’": "'"}
        linhas = []
        for linha in str(texto or "").splitlines():
            for original, simples in trocas.items():
                linha = linha.replace(original, simples)
            while len(linha) > 100:
                linhas.append(linha[:100])
                linha = "    " + linha[100:]
            linhas.append(linha)
        if not linhas:
            linhas = [""]
        por_pagina = 88
        paginas = [linhas[i:i + por_pagina] for i in range(0, len(linhas), por_pagina)]
        objs = []

        def _add(corpo):
            objs.append(corpo)
            return len(objs)

        catalogo = _add(None)
        paginas_obj = _add(None)
        fonte = _add("<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>")
        kids = []
        for pagina in paginas:
            fluxo = ["BT", "/F1 8 Tf", "10 TL", "36 806 Td"]
            for linha in pagina:
                esc = linha.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
                fluxo.append("(%s) Tj T*" % esc)
            fluxo.append("ET")
            dados = "\n".join(fluxo).encode("latin-1", "replace")
            sid = _add(b"<< /Length " + str(len(dados)).encode() + b" >>\nstream\n"
                       + dados + b"\nendstream")
            pid = _add("<< /Type /Page /Parent %d 0 R /MediaBox [0 0 595 842] "
                       "/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
                       % (paginas_obj, fonte, sid))
            kids.append(pid)
        objs[catalogo - 1] = "<< /Type /Catalog /Pages %d 0 R >>" % paginas_obj
        objs[paginas_obj - 1] = "<< /Type /Pages /Kids [%s] /Count %d >>" % (
            " ".join("%d 0 R" % k for k in kids), len(kids))
        saida = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for i, obj in enumerate(objs, 1):
            offsets.append(len(saida))
            if isinstance(obj, str):
                obj = obj.encode("latin-1", "replace")
            saida += ("%d 0 obj\n" % i).encode() + obj + b"\nendobj\n"
        xref = len(saida)
        saida += ("xref\n0 %d\n" % (len(objs) + 1)).encode()
        saida += b"0000000000 65535 f \n"
        for off in offsets[1:]:
            saida += ("%010d 00000 n \n" % off).encode()
        saida += ("trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                  % (len(objs) + 1, catalogo, xref)).encode()
        try:
            destino = Path(destino)
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_bytes(bytes(saida))
            return True
        except Exception:
            return False

    def _radar_gerar_md(self, inv):
        self._radar_status(f"Building Markdown for {inv}…")

        def _busca():
            try:
                qs = urllib.parse.urlencode({"investigation": inv, "limite": 100, "offset": 0})
                reports = self._radar_get_json("api/reports?" + qs)
                blocos = []
                for r in (reports.get("itens") or [])[:50]:
                    base = r.get("base") or ""
                    try:
                        d = self._radar_get_json("api/report?base=" + urllib.parse.quote(str(base)))
                        texto = str(d.get("texto") or "")
                    except Exception as e:
                        texto = f"(failed to fetch report: {e})"
                    blocos.append((r, texto))
            except Exception as e:
                GLib.idle_add(self._radar_status, f"Export failed: {e}")
                return
            GLib.idle_add(self._radar_gravar_md, inv, blocos)

        threading.Thread(target=_busca, daemon=True).start()

    def _radar_gravar_md(self, inv, blocos):
        linhas = [f"# Investigation: {inv}", "",
                  f"Generated: {datetime.datetime.now():%Y-%m-%d %H:%M}",
                  f"Reports: {len(blocos)}", ""]
        for r, texto in blocos:
            linhas += [f"## {r.get('perfil') or '?'} · {r.get('alvo') or '?'} · {r.get('data') or ''}", "",
                       f"- Base: `{r.get('base') or ''}`"]
            if r.get("host"):
                linhas.append(f"- Host: {r['host']}")
            linhas += ["", "```", (texto or "").strip()[:60000], "```", ""]
        seguro = "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(inv))[:50] or "investigacao"
        destino = (Path.home() / "Documents" / "spook" /
                   f"investigacao_{seguro}_{datetime.datetime.now():%Y%m%d-%H%M%S}.md")
        try:
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_text("\n".join(linhas), encoding="utf-8")
            pdf = destino.with_suffix(".pdf")
            gerou_pdf = self._radar_pdf("\n".join(linhas), pdf)
            self._radar_status(f"Markdown saved to {destino}"
                               + (f" (+ PDF {pdf.name})" if gerou_pdf else ""))
        except Exception as e:
            self._radar_status(f"Failed to save Markdown: {e}")
        return False

    def _radar_ir_para(self, widget):
        if widget is None:
            return
        u = self._radar_u
        try:
            res = widget.compute_bounds(u["scroll"].get_child())
            rect = res[1] if isinstance(res, tuple) else res
            adj = u["scroll"].get_vadjustment()
            adj.set_value(max(0.0, rect.origin.y - 8))
            return
        except Exception:
            pass
        try:
            widget.grab_focus()
        except Exception:
            pass

    def _radar_tecla(self, _ctrl, keyval, _code, _state):
        try:
            u = self._radar_u
            st = self._radar_state
            if keyval == Gdk.KEY_slash:
                u["busca"].grab_focus()
                return True
            if keyval == Gdk.KEY_question:
                self._radar_open_help()
                return True
            if keyval in (Gdk.KEY_j, Gdk.KEY_k):
                lb = u["reports_lb"]
                sel = lb.get_selected_row()
                idx = sel.get_index() if sel is not None else -1
                n = len(self._radar_report_bases)
                if n:
                    idx = 0 if idx < 0 else max(0, min(n - 1, idx + (1 if keyval == Gdk.KEY_j else -1)))
                    row = lb.get_row_at_index(idx)
                    if row is not None:
                        lb.select_row(row)
                        try:
                            row.grab_focus()
                        except Exception:
                            pass
                return True
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_o):
                row = u["reports_lb"].get_selected_row()
                if row is not None:
                    self._radar_ativar_report(row)
                    return True
                return False
            if keyval == Gdk.KEY_n:
                self._radar_pagina(1)
                return True
            if keyval == Gdk.KEY_p:
                self._radar_pagina(-1)
                return True
            if keyval == Gdk.KEY_r:
                self._radar_refresh()
                return True
            if keyval == Gdk.KEY_a:
                self._radar_trocar_auto()
                return True
            if keyval == Gdk.KEY_e:
                self._radar_export("findings")
                return True
            if keyval == Gdk.KEY_t:
                self._radar_trocar_hist("area" if st.get("hist") == "barras" else "barras")
                return True
            mapa = {Gdk.KEY_1: "sec_findings", Gdk.KEY_2: "sec_reports",
                    Gdk.KEY_3: "sec_invest", Gdk.KEY_4: "sec_hist",
                    Gdk.KEY_5: "sec_hosts", Gdk.KEY_6: "sec_hub"}
            if keyval in mapa:
                self._radar_ir_para(u.get(mapa[keyval]))
                return True
            if keyval == Gdk.KEY_0:
                try:
                    u["scroll"].get_vadjustment().set_value(0)
                except Exception:
                    pass
                return True
        except Exception:
            pass
        return False
