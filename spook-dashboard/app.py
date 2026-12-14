#!/usr/bin/env python3
"""SPOOK Dashboard — painel web somente-leitura (Umbrel).

Lê os relatórios já existentes em ~/spook-relay/data/relatorios e as notas
do PAD (data/pad) e apresenta: resumo, mapa de rede, findings, histórico
e status do hub. Não escreve nada nos dados do SPOOK.
Bind padrão: IP da tailnet do Umbrel (sem exposição pública).
"""
import copy
import glob
import json
import os
import re
import shutil
import urllib.request
from collections import Counter
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BIND = os.environ.get("SPOOK_DASH_BIND", "192.0.2.10")
PORTA = int(os.environ.get("SPOOK_DASH_PORT", "8400"))
REL_DIR = Path(os.environ.get("SPOOK_RELATORIOS_DIR",
                              str(Path.home() / "spook-relay/data/relatorios")))
PAD_DIR = Path(os.environ.get("SPOOK_PAD_DIR",
                              str(Path.home() / "spook-relay/data/pad")))

RE_CAMPO = re.compile(r"^\s*(PROFILE|TARGET|DATE|HOST|COMMAND|SOURCE|INVESTIGATION)\s*:\s*(.*)$")
RE_PORTA = re.compile(r"^(\d+)/(tcp|udp)\s+open\s+(\S+)(?:\s+(.*))?$", re.M)
RE_HOSTUP = re.compile(r"scan report for (\S+)[^\n]*\nHost is up")
RE_CERT_FIM = re.compile(r"Not valid after:\s*(\d{4}-\d\d-\d\d)")
RE_CERT_CN = re.compile(r"Subject: .*commonName=([^/\s]+)")


def _data_do_relatorio(texto, arq: Path):
    m = RE_CAMPO.search(texto[:2000]) if False else None
    campo_data = ""
    for linha in texto.splitlines()[:15]:
        mm = RE_CAMPO.match(linha)
        if mm and mm.group(1) == "DATE":
            campo_data = mm.group(2).strip()
            break
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(campo_data, fmt).replace(tzinfo=None)
        except Exception:
            pass
    m = re.search(r"(\d{8})-(\d{6})", arq.name)
    if m:
        try:
            return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
        except Exception:
            pass
    return datetime.fromtimestamp(arq.stat().st_mtime)


def carregar_relatorios():
    por_base = {}
    for arq in sorted(REL_DIR.glob("*.txt")):
        por_base[arq.name.rsplit(".", 1)[0]] = arq
    relatorios = []
    for arq in por_base.values():
        try:
            texto = arq.read_text(encoding="utf-8", errors="ignore")[:2_000_000]
        except Exception:
            continue
        campos = {}
        for linha in texto.splitlines()[:15]:
            mm = RE_CAMPO.match(linha)
            if mm and mm.group(1) not in campos:
                campos[mm.group(1)] = mm.group(2).strip()
        estrut = None
        sidecar = arq.with_name(arq.name.rsplit(".", 1)[0] + ".json")
        if sidecar.is_file():
            try:
                cand = json.loads(sidecar.read_text(encoding="utf-8", errors="ignore"))
                if cand.get("schema") == 1:
                    estrut = cand
            except Exception:
                estrut = None
        if estrut:
            achados = estrut.get("findings") or []
            portas = [{"porta": f["porta"], "proto": f["proto"], "servico": f["servico"],
                       "versao": f.get("versao", ""), "host": f.get("host", "")}
                      for f in achados if f.get("type") == "port"]
            hosts_up = sorted({f["host"] for f in achados if f.get("type") == "host_up"})
            cert_fim = estrut.get("cert_fim", "")
            cert_cn = estrut.get("cert_cn", "")
            nikto = [f.get("linha", "") for f in achados if f.get("type") == "nikto"][:20]
        else:
            portas = []
            hosts_up = []
            atual = None
            for linha in texto.splitlines():
                mh = re.match(r"Nmap scan report for (?:\S+ )?(\(\d+\.\d+\.\d+\.\d+\))", linha)
                if mh:
                    atual = mh.group(1).strip("()")
                    continue
                mh = re.match(r"Nmap scan report for (\S+)", linha)
                if mh:
                    atual = mh.group(1).rstrip(")")
                    continue
                if "Host is up" in linha and atual and atual not in hosts_up:
                    hosts_up.append(atual)
                mp = RE_PORTA.match(linha.strip())
                if mp and atual:
                    portas.append({"porta": int(mp.group(1)), "proto": mp.group(2),
                                   "servico": mp.group(3), "versao": (mp.group(4) or "").strip(),
                                   "host": atual})
            certs = RE_CERT_FIM.findall(texto)
            cn = RE_CERT_CN.search(texto)
            cert_fim = certs[-1] if certs else ""
            cert_cn = cn.group(1) if cn else ""
            nikto = [l.strip() for l in texto.splitlines()
                     if l.strip().startswith("+ [")][:20]
        relatorios.append({
            "base": arq.name.rsplit(".", 1)[0],
            "perfil": campos.get("PROFILE", ""),
            "alvo": campos.get("TARGET", ""),
            "host": campos.get("HOST", ""),
            "comando": campos.get("COMMAND", ""),
            "data": _data_do_relatorio(texto, arq),
            "portas": portas,
            "hosts_up": sorted(set(hosts_up)),
            "cert_fim": cert_fim,
            "cert_cn": cert_cn,
            "nikto": nikto,
            "investigacao": ((estrut.get("investigation", "") if estrut else "") or campos.get("INVESTIGATION", "")),
        })
    relatorios.sort(key=lambda r: r["data"], reverse=True)
    return relatorios


