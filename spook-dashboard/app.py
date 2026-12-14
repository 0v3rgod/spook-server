#!/usr/bin/env python3
"""SPOOK Dashboard — painel web somente-leitura (Umbrel).

Lê os relatórios já existentes em ~/spook-relay/data/relatorios e as notas
do PAD (data/pad) e apresenta: resumo, mapa de rede, findings, histórico
e status do hub. Não escreve nada nos dados do SPOOK.
Bind padrão: IP da tailnet do Umbrel (sem exposição pública).
"""
import copy
import csv
import glob
import io
import json
import os
import re
import shutil
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BIND = os.environ.get("SPOOK_DASH_BIND", "192.0.2.10")
PORTA = int(os.environ.get("SPOOK_DASH_PORT", "8400"))
_INICIO = time.time()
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
            "arquivo": arq.name,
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
_CACHE_LOCK = threading.Lock()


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
    with _CACHE_LOCK:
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
                                      "portas": {}, "ultimo": None,
                                      "primeiro": rel["data"], "scans": 0})
            h["ultimo"] = rel["data"]
            h["scans"] += 1
            for p in rel["portas"]:
                if p.get("host") and p["host"] != ip:
                    continue
                h["portas"][f"{p['porta']}/{p['proto']}"] = {
                    "porta": p["porta"], "proto": p["proto"],
                    "servico": p["servico"], "versao": p["versao"],
                    "desde": rel["data"].strftime("%d/%m %H:%M"),
                    "base": rel["base"],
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
                                 "evidencia": p.get("base", "")})
            elif p["servico"] in ("unknown", "?") or p["servico"].endswith("?"):
                findings.append({"sev": "Baixo", "titulo": "Serviço não identificado",
                                 "alvo": f"{ip}:{p['porta']}",
                                 "detalhe": f"nmap reportou '{p['servico']}'",
                                 "evidencia": p.get("base", "")})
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
    if por_dia:
        fim = datetime.strptime(max(por_dia), "%Y-%m-%d").date()
        dias = [(fim - timedelta(days=i)).isoformat() for i in range(29, -1, -1)]
    else:
        dias = []
    investigacoes = _agrupar_investigacoes(relatorios)
    perfis = [{"nome": n, "total": t} for n, t in
              Counter((r["perfil"] or "?") for r in relatorios).most_common(10)]
    return {
        "hosts": [{"ip": ip, "nome": h.get("nome", ""), "tipo": _tipo_host(ip, h.get("nome", ""), h["portas"]),
                   "ultimo": h["ultimo"].strftime("%d/%m %H:%M") if h["ultimo"] else "",
                   "primeiro": h["primeiro"].strftime("%d/%m %H:%M") if h.get("primeiro") else "",
                   "scans": h.get("scans", 0),
                   "portas": [h["portas"][k] for k in sorted(h["portas"],
                                                             key=lambda k: int(k.split("/")[0]))]}
                  for ip, h in sorted(hosts.items())],
        "findings": findings,
        "findings_por_sev": dict(Counter(f["sev"] for f in findings)),
        "historico": [{"dia": d, "total": por_dia.get(d, 0)} for d in dias],
        "investigacoes": investigacoes,
        "perfis": perfis,
        "totais": {
            "relatorios": len(relatorios),
            "hosts": len(hosts),
            "portas_abertas": sum(len(h["portas"]) for h in hosts.values()),
            "findings": len(findings),
            "investigacoes": len(investigacoes),
            "ultimo_scan": max((r["data"] for r in relatorios), default=None),
        },
    }


def _resumo_relatorio(r):
    return {
        "base": r["base"],
        "perfil": r["perfil"],
        "alvo": r["alvo"],
        "data": r["data"].strftime("%d/%m/%Y %H:%M"),
        "host_exec": r["host"],
        "investigacao": r["investigacao"],
        "comando": r["comando"],
        "portas_abertas": len(r["portas"]),
        "hosts_up": r["hosts_up"],
    }


def _filtrar_relatorios(relatorios, q="", perfil="", inv="", host=""):
    q = (q or "").strip().lower()
    saida = []
    for r in relatorios:
        if perfil and r["perfil"] != perfil:
            continue
        if inv and r["investigacao"] != inv:
            continue
        if host and not (r["alvo"] == host or host in r["hosts_up"]
                         or any(p.get("host") == host for p in r["portas"])
                         or r["host"] == host):
            continue
        if q:
            universo = " ".join([r["perfil"], r["alvo"], r["base"],
                                 r["investigacao"], r["host"]]).lower()
            if q not in universo:
                continue
        saida.append(r)
    return saida


def _meta_relatorios(relatorios):
    return {
        "perfis": sorted({r["perfil"] for r in relatorios if r["perfil"]}),
        "investigacoes": sorted({r["investigacao"] for r in relatorios if r["investigacao"]}),
        "hosts_exec": sorted({r["host"] for r in relatorios if r["host"]}),
    }