_CACHE = {"sig": None, "relatorios": None, "agg": None}


def _assinatura():
    itens = []
    try:
        for padrao in ("*.txt", "*.json"):
            for arq in sorted(REL_DIR.glob(padrao)):
                st = arq.stat()
                itens.append((arq.name, st.st_mtime_ns, st.st_size))
    except Exception:
        pass
    return tuple(itens)


_NOMES_PADRAO = {
    "192.0.2.1": "gateway",
    "192.0.2.20": "poco-x7",
    "192.0.2.21": "umbrel",
    "192.0.2.23": "arch",
}


def _nomes_tailscale():
    mapa = dict(_NOMES_PADRAO)
    try:
        import subprocess
        out = subprocess.run(["tailscale", "status", "--json"],
                             capture_output=True, text=True, timeout=3).stdout
        d = json.loads(out)
        for node in [d.get("Self") or {}] + list((d.get("Peer") or {}).values()):
            ips = list(node.get("TailscaleIPs") or [])
            cur = (node.get("CurAddr") or "").rsplit(":", 1)[0]
            if cur:
                ips.append(cur)
            for ip in ips:
                if node.get("HostName"):
                    mapa[ip] = node["HostName"]
    except Exception:
        pass
    try:
        arq = Path(__file__).resolve().parent / "hostnames.json"
        if arq.is_file():
            mapa.update(json.load(open(arq)))
    except Exception:
        pass
    return mapa


def dados_cached():
    """Relatorios+agregado com cache por assinatura da pasta (rebuild sozinho
    quando chega/sai arquivo)."""
    sig = _assinatura()
    if _CACHE["sig"] == sig and _CACHE["agg"] is not None:
        return _CACHE["relatorios"], _CACHE["agg"]
    rel = carregar_relatorios()
    agg = agregar(rel, _nomes_tailscale())
    _CACHE.update(sig=sig, relatorios=rel, agg=agg)
    return rel, agg


def _tipo_host(ip, nome, portas):
    n = (nome or "").lower()
    if ip == "192.0.2.1" or "gateway" in n:
        return "gateway"
    if "umbrel" in n:
        return "server"
    if "arch" in n:
        return "notebook"
    if "poco" in n or "redmi" in n or "phone" in n:
        return "phone"
    conjunto = {p["porta"] for p in portas.values()}
    if conjunto & {9100, 515} or any("printer" in p["servico"] for p in portas.values()):
        return "printer"
    if 22 in conjunto and 443 in conjunto:
        return "server"
    return "host"


def _agrupar_investigacoes(relatorios):
    grupos = {}
    for rel in relatorios:
        nome = (rel.get("investigacao") or "").strip()
        if not nome:
            continue
        g = grupos.setdefault(nome, {"nome": nome, "total": 0, "ultimo": None, "perfis": set()})
        g["total"] += 1
        g["perfis"].add(rel.get("perfil") or "?")
        if g["ultimo"] is None or rel["data"] > g["ultimo"]:
            g["ultimo"] = rel["data"]
    saida = [{"nome": g["nome"], "total": g["total"],
              "ultimo": g["ultimo"].strftime("%d/%m %H:%M") if g["ultimo"] else "",
              "perfis": sorted(g["perfis"])} for g in grupos.values()]
    saida.sort(key=lambda g: g["ultimo"], reverse=True)
    return saida


def agregar(relatorios, nomes=None):
    hosts = {}
    for rel in sorted(relatorios, key=lambda r: r["data"]):
        ips = set(rel["hosts_up"])
        for p in rel["portas"]:
            if p.get("host"):
                ips.add(p["host"])
        alvos = ips
        for ip in alvos:
            h = hosts.setdefault(ip, {"ip": ip, "nome": (nomes or {}).get(ip, ""),
                                      "portas": {}, "ultimo": None})
            h["ultimo"] = rel["data"]
            for p in rel["portas"]:
                if p.get("host") and p["host"] != ip:
                    continue
                h["portas"][f"{p['porta']}/{p['proto']}"] = {
                    "porta": p["porta"], "proto": p["proto"],
                    "servico": p["servico"], "versao": p["versao"],
                    "desde": rel["data"].strftime("%d/%m %H:%M"),
                }
    findings = []
    sensiveis = {
        22: ("Baixo", "SSH exposto na LAN"),
        53: ("Info", "Servidor DNS na LAN"),
        11434: ("Médio", "API do Ollama exposta na LAN"),
        5000: ("Info", "SPOOK Relay (HTTP) na LAN"),
        2000: ("Baixo", "Porta 2000 com fingerprint duvidoso"),
    }
    for ip, h in sorted(hosts.items()):
        for chave, p in sorted(h["portas"].items()):
            if p["porta"] in sensiveis:
                sev, titulo = sensiveis[p["porta"]]
                findings.append({"sev": sev, "titulo": titulo, "alvo": f"{ip}:{p['porta']}",
                                 "detalhe": f"{p['servico']} {p['versao']}".strip(),
                                 "evidencia": ""})
            elif p["servico"] in ("unknown", "?") or p["servico"].endswith("?"):
                findings.append({"sev": "Baixo", "titulo": "Serviço não identificado",
                                 "alvo": f"{ip}:{p['porta']}",
                                 "detalhe": f"nmap reportou '{p['servico']}'", "evidencia": ""})
    hoje = datetime.now()
    certs = [(r["cert_fim"], r) for r in relatorios if r["cert_fim"]]
    if certs:
        fim_str, rel = max(certs, key=lambda x: x[0])
        try:
            fim = datetime.strptime(fim_str, "%Y-%m-%d")
            dias = (fim - hoje).days
            if dias < 0:
                findings.append({"sev": "Crítico", "titulo": "Certificado TLS expirado",
                                 "alvo": rel["cert_cn"] or rel["alvo"],
                                 "detalhe": f"Expirou em {fim_str}", "evidencia": rel["base"]})
            elif dias <= 30:
                findings.append({"sev": "Alto", "titulo": "Certificado TLS expirando",
                                 "alvo": rel["cert_cn"] or rel["alvo"],
                                 "detalhe": f"Expira em {fim_str} ({dias} dias)", "evidencia": rel["base"]})
        except Exception:
            pass
    for rel in relatorios:
        if not rel["nikto"]:
            continue
        vistos = set()
        for linha in rel["nikto"]:
            if "Suggested security header" in linha or "missing:" in linha.lower():
                msg = linha.lstrip("+ ").strip()
                if msg in vistos:
                    continue
                vistos.add(msg)
                findings.append({"sev": "Baixo", "titulo": "Header de segurança ausente",
                                 "alvo": rel["alvo"], "detalhe": msg[:160],
                                 "evidencia": rel["base"]})
        break
    ordem = {"Crítico": 0, "Alto": 1, "Médio": 2, "Baixo": 3, "Info": 4}
    findings.sort(key=lambda f: ordem.get(f["sev"], 9))
    por_dia = Counter(r["data"].strftime("%Y-%m-%d") for r in relatorios)
    dias = sorted(por_dia)[-14:]
    return {
        "hosts": [{"ip": ip, "nome": h.get("nome", ""), "tipo": _tipo_host(ip, h.get("nome", ""), h["portas"]),
                   "ultimo": h["ultimo"].strftime("%d/%m %H:%M") if h["ultimo"] else "",
                   "portas": [h["portas"][k] for k in sorted(h["portas"],
                                                             key=lambda k: int(k.split("/")[0]))]}
                  for ip, h in sorted(hosts.items())],
        "findings": findings,
        "historico": [{"dia": d, "total": por_dia[d]} for d in dias],
        "investigacoes": _agrupar_investigacoes(relatorios),
        "totais": {
            "relatorios": len(relatorios),
            "hosts": len(hosts),
            "portas_abertas": sum(len(h["portas"]) for h in hosts.values()),
            "findings": len(findings),
            "ultimo_scan": max((r["data"] for r in relatorios), default=None),
        },
    }