def relatorio_detalhe(base):
    base = (base or "").strip()
    if base.lower().endswith(".txt"):
        base = base[:-4]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", base) or ".." in base:
        return {"erro": "base invalida"}, 400
    raiz = REL_DIR.resolve()
    arq = (REL_DIR / (base + ".txt")).resolve()
    try:
        dentro = arq.is_relative_to(raiz)
    except Exception:
        dentro = str(arq).startswith(str(raiz))
    if not dentro or not arq.is_file():
        return {"erro": "relatorio nao encontrado"}, 404
    try:
        texto = arq.read_text(encoding="utf-8", errors="ignore")[:300_000]
    except Exception as e:
        return {"erro": str(e)}, 500
    estrut = None
    sidecar = arq.with_name(base + ".json")
    if sidecar.is_file():
        try:
            cand = json.loads(sidecar.read_text(encoding="utf-8", errors="ignore"))
            if cand.get("schema") == 1:
                estrut = cand
        except Exception:
            estrut = None
    campos = {}
    for linha in texto.splitlines()[:15]:
        mm = RE_CAMPO.match(linha)
        if mm and mm.group(1) not in campos:
            campos[mm.group(1)] = mm.group(2).strip()
    return {
        "base": base,
        "perfil": campos.get("PROFILE", ""),
        "alvo": campos.get("TARGET", ""),
        "data": campos.get("DATE", ""),
        "host_exec": campos.get("HOST", ""),
        "comando": campos.get("COMMAND", ""),
        "investigacao": ((estrut.get("investigation", "") if estrut else "")
                         or campos.get("INVESTIGATION", "")),
        "texto": texto,
        "estruturado": estrut,
    }, 200


def host_detalhe(ip):
    ip = (ip or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]+", ip):
        return {"erro": "host invalido"}, 400
    rel, agg = dados_cached()
    entrada = next((h for h in agg["hosts"] if h["ip"] == ip), None)
    envolvidos = [r for r in rel
                  if ip in r["hosts_up"] or r["alvo"] == ip
                  or any(p.get("host") == ip for p in r["portas"])]
    if entrada is None and not envolvidos:
        return {"erro": "host nao encontrado"}, 404
    datas = [r["data"] for r in envolvidos]
    return {
        "ip": ip,
        "nome": (entrada or {}).get("nome", ""),
        "tipo": (entrada or {}).get("tipo", "host"),
        "primeiro": min(datas).strftime("%d/%m/%Y %H:%M") if datas else "",
        "ultimo": max(datas).strftime("%d/%m/%Y %H:%M") if datas else "",
        "scans": len(envolvidos),
        "portas": (entrada or {}).get("portas", []),
        "recentes": [_resumo_relatorio(r) for r in envolvidos[:10]],
    }, 200


def _csv_texto(linhas):
    buf = io.StringIO()
    w = csv.writer(buf)
    for linha in linhas:
        w.writerow(linha)
    return buf.getvalue()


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
        "uptime_s": int(time.time() - _INICIO),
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
        partes.append(f'<g class="hostnode" data-ip="{_html.escape(h["ip"], quote=True)}">')
        partes.append(f'<text x="{x:.0f}" y="{y-26}" font-size="16" text-anchor="middle">{_icones.get(h.get("tipo", "host"), "📟")}</text>')
        partes.append(f'<circle cx="{x:.0f}" cy="{y}" r="18" fill="#0B1016" stroke="#5CE1E6"/>')
        partes.append(f'<text x="{x:.0f}" y="{y+4}" fill="#E7E3F5" font-size="10" text-anchor="middle">{_html.escape(rotulo)}</text>')
        partes.append(f'<text x="{x:.0f}" y="{y+34}" fill="#7C8A99" font-size="9" text-anchor="middle">{_html.escape(sub)}</text></g>')
    partes.append("</svg>")
    return "".join(partes)


def _js_str(s):
    return str(s).replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ")


def _linha_relatorio_html(r):
    return (f'<tr class="click" data-base="{_html.escape(r["base"], quote=True)}">'
            f'<td>{_html.escape(r["data"].strftime("%d/%m %H:%M"))}</td>'
            f'<td>{_html.escape(r["perfil"])}</td>'
            f'<td>{_html.escape(r["alvo"])}</td>'
            f'<td>{_html.escape(r["investigacao"])}</td>'
            f'<td>{_html.escape(r["host"])}</td>'
            f'<td>{len(r["portas"])}</td></tr>')


def _perfis_html(agg):
    lista = agg.get("perfis") or []
    if not lista:
        return "sem dados"
    mx = max(p["total"] for p in lista) or 1
    return "".join(
        f'<div class="barh-row"><span>{_html.escape(p["nome"])}</span>'
        f'<div class="barh-track"><div class="barh-fill" style="width:{round(100 * p["total"] / mx)}%"></div></div>'
        f'<b>{p["total"]}</b></div>' for p in lista)