def _sonda(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def status():
    mem = {}
    try:
        for linha in open("/proc/meminfo"):
            k, _, v = linha.partition(":")
            mem[k] = int(v.split()[0])
    except Exception:
        pass
    disco = shutil.disk_usage("/")
    notas_scans = 0
    try:
        for arq in PAD_DIR.glob("*.json"):
            try:
                d = json.load(open(arq))
                if (d.get("pasta") or "") == "SCANS" and not d.get("removido"):
                    notas_scans += 1
            except Exception:
                continue
    except Exception:
        pass
    return {
        "umbrel_relay": _sonda("http://127.0.0.1:5000/healthz"),
        "oracle": _sonda("http://192.0.2.11:5000/healthz"),
        "arch": _sonda("http://192.0.2.12:5000/healthz"),
        "mem_pct": round(100 * (1 - mem.get("MemAvailable", 0) / max(mem.get("MemTotal", 1), 1)), 1),
        "disco_pct": round(100 * disco.used / max(disco.total, 1), 1),
        "load": [round(x, 2) for x in os.getloadavg()] if hasattr(os, "getloadavg") else [],
        "relatorios_arquivos": len(list(REL_DIR.glob("*"))) if REL_DIR.exists() else 0,
        "notas_scans_pad": notas_scans,
        "agora": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
    }


import html as _html


def _mapa_svg(hosts):
    gw = "192.0.2.1" if any(h["ip"] == "192.0.2.1" for h in hosts) else (hosts[0]["ip"] if hosts else "—")
    outros = [h for h in hosts if h["ip"] != gw]
    W, H, cx = 900, 340, 450
    partes = [f'<svg viewBox="0 0 {W} {H}" width="100%">']
    partes.append(f'<circle cx="{cx}" cy="42" r="22" fill="#10161D" stroke="#5CE1E6"/>'
                  f'<text x="{cx}" y="38" fill="#5CE1E6" font-size="11" text-anchor="middle">Internet</text>')
    partes.append(f'<line x1="{cx}" y1="64" x2="{cx}" y2="110" stroke="#00C853" stroke-width="2"/>')
    partes.append(f'<circle cx="{cx}" cy="132" r="24" fill="#0B1016" stroke="#00C853" stroke-width="2"/>'
                  f'<text x="{cx}" y="128" fill="#00C853" font-size="11" text-anchor="middle">{_html.escape(gw)}</text>'
                  f'<text x="{cx}" y="143" fill="#7C8A99" font-size="9" text-anchor="middle">Gateway</text>')
    for i, h in enumerate(outros):
        x = 70 + (W - 140) * (0.5 if len(outros) == 1 else i / (len(outros) - 1))
        y = 250
        nome = h.get("nome") or ""
        rotulo = nome if nome else h["ip"]
        svcs = " ".join(f"{p['porta']}/{p['servico']}" for p in h["portas"][:3])
        sub = (h["ip"] + " " + svcs).strip() if nome else svcs
        partes.append(f'<line x1="{cx}" y1="156" x2="{x:.0f}" y2="{y-18}" stroke="#12664A" stroke-width="2"/>')
        _icones = {"gateway": "🌐", "server": "🖥️", "notebook": "💻", "phone": "📱", "printer": "🖨️", "host": "📟"}
        partes.append(f'<text x="{x:.0f}" y="{y-26}" font-size="16" text-anchor="middle">{_icones.get(h.get("tipo", "host"), "📟")}</text>')
        partes.append(f'<circle cx="{x:.0f}" cy="{y}" r="18" fill="#0B1016" stroke="#5CE1E6"/>')
        partes.append(f'<text x="{x:.0f}" y="{y+4}" fill="#E7E3F5" font-size="10" text-anchor="middle">{_html.escape(rotulo)}</text>')
        partes.append(f'<text x="{x:.0f}" y="{y+34}" fill="#7C8A99" font-size="9" text-anchor="middle">{_html.escape(sub)}</text>')
    partes.append("</svg>")
    return "".join(partes)


def _render_inicial(agg, st):
    t = agg["totais"]
    ultimo = t["ultimo_scan"].strftime("%d/%m %H:%M") if t["ultimo_scan"] else "—"
    cards = "".join(
        f'<div class="card"><b>{_html.escape(str(v))}</b><span>{_html.escape(k)}</span></div>'
        for k, v in [("Relatórios", t["relatorios"]), ("Hosts vistos", t["hosts"]),
                     ("Portas abertas", t["portas_abertas"]), ("Findings", t["findings"]),
                     ("Último scan", ultimo)])
    if agg["findings"]:
        findings = ("<table><tr><th>Sev.</th><th>Finding</th><th>Alvo</th><th>Detalhe</th></tr>" +
                    "".join(f'<tr><td class="sev-{_html.escape(f["sev"])}">{_html.escape(f["sev"])}</td>'
                            f'<td>{_html.escape(f["titulo"])}</td><td>{_html.escape(f["alvo"])}</td>'
                            f'<td>{_html.escape(f["detalhe"])}</td></tr>' for f in agg["findings"]) + "</table>")
    else:
        findings = "Nenhum finding."
    max_hist = max([h["total"] for h in agg["historico"]] + [1])
    hist = "".join(
        f'<div><div class="bar" style="height:{round(100*h["total"]/max_hist)}px" '
        f'title="{_html.escape(h["dia"])}: {h["total"]}"></div>'
        f'<div class="dia">{_html.escape(h["dia"][5:])}</div></div>'
        for h in agg["historico"]) or "sem dados"
    hosts_html = ("<table><tr><th>IP</th><th>Último scan</th><th>Portas abertas</th></tr>" +
                  "".join(f'<tr><td>{_html.escape(h["ip"])}{" (" + _html.escape(h["nome"]) + ")" if h.get("nome") else ""}</td><td>{_html.escape(h["ultimo"])}</td><td>'
                          + _html.escape(" · ".join(f'{p["porta"]}/{p["proto"]} {p["servico"]}' for p in h["portas"]))
                          + "</td></tr>" for h in agg["hosts"]) + "</table>")
    def linha(k, v, ok):
        return f'<div>{_html.escape(k)}: <span class="{"ok" if ok else "off"}">{_html.escape(v)}</span></div>'
    status_html = (
        linha("Umbrel (este hub)", "online" if st["umbrel_relay"] else "offline", st["umbrel_relay"]) +
        linha("Oracle (réplica)", "online" if st["oracle"] else "offline", st["oracle"]) +
        linha("Arch (notebook)", "online" if st["arch"] else "offline", st["arch"]) +
        f'<div>Memória: {st["mem_pct"]}% · Disco: {st["disco_pct"]}% · Load: {", ".join(str(x) for x in st["load"])}</div>' +
        f'<div>Arquivos de relatório: {st["relatorios_arquivos"]} · Notas SCANS no PAD: {st["notas_scans_pad"]}</div>')
    invest_html = "".join(
        f'<div><b>{_html.escape(i["nome"])}</b> — {i["total"]} scan(s) · '
        f'{_html.escape(", ".join(i["perfis"]))} · último {_html.escape(i["ultimo"])}</div>'
        for i in agg.get("investigacoes") or []) or \
        "Nenhuma investigação ainda — use o campo Investigation na aba Scans."
    return {"__INVEST__": invest_html, "__AGORA__": _html.escape(st["agora"]), "__CARDS__": cards,
            "__MAPA__": _mapa_svg(agg["hosts"]), "__FINDINGS__": findings,
            "__HIST__": hist, "__HOSTS__": hosts_html, "__STATUS__": status_html}


PAGINA = """<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SPOOK Dashboard — Scans</title>
<style>
  body{background:#05070A;color:#E7E3F5;font-family:system-ui,sans-serif;margin:0;padding:16px}
  h1{color:#00C853;font-size:22px;margin:0} h2{color:#FFD400;font-size:15px;margin:18px 0 8px}
  .sub{color:#7C8A99;font-size:12px}
  .cards{display:flex;gap:10px;flex-wrap:wrap;margin-top:12px}
  .card{background:#0B1016;border:1px solid #1E2A35;border-radius:8px;padding:12px 16px;min-width:130px}
  .card b{display:block;font-size:26px;color:#00C853} .card span{color:#7C8A99;font-size:12px}
  .box{background:#0B1016;border:1px solid #1E2A35;border-radius:8px;padding:12px;margin-top:10px}
  table{border-collapse:collapse;width:100%;font-size:13px} th,td{padding:5px 8px;text-align:left;border-bottom:1px solid #1E2A35}
  .sev-Crítico{color:#FF3B3B;font-weight:700}.sev-Alto{color:#FF6B4A;font-weight:700}
  .sev-Médio{color:#FFC400;font-weight:700}.sev-Baixo{color:#5CE1E6}.sev-Info{color:#7C8A99}
  .bars{display:flex;align-items:flex-end;gap:4px;height:110px}
  .bar{background:#00C853;min-width:14px;border-radius:3px 3px 0 0}
  .dia{font-size:9px;color:#7C8A99;transform:rotate(-45deg);transform-origin:top left}
  .ok{color:#00C853}.off{color:#FF3B3B}
</style></head><body>
<h1>SPOOK Dashboard</h1>
<div class="sub">Módulo Scans — somente leitura · atualizado <span id="agora">__AGORA__</span></div>
<div class="cards" id="cards">__CARDS__</div>
<h2>Mapa de rede</h2><div class="box" id="mapa">__MAPA__</div>
<h2>Findings</h2><div class="box" id="findings">__FINDINGS__</div>
<h2>Investigações</h2><div class="box" id="invest">__INVEST__</div>
<h2>Histórico de scans</h2><div class="box"><div class="bars" id="hist">__HIST__</div></div>
<h2>Hosts e portas (estado mais recente)</h2><div class="box" id="hosts">__HOSTS__</div>
<h2>Estado do hub</h2><div class="box" id="status">__STATUS__</div>
<script>
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(p){ const r = await fetch(p); return r.json(); }
async function renderDash() {
  const [resumo, st] = await Promise.all([api('/api/summary'), api('/api/status')]);
  document.getElementById('agora').textContent = st.agora;
  const t = resumo.totais;
  document.getElementById('cards').innerHTML =
    [['Relatórios', t.relatorios], ['Hosts vistos', t.hosts],
     ['Portas abertas', t.portas_abertas], ['Findings', t.findings],
     ['Último scan', t.ultimo_scan || '—']]
    .map(([k,v]) => `<div class="card"><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join('');
  // Mapa: internet -> gateway -> hosts
  const hosts = resumo.hosts;
  const gw = hosts.some(h => h.ip === '192.0.2.1') ? '192.0.2.1' : (hosts[0]?.ip || '—');
  const outros = hosts.filter(h => h.ip !== gw);
  const W = 900, H = 340, cx = W/2;
  let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%">`;
  svg += `<circle cx="${cx}" cy="42" r="22" fill="#10161D" stroke="#5CE1E6"/><text x="${cx}" y="38" fill="#5CE1E6" font-size="11" text-anchor="middle">Internet</text>`;
  svg += `<line x1="${cx}" y1="64" x2="${cx}" y2="110" stroke="#00C853" stroke-width="2"/>`;
  svg += `<circle cx="${cx}" cy="132" r="24" fill="#0B1016" stroke="#00C853" stroke-width="2"/><text x="${cx}" y="128" fill="#00C853" font-size="11" text-anchor="middle">${esc(gw)}</text><text x="${cx}" y="143" fill="#7C8A99" font-size="9" text-anchor="middle">Gateway</text>`;
  outros.forEach((h,i) => {
    const x = 70 + (W-140) * (outros.length === 1 ? .5 : i/(outros.length-1));
    const y = 250;
    svg += `<line x1="${cx}" y1="156" x2="${x}" y2="${y-18}" stroke="#12664A" stroke-width="2"/>`;
    svg += `<circle cx="${x}" cy="${y}" r="18" fill="#0B1016" stroke="#5CE1E6"/>`;
    svg += `<text x="${x}" y="${y+4}" fill="#E7E3F5" font-size="10" text-anchor="middle">${esc(h.nome || h.ip)}</text>`;
    const ICONS = {gateway:'🌐', server:'🖥️', notebook:'💻', phone:'📱', printer:'🖨️', host:'📟'};
    svg += `<text x="${x}" y="${y-26}" font-size="16" text-anchor="middle">${ICONS[h.tipo] || '📟'}</text>`;
    const svcs = h.portas.slice(0,3).map(p => p.porta+'/'+p.servico).join(' ');
    const sub = h.nome ? h.ip + ' ' + svcs : svcs;
    svg += `<text x="${x}" y="${y+34}" fill="#7C8A99" font-size="9" text-anchor="middle">${esc(sub)}</text>`;
  });
  svg += '</svg>';
  document.getElementById('mapa').innerHTML = svg;
  document.getElementById('findings').innerHTML = resumo.findings.length
    ? '<table><tr><th>Sev.</th><th>Finding</th><th>Alvo</th><th>Detalhe</th></tr>' +
      resumo.findings.map(f => `<tr><td class="sev-${esc(f.sev)}">${esc(f.sev)}</td><td>${esc(f.titulo)}</td><td>${esc(f.alvo)}</td><td>${esc(f.detalhe)}</td></tr>`).join('') + '</table>'
    : 'Nenhum finding.';
  const invEl = document.getElementById('invest');
  if (invEl) invEl.innerHTML = resumo.investigacoes?.length
    ? resumo.investigacoes.map(i => `<div><b>${esc(i.nome)}</b> — ${i.total} scan(s) · ${esc(i.perfis.join(', '))} · último ${esc(i.ultimo)}</div>`).join('')
    : 'Nenhuma investigação ainda — use o campo Investigation na aba Scans.';
  const max = Math.max(1, ...resumo.historico.map(h => h.total));
  document.getElementById('hist').innerHTML = resumo.historico.map(h =>
    `<div><div class="bar" style="height:${Math.round(100*h.total/max)}px" title="${esc(h.dia)}: ${h.total}"></div><div class="dia">${esc(h.dia.slice(5))}</div></div>`).join('') || 'sem dados';
  document.getElementById('hosts').innerHTML = '<table><tr><th>IP</th><th>Último scan</th><th>Portas abertas</th></tr>' +
    hosts.map(h => `<tr><td>${esc(h.ip)}${h.nome ? ' (' + esc(h.nome) + ')' : ''}</td><td>${esc(h.ultimo)}</td><td>${h.portas.map(p => p.porta + '/' + p.proto + ' ' + esc(p.servico)).join(' · ')}</td></tr>`).join('') + '</table>';
  const linha = (k,v,ok) => `<div>${esc(k)}: <span class="${ok?'ok':'off'}">${esc(v)}</span></div>`;
  document.getElementById('status').innerHTML =
    linha('Umbrel (este hub)', st.umbrel_relay ? 'online' : 'offline', st.umbrel_relay) +
    linha('Oracle (réplica)', st.oracle ? 'online' : 'offline', st.oracle) +
    linha('Arch (notebook)', st.arch ? 'online' : 'offline', st.arch) +
    `<div>Memória: ${st.mem_pct}% · Disco: ${st.disco_pct}% · Load: ${st.load.join(', ')}</div>` +
    `<div>Arquivos de relatório: ${st.relatorios_arquivos} · Notas SCANS no PAD: ${st.notas_scans_pad}</div>`;
}
renderDash();
setInterval(renderDash, 60000);
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj):
        corpo = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        caminho = self.path.rstrip("/") or "/"
        try:
            if caminho == "/":
                agg0 = copy.deepcopy(dados_cached()[1])
                pagina = PAGINA
                for token, valor in _render_inicial(agg0, status()).items():
                    pagina = pagina.replace(token, valor)
                corpo = pagina.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)
            elif caminho == "/api/summary":
                agg = copy.deepcopy(dados_cached()[1])
                agg["totais"]["ultimo_scan"] = (
                    agg["totais"]["ultimo_scan"].strftime("%d/%m %H:%M")
                    if agg["totais"]["ultimo_scan"] else "")
                self._json(agg)
            elif caminho == "/api/status":
                self._json(status())
            else:
                self._json({"erro": "rota inexistente"})
        except Exception as e:
            self._json({"erro": str(e)})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer((BIND, PORTA), Handler).serve_forever()