def _render_inicial(agg, st, relatorios=None):
    t = agg["totais"]
    ultimo = t["ultimo_scan"].strftime("%d/%m %H:%M") if t["ultimo_scan"] else "—"
    cards = "".join(
        f'<div class="card"><b>{_html.escape(str(v))}</b><span>{_html.escape(k)}</span></div>'
        for k, v in [("Relatórios", t["relatorios"]), ("Hosts vistos", t["hosts"]),
                     ("Portas abertas", t["portas_abertas"]), ("Findings", t["findings"]),
                     ("Investigações", t.get("investigacoes", 0)),
                     ("Último scan", ultimo)])
    if agg["findings"]:
        linhas_f = []
        for f in agg["findings"]:
            ev = f.get("evidencia") or ""
            atr = f' class="click" data-ev="{_html.escape(ev, quote=True)}"' if ev else ""
            linhas_f.append(f'<tr{atr}><td class="sev-{_html.escape(f["sev"])}">{_html.escape(f["sev"])}</td>'
                            f'<td>{_html.escape(f["titulo"])}</td><td>{_html.escape(f["alvo"])}</td>'
                            f'<td>{_html.escape(f["detalhe"])}</td></tr>')
        findings = ("<table><tr><th>Sev.</th><th>Finding</th><th>Alvo</th><th>Detalhe</th></tr>" +
                    "".join(linhas_f) + "</table>")
    else:
        findings = "Nenhum finding."
    max_hist = max([h["total"] for h in agg["historico"]] + [1])
    hist = "".join(
        f'<div><div class="bar" style="height:{round(100*h["total"]/max_hist)}px" '
        f'title="{_html.escape(h["dia"])}: {h["total"]}"></div>'
        f'<div class="dia">{_html.escape(h["dia"][5:])}</div></div>'
        for h in agg["historico"]) or "sem dados"
    hosts_html = ("<table><tr><th>IP</th><th>Último scan</th><th>Scans</th><th>Portas abertas</th></tr>" +
                  "".join(f'<tr class="click" data-ip="{_html.escape(h["ip"], quote=True)}"><td>{_html.escape(h["ip"])}{" (" + _html.escape(h["nome"]) + ")" if h.get("nome") else ""}</td><td>{_html.escape(h["ultimo"])}</td><td>{h.get("scans", 0)}</td><td>'
                          + _html.escape(" · ".join(f'{p["porta"]}/{p["proto"]} {p["servico"]}' for p in h["portas"]))
                          + "</td></tr>" for h in agg["hosts"]) + "</table>")
    def linha(k, v, ok):
        return f'<div>{_html.escape(k)}: <span class="{"ok" if ok else "off"}">{_html.escape(v)}</span></div>'
    status_html = (
        linha("Umbrel (este hub)", "online" if st["umbrel_relay"] else "offline", st["umbrel_relay"]) +
        linha("Oracle (réplica)", "online" if st["oracle"] else "offline", st["oracle"]) +
        linha("Arch (notebook)", "online" if st["arch"] else "offline", st["arch"]) +
        f'<div>Memória: {st["mem_pct"]}% · Disco: {st["disco_pct"]}% · Load: {", ".join(str(x) for x in st["load"])}</div>' +
        f'<div>Arquivos de relatório: {st["relatorios_arquivos"]} · Notas SCANS no PAD: {st["notas_scans_pad"]} · Dashboard no ar há {st.get("uptime_s", 0) // 3600}h{(st.get("uptime_s", 0) % 3600) // 60}m</div>')
    invest_html = "".join(
        f'<div class="invrow" data-inv="{_html.escape(i["nome"], quote=True)}"><b>{_html.escape(i["nome"])}</b> — {i["total"]} scan(s) · '
        f'{_html.escape(", ".join(i["perfis"]))} · último {_html.escape(i["ultimo"])}</div>'
        for i in agg.get("investigacoes") or []) or \
        "Nenhuma investigação ainda — use o campo Investigation na aba Scans."
    reports_html = "".join(_linha_relatorio_html(r) for r in (relatorios or [])[:25]) or \
        '<tr><td colspan="6">sem relatórios</td></tr>'
    return {"__INVEST__": invest_html, "__AGORA__": _html.escape(st["agora"]), "__CARDS__": cards,
            "__MAPA__": _mapa_svg(agg["hosts"]), "__FINDINGS__": findings,
            "__HIST__": hist, "__HOSTS__": hosts_html, "__STATUS__": status_html,
            "__PERFIS__": _perfis_html(agg), "__REPORTS__": reports_html}


PAGINA = """<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SPOOK Dashboard — Scans</title>
<style>
  body{background:#05070A;color:#E7E3F5;font-family:system-ui,sans-serif;margin:0;padding:16px}
  h1{color:#00C853;font-size:22px;margin:0} h2{color:#FFD400;font-size:15px;margin:18px 0 8px}
  h3{margin:0;font-size:16px;color:#00C853} h4{margin:12px 0 6px;font-size:13px;color:#FFD400}
  .sub{color:#7C8A99;font-size:12px}
  .toolbar{position:sticky;top:0;background:rgba(5,7,10,.96);padding:10px 0;z-index:20;display:flex;gap:8px;flex-wrap:wrap;align-items:center;border-bottom:1px solid #1E2A35}
  .toolbar input,.toolbar select{background:#0B1016;color:#E7E3F5;border:1px solid #1E2A35;border-radius:6px;padding:7px 9px;font-size:13px;max-width:100%}
  .toolbar input[type=search]{min-width:200px;flex:1}
  .btn{background:#0B1016;color:#5CE1E6;border:1px solid #1E2A35;border-radius:6px;padding:7px 11px;font-size:12px;cursor:pointer;text-decoration:none;display:inline-block}
  .btn:hover{border-color:#00C853;color:#00C853}
  .btn:disabled{opacity:.4;cursor:default}
  .cards{display:flex;gap:10px;flex-wrap:wrap;margin-top:12px}
  .card{background:#0B1016;border:1px solid #1E2A35;border-radius:8px;padding:12px 16px;min-width:120px;flex:1}
  .card b{display:block;font-size:26px;color:#00C853;white-space:nowrap} .card span{color:#7C8A99;font-size:12px}
  .box{background:#0B1016;border:1px solid #1E2A35;border-radius:8px;padding:12px;margin-top:10px}
  .tablewrap{overflow-x:auto}
  table{border-collapse:collapse;width:100%;font-size:13px} th,td{padding:5px 8px;text-align:left;border-bottom:1px solid #1E2A35;vertical-align:top}
  tr.click{cursor:pointer} tr.click:hover td{background:#10161D}
  .sev-Crítico{color:#FF3B3B;font-weight:700}.sev-Alto{color:#FF6B4A;font-weight:700}
  .sev-Médio{color:#FFC400;font-weight:700}.sev-Baixo{color:#5CE1E6}.sev-Info{color:#7C8A99}
  .chips{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}
  .chip{background:#10161D;color:#7C8A99;border:1px solid #1E2A35;border-radius:20px;padding:4px 11px;font-size:12px;cursor:pointer}
  .chip.active{color:#05070A;background:#00C853;border-color:#00C853;font-weight:700}
  .bars{display:flex;align-items:flex-end;gap:3px;height:110px;overflow-x:auto}
  .bar{background:#00C853;min-width:10px;border-radius:3px 3px 0 0;flex:1}
  .dia{font-size:8px;color:#7C8A99;transform:rotate(-45deg);transform-origin:top left;white-space:nowrap}
  .barh-row{display:grid;grid-template-columns:180px 1fr 42px;gap:8px;align-items:center;margin:5px 0;font-size:12px}
  .barh-row span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .barh-track{background:#05070A;border-radius:4px;height:14px}
  .barh-fill{background:#00C853;height:14px;border-radius:4px}
  .ok{color:#00C853}.off{color:#FF3B3B}
  .invrow{cursor:pointer;padding:3px 0}.invrow:hover{color:#00C853}
  .hostnode{cursor:pointer}
  .grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px}
  .pager{display:flex;gap:8px;align-items:center;margin-top:8px;font-size:12px;color:#7C8A99}
  .meta{color:#7C8A99;font-size:12px;margin:8px 0;white-space:pre-line}
  .hidden{display:none!important}
  .modal{position:fixed;inset:0;background:rgba(0,0,0,.75);display:flex;align-items:flex-start;justify-content:center;padding:18px;z-index:50}
  .modal-box{background:#0B1016;border:1px solid #1E2A35;border-radius:10px;max-width:920px;width:100%;max-height:92vh;overflow:auto;padding:16px}
  .modal-head{display:flex;justify-content:space-between;align-items:center;gap:10px}
  pre{white-space:pre-wrap;word-break:break-word;font-size:12px;background:#05070A;padding:10px;border-radius:6px;line-height:1.45}
  @media(max-width:760px){.grid2{grid-template-columns:1fr}.card{min-width:100px}.card b{font-size:21px}.barh-row{grid-template-columns:120px 1fr 36px}body{padding:10px}}
</style></head><body>
<h1>SPOOK Dashboard</h1>
<div class="sub">Módulo Scans — somente leitura · atualizado <span id="agora">__AGORA__</span> · <span id="attIn">att em 60s</span></div>

<div class="toolbar">
  <input type="search" id="fQ" placeholder="Buscar perfil, alvo, investigação, arquivo…">
  <select id="fPerfil"><option value="">Todos os perfis</option></select>
  <select id="fInv"><option value="">Todas as investigações</option></select>
  <input type="text" id="fHost" placeholder="Host/IP alvo ou executor" size="18">
  <button class="btn" id="btnRefresh" type="button">Atualizar</button>
  <button class="btn" id="btnAuto" type="button">Auto: ligado</button>
  <a class="btn" href="/api/export?tipo=findings">CSV findings</a>
  <a class="btn" href="/api/export?tipo=reports">CSV relatórios</a>
  <a class="btn" href="/api/export?tipo=hosts">CSV hosts</a>
</div>

<div class="cards" id="cards">__CARDS__</div>
<h2>Mapa de rede</h2><div class="box" id="mapa">__MAPA__</div>
<h2>Findings</h2><div class="box" id="findingsWrap"><div class="chips" id="sevChips"></div><div class="tablewrap" id="findings">__FINDINGS__</div></div>
<h2>Investigações</h2><div class="box" id="invest">__INVEST__</div>
<h2 id="reportsSec">Relatórios recentes</h2>
<div class="box">
  <div class="tablewrap"><table>
    <tr><th>Data</th><th>Perfil</th><th>Alvo</th><th>Investigação</th><th>Host exec.</th><th>Portas</th></tr>
    <tbody id="reportsBody">__REPORTS__</tbody>
  </table></div>
  <div class="pager">
    <button class="btn" id="btnPrev" type="button">◀ Anterior</button>
    <span id="reportsInfo"></span>
    <button class="btn" id="btnNext" type="button">Próxima ▶</button>
  </div>
</div>
<div class="grid2">
  <div><h2>Perfis mais usados</h2><div class="box" id="perfis">__PERFIS__</div></div>
  <div><h2>Histórico de scans (30 dias)</h2><div class="box"><div class="bars" id="hist">__HIST__</div></div></div>
</div>
<h2>Hosts e portas (estado mais recente)</h2><div class="box"><div class="tablewrap" id="hosts">__HOSTS__</div></div>
<div class="box hidden" id="hostPanel">
  <div class="modal-head"><h3 id="hostTitulo"></h3><button class="btn" type="button" onclick="closeHost()">✕ Fechar</button></div>
  <div class="meta" id="hostMeta"></div>
  <div class="tablewrap" id="hostPortas"></div>
  <h4>Relatórios recentes deste host</h4>
  <div class="tablewrap"><table><tr><th>Data</th><th>Perfil</th><th>Alvo</th><th>Portas</th></tr><tbody id="hostRecentes"></tbody></table></div>
</div>
<h2>Estado do hub</h2><div class="box" id="status">__STATUS__</div>

<div class="modal hidden" id="reportModal">
  <div class="modal-box">
    <div class="modal-head"><h3 id="repTitulo"></h3><button class="btn" type="button" onclick="closeReport()">✕ Fechar</button></div>
    <div class="meta" id="repMeta"></div>
    <div id="repStruct"></div>
    <pre id="repTexto"></pre>
  </div>
</div>

<script>
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const state = {q:'', perfil:'', inv:'', host:'', sev:'TODAS', offset:0, limite:25, auto:true, count:60, total:0};
async function api(p){ const r = await fetch(p); return r.json(); }
const $ = id => document.getElementById(id);

function renderChips(resumo){
  const cont = resumo.findings_por_sev || {};
  const ordem = ['TODAS','Crítico','Alto','Médio','Baixo','Info'];
  $('sevChips').innerHTML = ordem.map(sev => {
    const n = sev === 'TODAS' ? resumo.findings.length : (cont[sev] || 0);
    const cls = sev === state.sev ? 'chip active' : 'chip';
    return `<button type="button" class="${cls}" data-sev="${esc(sev)}">${esc(sev)} (${n})</button>`;
  }).join('');
  $('sevChips').querySelectorAll('[data-sev]').forEach(b => b.onclick = () => { state.sev = b.dataset.sev; renderFindings(resumo); renderChips(resumo); });
}
let _findingsAtual = [];
function renderFindings(resumo){
  _findingsAtual = resumo.findings || [];
  const lista = state.sev === 'TODAS' ? _findingsAtual : _findingsAtual.filter(f => f.sev === state.sev);
  $('findings').innerHTML = lista.length
    ? '<table><tr><th>Sev.</th><th>Finding</th><th>Alvo</th><th>Detalhe</th></tr>' +
      lista.map(f => `<tr${f.evidencia ? ` class="click" data-ev="${esc(f.evidencia)}"` : ''}><td class="sev-${esc(f.sev)}">${esc(f.sev)}</td><td>${esc(f.titulo)}</td><td>${esc(f.alvo)}</td><td>${esc(f.detalhe)}</td></tr>`).join('') + '</table>'
    : 'Nenhum finding para este filtro.';
}
function renderPerfis(resumo){
  const lista = resumo.perfis || [];
  if(!lista.length){ $('perfis').textContent = 'sem dados'; return; }
  const mx = Math.max(1, ...lista.map(p => p.total));
  $('perfis').innerHTML = lista.map(p =>
    `<div class="barh-row"><span title="${esc(p.nome)}">${esc(p.nome)}</span><div class="barh-track"><div class="barh-fill" style="width:${Math.round(100*p.total/mx)}%"></div></div><b>${p.total}</b></div>`).join('');
}
async function loadReports(){
  const qs = new URLSearchParams({q:state.q, perfil:state.perfil, investigation:state.inv, host:state.host, limite:state.limite, offset:state.offset});
  const d = await api('/api/reports?' + qs);
  state.total = d.total || 0;
  if(d.meta){
    const mantem = (id, valor, rotulo) => {
      const el = $(id); const atual = el.value || valor;
      const vals = [...new Set([atual, ...(valor ? [] : [])])];
      el.innerHTML = `<option value="">${rotulo}</option>` + (Array.isArray(valor) ? valor : []).map(v => `<option value="${esc(v)}">${esc(v)}</option>`).join('');
      if(atual && [...el.options].some(o => o.value === atual)) el.value = atual;
    };
    mantem('fPerfil', d.meta.perfis, 'Todos os perfis');
    mantem('fInv', d.meta.investigacoes, 'Todas as investigações');
    $('fPerfil').value = state.perfil; $('fInv').value = state.inv;
  }
  const itens = d.itens || [];
  $('reportsBody').innerHTML = itens.length
    ? itens.map(r => `<tr class="click" data-base="${esc(r.base)}"><td>${esc(r.data.slice(0,16))}</td><td>${esc(r.perfil)}</td><td>${esc(r.alvo)}</td><td>${esc(r.investigacao)}</td><td>${esc(r.host_exec)}</td><td>${r.portas_abertas}</td></tr>`).join('')
    : '<tr><td colspan="6">Nenhum relatório para este filtro.</td></tr>';
  const ini = state.total ? state.offset + 1 : 0;
  const fim = state.offset + itens.length;
  $('reportsInfo').textContent = `${ini}–${fim} de ${state.total}`;
  $('btnPrev').disabled = state.offset <= 0;
  $('btnNext').disabled = fim >= state.total;
}
function paginaReports(delta){
  state.offset = Math.max(0, state.offset + delta * state.limite);
  loadReports();
}
function filtrarInv(nome){
  state.inv = nome; state.offset = 0;
  const el = $('fInv');
  if(el && ![...el.options].some(o => o.value === nome)){
    el.innerHTML += `<option value="${esc(nome)}">${esc(nome)}</option>`;
  }
  el.value = nome;
  loadReports();
  $('reportsSec').scrollIntoView({behavior:'smooth'});
}
async function openReport(base){
  const m = $('reportModal'); m.classList.remove('hidden');
  $('repTitulo').textContent = 'Carregando…'; $('repMeta').textContent = ''; $('repStruct').innerHTML = ''; $('repTexto').textContent = '';
  try{
    const d = await api('/api/report?base=' + encodeURIComponent(base));
    if(d.erro){ $('repTitulo').textContent = 'Erro'; $('repTexto').textContent = d.erro; return; }
    $('repTitulo').textContent = `${d.perfil || 'Relatório'}${d.alvo ? ' — ' + d.alvo : ''}`;
    $('repMeta').textContent = [`Data: ${d.data}`, `Host de execução: ${d.host_exec}`,
      d.investigacao ? `Investigação: ${d.investigacao}` : '',
      d.comando ? `Comando: ${d.comando}` : '', `Arquivo: ${d.base}.txt`].filter(Boolean).join('\\n');
    if(d.estruturado && Array.isArray(d.estruturado.findings) && d.estruturado.findings.length){
      const linhas = d.estruturado.findings.slice(0,60).map(f =>
        f.type === 'port' ? `${f.host || ''}:${f.porta}/${f.proto} ${f.servico || ''} ${f.versao || ''}`.trim() :
        f.type === 'host_up' ? `host up: ${f.host || ''}` : (f.linha || f.type || '')).filter(Boolean);
      if(linhas.length) $('repStruct').innerHTML = `<h4>Findings estruturados (${d.estruturado.findings.length})</h4><pre>${esc(linhas.join('\\n'))}</pre>`;
    }
    $('repTexto').textContent = d.texto || '(vazio)';
  }catch(e){ $('repTitulo').textContent = 'Erro'; $('repTexto').textContent = String(e); }
}
function closeReport(){ $('reportModal').classList.add('hidden'); }
async function openHost(ip){
  const p = $('hostPanel'); p.classList.remove('hidden');
  $('hostTitulo').textContent = 'Carregando ' + ip + '…'; $('hostMeta').textContent=''; $('hostPortas').innerHTML=''; $('hostRecentes').innerHTML='';
  try{
    const d = await api('/api/host?ip=' + encodeURIComponent(ip));
    if(d.erro){ $('hostTitulo').textContent = 'Erro'; $('hostMeta').textContent = d.erro; return; }
    $('hostTitulo').textContent = `${d.nome ? d.nome + ' · ' : ''}${d.ip} (${d.tipo})`;
    $('hostMeta').textContent = `Primeiro scan: ${d.primeiro || '—'} · Último scan: ${d.ultimo || '—'} · Scans envolvendo: ${d.scans}`;
    $('hostPortas').innerHTML = d.portas.length
      ? '<table><tr><th>Porta</th><th>Serviço</th><th>Versão</th><th>Desde</th></tr>' +
        d.portas.map(x => `<tr${x.base ? ` class="click" data-base="${esc(x.base)}"` : ''}><td>${x.porta}/${esc(x.proto)}</td><td>${esc(x.servico)}</td><td>${esc(x.versao)}</td><td>${esc(x.desde || '')}</td></tr>`).join('') + '</table>'
      : '<div class="meta">Nenhuma porta aberta registrada.</div>';
    $('hostRecentes').innerHTML = d.recentes.length
      ? d.recentes.map(r => `<tr class="click" data-base="${esc(r.base)}"><td>${esc(r.data.slice(0,16))}</td><td>${esc(r.perfil)}</td><td>${esc(r.alvo)}</td><td>${r.portas_abertas}</td></tr>`).join('')
      : '<tr><td colspan="4">sem relatórios</td></tr>';
    p.scrollIntoView({behavior:'smooth', block:'nearest'});
  }catch(e){ $('hostTitulo').textContent = 'Erro'; $('hostMeta').textContent = String(e); }
}
function closeHost(){ $('hostPanel').classList.add('hidden'); }

async function renderDash() {
  const [resumo, st] = await Promise.all([api('/api/summary'), api('/api/status')]);
  $('agora').textContent = st.agora;
  const t = resumo.totais;
  $('cards').innerHTML =
    [['Relatórios', t.relatorios], ['Hosts vistos', t.hosts],
     ['Portas abertas', t.portas_abertas], ['Findings', t.findings],
     ['Investigações', t.investigacoes ?? (resumo.investigacoes || []).length],
     ['Último scan', t.ultimo_scan || '—']]
    .map(([k,v]) => `<div class="card"><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join('');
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
    const ICONS = {gateway:'🌐', server:'🖥️', notebook:'💻', phone:'📱', printer:'🖨️', host:'📟'};
    const svcs = h.portas.slice(0,3).map(p => p.porta+'/'+p.servico).join(' ');
    const sub = h.nome ? h.ip + ' ' + svcs : svcs;
    svg += `<g class="hostnode" data-ip="${esc(h.ip)}">`;
    svg += `<text x="${x}" y="${y-26}" font-size="16" text-anchor="middle">${ICONS[h.tipo] || '📟'}</text>`;
    svg += `<circle cx="${x}" cy="${y}" r="18" fill="#0B1016" stroke="#5CE1E6"/>`;
    svg += `<text x="${x}" y="${y+4}" fill="#E7E3F5" font-size="10" text-anchor="middle">${esc(h.nome || h.ip)}</text>`;
    svg += `<text x="${x}" y="${y+34}" fill="#7C8A99" font-size="9" text-anchor="middle">${esc(sub)}</text></g>`;
  });
  svg += '</svg>';
  $('mapa').innerHTML = svg;
  renderChips(resumo);
  renderFindings(resumo);
  $('invest').innerHTML = resumo.investigacoes?.length
    ? resumo.investigacoes.map(i => `<div class="invrow" data-inv="${esc(i.nome)}"><b>${esc(i.nome)}</b> — ${i.total} scan(s) · ${esc(i.perfis.join(', '))} · último ${esc(i.ultimo)}</div>`).join('')
    : 'Nenhuma investigação ainda — use o campo Investigation na aba Scans.';
  renderPerfis(resumo);
  const max = Math.max(1, ...resumo.historico.map(h => h.total));
  $('hist').innerHTML = resumo.historico.map(h =>
    `<div><div class="bar" style="height:${Math.round(100*h.total/max)}px" title="${esc(h.dia)}: ${h.total}"></div><div class="dia">${esc(h.dia.slice(5))}</div></div>`).join('') || 'sem dados';
  $('hosts').innerHTML = '<table><tr><th>IP</th><th>Último scan</th><th>Scans</th><th>Portas abertas</th></tr>' +
    hosts.map(h => `<tr class="click" data-ip="${esc(h.ip)}"><td>${esc(h.ip)}${h.nome ? ' (' + esc(h.nome) + ')' : ''}</td><td>${esc(h.ultimo)}</td><td>${h.scans || 0}</td><td>${h.portas.map(p => p.porta + '/' + p.proto + ' ' + esc(p.servico)).join(' · ')}</td></tr>`).join('') + '</table>';
  const linha = (k,v,ok) => `<div>${esc(k)}: <span class="${ok?'ok':'off'}">${esc(v)}</span></div>`;
  const upH = Math.floor((st.uptime_s || 0) / 3600), upM = Math.floor(((st.uptime_s || 0) % 3600) / 60);
  $('status').innerHTML =
    linha('Umbrel (este hub)', st.umbrel_relay ? 'online' : 'offline', st.umbrel_relay) +
    linha('Oracle (réplica)', st.oracle ? 'online' : 'offline', st.oracle) +
    linha('Arch (notebook)', st.arch ? 'online' : 'offline', st.arch) +
    `<div>Memória: ${st.mem_pct}% · Disco: ${st.disco_pct}% · Load: ${st.load.join(', ')}</div>` +
    `<div>Arquivos de relatório: ${st.relatorios_arquivos} · Notas SCANS no PAD: ${st.notas_scans_pad} · Dashboard no ar há ${upH}h${upM}m</div>`;
}

function debounce(fn, ms){ let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
const busca = debounce(() => { state.offset = 0; loadReports(); }, 300);
$('fQ').addEventListener('input', e => { state.q = e.target.value; busca(); });
$('fHost').addEventListener('input', e => { state.host = e.target.value.trim(); busca(); });
$('fPerfil').addEventListener('change', e => { state.perfil = e.target.value; state.offset = 0; loadReports(); });
$('fInv').addEventListener('change', e => { state.inv = e.target.value; state.offset = 0; loadReports(); });
$('btnRefresh').onclick = () => { state.count = 60; renderDash(); loadReports(); };
$('btnPrev').onclick = () => paginaReports(-1);
$('btnNext').onclick = () => paginaReports(1);
$('btnAuto').onclick = () => {
  state.auto = !state.auto; state.count = 60;
  $('btnAuto').textContent = state.auto ? 'Auto: ligado' : 'Auto: desligado';
  $('attIn').textContent = state.auto ? 'att em 60s' : 'auto desligado';
};
$('reportsBody').addEventListener('click', e => { const tr = e.target.closest('tr[data-base]'); if(tr) openReport(tr.dataset.base); });
$('findings').addEventListener('click', e => { const tr = e.target.closest('tr[data-ev]'); if(tr) openReport(tr.dataset.ev); });
$('hosts').addEventListener('click', e => { const tr = e.target.closest('tr[data-ip]'); if(tr) openHost(tr.dataset.ip); });
$('mapa').addEventListener('click', e => { const g = e.target.closest('[data-ip]'); if(g) openHost(g.dataset.ip); });
$('invest').addEventListener('click', e => { const d = e.target.closest('[data-inv]'); if(d) filtrarInv(d.dataset.inv); });
$('hostRecentes').addEventListener('click', e => { const tr = e.target.closest('tr[data-base]'); if(tr) openReport(tr.dataset.base); });
$('hostPortas').addEventListener('click', e => { const tr = e.target.closest('tr[data-base]'); if(tr) openReport(tr.dataset.base); });
$('reportModal').addEventListener('click', e => { if(e.target === $('reportModal')) closeReport(); });
document.addEventListener('keydown', e => { if(e.key === 'Escape') closeReport(); });
setInterval(() => {
  if(!state.auto) return;
  state.count--;
  if(state.count <= 0){ state.count = 60; renderDash(); loadReports(); }
  $('attIn').textContent = `att em ${state.count}s`;
}, 1000);
renderDash();
loadReports();
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        corpo = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def _csv(self, texto, nome):
        corpo = texto.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % nome)
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        caminho = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        try:
            if caminho == "/":
                rel0, agg0 = dados_cached()
                agg0 = copy.deepcopy(agg0)
                pagina = PAGINA
                for token, valor in _render_inicial(agg0, status(), rel0).items():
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
            elif caminho == "/healthz":
                rel_h, _agg_h = dados_cached()
                self._json({"ok": True, "relatorios": len(rel_h),
                            "uptime_s": int(time.time() - _INICIO)})
            elif caminho == "/api/reports":
                rel_r, _agg_r = dados_cached()
                try:
                    limite = int(query.get("limite") or 25)
                except Exception:
                    limite = 25
                try:
                    offset = int(query.get("offset") or 0)
                except Exception:
                    offset = 0
                limite = max(1, min(limite, 100))
                offset = max(0, offset)
                filtrados = _filtrar_relatorios(
                    rel_r, query.get("q", ""), query.get("perfil", ""),
                    query.get("investigation", ""), query.get("host", ""))
                self._json({
                    "total": len(filtrados), "offset": offset, "limite": limite,
                    "itens": [_resumo_relatorio(r) for r in filtrados[offset:offset + limite]],
                    "meta": _meta_relatorios(rel_r),
                })
            elif caminho == "/api/report":
                obj_r, code_r = relatorio_detalhe(query.get("base", ""))
                self._json(obj_r, code_r)
            elif caminho == "/api/host":
                obj_h, code_h = host_detalhe(query.get("ip", ""))
                self._json(obj_h, code_h)
            elif caminho == "/api/export":
                tipo = (query.get("tipo") or "").strip().lower()
                rel_e, agg_e = dados_cached()
                if tipo == "findings":
                    linhas = [["sev", "finding", "alvo", "detalhe", "evidencia"]]
                    linhas += [[f["sev"], f["titulo"], f["alvo"], f["detalhe"],
                                f.get("evidencia", "")] for f in agg_e["findings"]]
                    self._csv(_csv_texto(linhas), "spook-findings.csv")
                elif tipo == "reports":
                    linhas = [["data", "perfil", "alvo", "investigacao", "host_exec",
                               "comando", "portas_abertas", "arquivo"]]
                    for r in rel_e:
                        linhas.append([r["data"].strftime("%Y-%m-%d %H:%M:%S"), r["perfil"],
                                       r["alvo"], r["investigacao"], r["host"], r["comando"],
                                       len(r["portas"]), r["base"] + ".txt"])
                    self._csv(_csv_texto(linhas), "spook-relatorios.csv")
                elif tipo == "hosts":
                    linhas = [["ip", "nome", "tipo", "primeiro", "ultimo", "scans",
                               "portas_abertas"]]
                    for h in agg_e["hosts"]:
                        linhas.append([h["ip"], h.get("nome", ""), h.get("tipo", ""),
                                       h.get("primeiro", ""), h.get("ultimo", ""),
                                       h.get("scans", 0),
                                       "; ".join("%d/%s %s" % (p["porta"], p["proto"],
                                                              p["servico"]) for p in h["portas"])])
                    self._csv(_csv_texto(linhas), "spook-hosts.csv")
                else:
                    self._json({"erro": "tipo invalido (use findings|reports|hosts)"}, 400)
            else:
                self._json({"erro": "rota inexistente"}, 404)
        except Exception as e:
            self._json({"erro": str(e)}, 500)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer((BIND, PORTA), Handler).serve_forever()
