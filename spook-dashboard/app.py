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
import math
import os
import re
import shutil
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# No repo o spook_hosts.py fica na raiz; no Umbrel, ao lado do app.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import spook_hosts as _hosts

BIND = os.environ.get("SPOOK_DASH_BIND") or _hosts.ip("umbrel")
PORTA = int(os.environ.get("SPOOK_DASH_PORT", "8400"))
_INICIO = time.time()
REL_DIR = Path(os.environ.get("SPOOK_RELATORIOS_DIR",
                              str(Path.home() / "spook-relay/data/relatorios")))
PAD_DIR = Path(os.environ.get("SPOOK_PAD_DIR",
                              str(Path.home() / "spook-relay/data/pad")))
NETWORK_FILE = Path(os.environ.get(
    "SPOOK_NETWORK_FILE",
    str(Path(__file__).resolve().parent / "network.json")))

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
    try:
        stn = NETWORK_FILE.stat()
        itens.append(("__network__", stn.st_mtime_ns, stn.st_size))
    except Exception:
        itens.append(("__network__", 0, 0))
    return tuple(itens)


def _carregar_rede():
    """Snapshot opcional de descoberta LAN (gerado por atualizar_rede.py).
    Formato: {"gerado_em": "...", "dispositivos": [{"ip": "...", "nome": "..."}]}"""
    try:
        if NETWORK_FILE.is_file():
            d = json.loads(NETWORK_FILE.read_text(encoding="utf-8"))
            disps = []
            for item in d.get("dispositivos") or []:
                ip = str(item.get("ip") or "").strip()
                if ip:
                    disps.append({"ip": ip, "nome": str(item.get("nome") or "").strip(),
                                  "mac": str(item.get("mac") or "").strip(),
                                  "vendor": str(item.get("vendor") or "").strip()})
            return disps, str(d.get("gerado_em") or "")
    except Exception:
        pass
    return [], ""


_NOMES_PADRAO = dict(_hosts.DADOS.get("lan_names") or {})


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
        descobertos, gerado_em = _carregar_rede()
        agg = agregar(rel, _nomes_tailscale(), descobertos)
        agg["rede"] = {"gerado_em": gerado_em, "total": len(descobertos)}
        _CACHE.update(sig=sig, relatorios=rel, agg=agg)
        return rel, agg


def _tipo_host(ip, nome, portas):
    n = (nome or "").lower()
    if ip == _hosts.ip("gateway") or "gateway" in n:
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


def agregar(relatorios, nomes=None, descobertos=None):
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
        22: ("Baixo", "SSH exposed on the LAN"),
        53: ("Info", "DNS server on the LAN"),
        11434: ("Médio", "Ollama API exposed on the LAN"),
        5000: ("Info", "SPOOK Relay (HTTP) on the LAN"),
        2000: ("Baixo", "Port 2000 with dubious fingerprint"),
    }
    for ip, h in sorted(hosts.items()):
        for chave, p in sorted(h["portas"].items()):
            if p["porta"] in sensiveis:
                sev, titulo = sensiveis[p["porta"]]
                findings.append({"sev": sev, "titulo": titulo, "alvo": f"{ip}:{p['porta']}",
                                 "detalhe": f"{p['servico']} {p['versao']}".strip(),
                                 "evidencia": p.get("base", "")})
            elif p["servico"] in ("unknown", "?") or p["servico"].endswith("?"):
                findings.append({"sev": "Baixo", "titulo": "Unidentified service",
                                 "alvo": f"{ip}:{p['porta']}",
                                 "detalhe": f"nmap reported '{p['servico']}'",
                                 "evidencia": p.get("base", "")})
    hoje = datetime.now()
    certs = [(r["cert_fim"], r) for r in relatorios if r["cert_fim"]]
    if certs:
        fim_str, rel = max(certs, key=lambda x: x[0])
        try:
            fim = datetime.strptime(fim_str, "%Y-%m-%d")
            dias = (fim - hoje).days
            if dias < 0:
                findings.append({"sev": "Crítico", "titulo": "TLS certificate expired",
                                 "alvo": rel["cert_cn"] or rel["alvo"],
                                 "detalhe": f"Expired on {fim_str}", "evidencia": rel["base"]})
            elif dias <= 30:
                findings.append({"sev": "Alto", "titulo": "TLS certificate expiring",
                                 "alvo": rel["cert_cn"] or rel["alvo"],
                                 "detalhe": f"Expires on {fim_str} ({dias} days)", "evidencia": rel["base"]})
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
                findings.append({"sev": "Baixo", "titulo": "Missing security header",
                                 "alvo": rel["alvo"], "detalhe": msg[:160],
                                 "evidencia": rel["base"]})
        break
    findings.extend(_ids_findings())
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
    desc_ips = {d["ip"] for d in (descobertos or [])}
    for d in (descobertos or []):
        ip = d["ip"]
        if ip not in hosts:
            hosts[ip] = {"ip": ip, "nome": d.get("nome") or (nomes or {}).get(ip, ""),
                         "portas": {}, "ultimo": None, "primeiro": None, "scans": 0}
        elif d.get("nome") and not hosts[ip].get("nome"):
            hosts[ip]["nome"] = d["nome"]
    svc_conta = Counter()
    svc_hosts = {}
    for ip, h in hosts.items():
        for p in h["portas"].values():
            svc_conta[p["servico"]] += 1
            svc_hosts.setdefault(p["servico"], set()).add(ip)
    top_portas = [{"servico": s, "total": t, "hosts": len(svc_hosts.get(s, ()))}
                  for s, t in svc_conta.most_common(8)]
    sem_scan = sum(1 for h in hosts.values() if not h.get("scans"))
    eventos_porta = []
    for ip in hosts:
        envolvidos = [r for r in relatorios
                      if ip in r["hosts_up"] or r["alvo"] == ip
                      or any(p.get("host") == ip for p in r["portas"])]
        for m in mudancas_de_portas(envolvidos, ip, limite=5):
            if m.get("abertas"):
                eventos_porta.append(dict(m, host=ip, nome=hosts[ip].get("nome", "")))
    eventos_porta.sort(key=lambda e: e.get("quando", ""), reverse=True)
    return {
        "hosts": [{"ip": ip, "nome": h.get("nome", ""), "tipo": _tipo_host(ip, h.get("nome", ""), h["portas"]),
                   "ultimo": h["ultimo"].strftime("%d/%m %H:%M") if h["ultimo"] else "",
                   "primeiro": h["primeiro"].strftime("%d/%m %H:%M") if h.get("primeiro") else "",
                   "scans": h.get("scans", 0),
                   "descoberto": ip in desc_ips,
                   "sem_scan": not h.get("scans"),
                   "portas": [h["portas"][k] for k in sorted(h["portas"],
                                                             key=lambda k: int(k.split("/")[0]))]}
                  for ip, h in sorted(hosts.items())],
        "findings": findings,
        "findings_por_sev": dict(Counter(f["sev"] for f in findings)),
        "historico": [{"dia": d, "total": por_dia.get(d, 0)} for d in dias],
        "investigacoes": investigacoes,
        "perfis": perfis,
        "top_portas": top_portas,
        "eventos_porta": eventos_porta[:30],
        "totais": {
            "relatorios": len(relatorios),
            "hosts": len(hosts),
            "portas_abertas": sum(len(h["portas"]) for h in hosts.values()),
            "findings": len(findings),
            "investigacoes": len(investigacoes),
            "descobertos": len(desc_ips),
            "hosts_sem_scan": sem_scan,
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


def _ids_findings(limite=100):
    """Alertas do Suricata (eve.json) viram findings. Caminho: SPOOK_IDS_EVE."""
    caminho = os.environ.get("SPOOK_IDS_EVE") or str(
        Path.home() / "spook-relay" / "data" / "suricata" / "eve.json")
    arq = Path(caminho)
    if not arq.is_file():
        return []
    try:
        linhas = arq.read_text(encoding="utf-8", errors="ignore").splitlines()[-4000:]
    except Exception:
        return []
    sev_map = {1: "Crítico", 2: "Alto", 3: "Médio", 4: "Baixo"}
    achados = []
    for linha in reversed(linhas):
        try:
            d = json.loads(linha)
        except Exception:
            continue
        if d.get("event_type") != "alert":
            continue
        a = d.get("alert") or {}
        try:
            sev = sev_map.get(int(a.get("severity") or 3), "Info")
        except Exception:
            sev = "Info"
        achados.append({
            "sev": sev,
            "titulo": "IDS: " + str(a.get("signature") or "alert"),
            "alvo": "%s → %s:%s" % (d.get("src_ip", ""), d.get("dest_ip", ""), d.get("dest_port", "")),
            "detalhe": "%s · %s" % (a.get("category", ""), str(d.get("timestamp", ""))[:19]),
            "evidencia": "",
        })
        if len(achados) >= limite:
            break
    return achados


_FULLISH = {"FULL PORTS", "COMPLETE SCAN", "AGGRESSIVE SCAN", "COMMON PORTS",
            "SERVICE SCAN", "FAST NMAP GATEWAY", "OS DETECTION", "AUTO PENTEST"}


def mudancas_de_portas(envolvidos, ip, limite=15):
    """Timeline de portas abertas/fechadas entre scans completos do host.

    So compara perfis completos (um scan parcial pareceria 'porta fechada') e
    so registra abertas/fechadas (servico/versao variam por tipo de scan).
    """
    def _portas_do(r):
        m = {}
        for p in r["portas"]:
            if p.get("host") == ip or (not p.get("host") and r["alvo"] == ip):
                m[f"{p['porta']}/{p['proto']}"] = (p.get("servico") or "").strip()
        return m

    def _ordem_porta(k):
        return int(k.split("/")[0])

    observ = []
    for r in sorted(envolvidos, key=lambda x: x["data"]):
        if r["perfil"] in _FULLISH:
            m = _portas_do(r)
            if m:
                observ.append((r, m))
    mudancas = []
    for (_ra, ma), (rb, mb) in zip(observ, observ[1:]):
        abertas = sorted(set(mb) - set(ma), key=_ordem_porta)
        fechadas = sorted(set(ma) - set(mb), key=_ordem_porta)
        if abertas or fechadas:
            mudancas.append({"data": rb["data"].strftime("%d/%m %H:%M"),
                             "quando": rb["data"].isoformat(),
                             "perfil": rb["perfil"], "base": rb["base"],
                             "abertas": abertas, "fechadas": fechadas,
                             "alteradas": []})
    return list(reversed(mudancas[-limite:]))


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
    mudancas = mudancas_de_portas(envolvidos, ip)
    return {
        "ip": ip,
        "nome": (entrada or {}).get("nome", ""),
        "tipo": (entrada or {}).get("tipo", "host"),
        "primeiro": min(datas).strftime("%d/%m/%Y %H:%M") if datas else "",
        "ultimo": max(datas).strftime("%d/%m/%Y %H:%M") if datas else "",
        "scans": len(envolvidos),
        "descoberto": bool((entrada or {}).get("descoberto")),
        "sem_scan": not envolvidos,
        "mudancas": mudancas,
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
        "oracle": _sonda(f"http://{_hosts.ip('oracle')}:5000/healthz"),
        "arch": _sonda(f"http://{_hosts.ip('arch')}:5000/healthz"),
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
    _gw = _hosts.ip("gateway")
    gw = _gw if any(h["ip"] == _gw for h in hosts) else (hosts[0]["ip"] if hosts else "—")
    outros = [h for h in hosts if h["ip"] != gw]
    cols = min(5, max(1, len(outros)))
    rows = (len(outros) + cols - 1) // cols if outros else 1
    W, H, cx = 900, 190 + rows * 100, 450
    partes = [f'<svg viewBox="0 0 {W} {H}" width="100%">']
    partes.append(f'<circle cx="{cx}" cy="42" r="22" fill="#10161D" stroke="#5CE1E6"/>'
                  f'<text x="{cx}" y="38" fill="#5CE1E6" font-size="11" text-anchor="middle">Internet</text>')
    partes.append(f'<line x1="{cx}" y1="64" x2="{cx}" y2="110" stroke="#00C853" stroke-width="2"/>')
    partes.append(f'<circle cx="{cx}" cy="132" r="24" fill="#0B1016" stroke="#FFC400" stroke-width="2"/>'
                  f'<text x="{cx}" y="128" fill="#00C853" font-size="11" text-anchor="middle">{_html.escape(gw)}</text>'
                  f'<text x="{cx}" y="143" fill="#7C8A99" font-size="9" text-anchor="middle">Gateway</text>')
    for i, h in enumerate(outros):
        col, row = i % cols, i // cols
        na_linha = min(cols, len(outros) - row * cols)
        x = 450 if na_linha == 1 else 90 + (W - 180) * (col / (na_linha - 1))
        y = 240 + row * 100
        nome = h.get("nome") or ""
        rotulo = nome if nome else h["ip"]
        svcs = " ".join(f"{p['porta']}/{p['servico']}" for p in h["portas"][:3])
        if h.get("sem_scan"):
            sub = (h["ip"] + " · sem scan") if nome else "sem scan"
        else:
            sub = (h["ip"] + " " + svcs).strip() if nome else svcs
        cor_tipo = _CORES_TIPO.get(h.get("tipo", "host"), "#90A4AE")
        tracejado = ' stroke-dasharray="4 3"' if h.get("sem_scan") else ""
        partes.append(f'<line x1="{cx}" y1="156" x2="{x:.0f}" y2="{y-18}" stroke="{cor_tipo}" stroke-width="2" opacity="0.55"/>')
        _icones = {"gateway": "🌐", "server": "🖥️", "notebook": "💻", "phone": "📱", "printer": "🖨️", "host": "📟"}
        partes.append(f'<g class="hostnode" data-ip="{_html.escape(h["ip"], quote=True)}">')
        partes.append(f'<text x="{x:.0f}" y="{y-26}" font-size="16" text-anchor="middle">{_icones.get(h.get("tipo", "host"), "📟")}</text>')
        partes.append(f'<circle cx="{x:.0f}" cy="{y}" r="18" fill="#0B1016" stroke="{cor_tipo}" stroke-width="2"{tracejado}/>')
        partes.append(f'<text x="{x:.0f}" y="{y+4}" fill="#E7E3F5" font-size="10" text-anchor="middle">{_html.escape(rotulo)}</text>')
        partes.append(f'<text x="{x:.0f}" y="{y+34}" fill="#7C8A99" font-size="9" text-anchor="middle">{_html.escape(sub)}</text></g>')
    partes.append("</svg>")
    return "".join(partes)


def _js_str(s):
    return str(s).replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ")


def _cor_para(nome):
    """Cor estavel por nome (mesmo algoritmo no JS: h = h*31 + code mod 360)."""
    h = 0
    for ch in str(nome or ""):
        h = (h * 31 + ord(ch)) % 360
    return f"hsl({h},65%,65%)"


_CORES_TIPO = {"gateway": "#FFC400", "server": "#5CE1E6", "notebook": "#B388FF",
               "phone": "#00C853", "printer": "#FF6B9D", "host": "#90A4AE"}


def _relativo(dt):
    try:
        seg = max(0.0, (datetime.now() - dt).total_seconds())
    except Exception:
        return ""
    if seg < 60:
        return "agora"
    if seg < 3600:
        return f"há {int(seg // 60)}min"
    if seg < 86400:
        return f"há {int(seg // 3600)}h"
    return f"há {int(seg // 86400)}d"


def _relativo_str(s):
    try:
        return _relativo(datetime.strptime(s, "%d/%m/%Y %H:%M"))
    except Exception:
        pass
    m = re.match(r"^(\d{2})/(\d{2}) (\d{2}):(\d{2})$", s or "")
    if m:
        try:
            agora = datetime.now()
            dt = datetime(agora.year, int(m.group(2)), int(m.group(1)),
                          int(m.group(3)), int(m.group(4)))
            if dt > agora:
                dt = dt.replace(year=dt.year - 1)
            return _relativo(dt)
        except Exception:
            pass
    return s or "—"


def _pill_perfil(nome):
    cor = _cor_para(nome)
    return (f'<span class="pill" style="--c:{cor};border-color:{cor};color:{cor}">'
            f'{_html.escape(nome)}</span>')


def _dot(nome):
    return f'<span class="dot" style="background:{_cor_para(nome)}"></span>'


def _donut_sev_html(agg):
    cont = agg.get("findings_por_sev") or {}
    total = sum(cont.values())
    if not total:
        return '<div class="meta">sem findings</div>'
    cores = {"Crítico": "#FF3B3B", "Alto": "#FF6B4A", "Médio": "#FFC400",
             "Baixo": "#5CE1E6", "Info": "#7C8A99"}
    ordem = ["Crítico", "Alto", "Médio", "Baixo", "Info"]
    circ = 2 * math.pi * 44
    acc = 0.0
    segs = []
    for sev in ordem:
        n = cont.get(sev, 0)
        if not n:
            continue
        dash = circ * n / total
        segs.append(
            f'<circle cx="60" cy="60" r="44" fill="none" stroke="{cores[sev]}" stroke-width="15" '
            f'stroke-dasharray="{dash:.1f} {circ - dash:.1f}" stroke-dashoffset="{-acc:.1f}" '
            f'transform="rotate(-90 60 60)"><title>{_html.escape(sev)}: {n}</title></circle>')
        acc += dash
    legenda = "".join(
        f'<div><span class="dot" style="background:{cores[s]}"></span>{_html.escape(s)}: <b>{cont[s]}</b></div>'
        for s in ordem if cont.get(s))
    return (f'<svg viewBox="0 0 120 120" width="120" height="120">'
            f'<circle cx="60" cy="60" r="44" fill="none" stroke="#1E2A35" stroke-width="15"/>'
            + "".join(segs) +
            f'<text x="60" y="66" text-anchor="middle" fill="#E7E3F5" font-size="20" font-weight="700">{total}</text></svg>'
            f'<div class="donut-leg">{legenda}</div>')


def _servicos_html(agg):
    lista = agg.get("top_portas") or []
    if not lista:
        return "sem dados"
    mx = max(p["total"] for p in lista) or 1
    return "".join(
        f'<div class="barh-row"><span>{_html.escape(p["servico"])}</span>'
        f'<div class="barh-track"><div class="barh-fill" style="width:{round(100 * p["total"] / mx)}%;background:{_cor_para(p["servico"])}"></div></div>'
        f'<b>{p["total"]}</b></div>' for p in lista)


def _linha_relatorio_html(r):
    quando = r["data"].strftime("%d/%m/%Y %H:%M")
    inv = f'{_dot(r["investigacao"])}{_html.escape(r["investigacao"])}' if r["investigacao"] else ""
    return (f'<tr class="click" data-base="{_html.escape(r["base"], quote=True)}">'
            f'<td><span title="{_html.escape(quando)}">{_html.escape(_relativo(r["data"]))}</span></td>'
            f'<td>{_pill_perfil(r["perfil"])}</td>'
            f'<td class="mono">{_html.escape(r["alvo"])}</td>'
            f'<td>{inv}</td>'
            f'<td>{_html.escape(r["host"])}</td>'
            f'<td>{len(r["portas"])}</td></tr>')


def _perfis_html(agg):
    lista = agg.get("perfis") or []
    if not lista:
        return "sem dados"
    mx = max(p["total"] for p in lista) or 1
    return "".join(
        f'<div class="barh-row"><span>{_html.escape(p["nome"])}</span>'
        f'<div class="barh-track"><div class="barh-fill" style="width:{round(100 * p["total"] / mx)}%;background:{_cor_para(p["nome"])}"></div></div>'
        f'<b>{p["total"]}</b></div>' for p in lista)


def _render_inicial(agg, st, relatorios=None):
    t = agg["totais"]
    ultimo = t["ultimo_scan"].strftime("%d/%m %H:%M") if t["ultimo_scan"] else "—"
    cards = "".join(
        f'<div class="card"><b>{_html.escape(str(v))}</b><span>{_html.escape(k)}</span></div>'
        for k, v in [("Relatórios", t["relatorios"]), ("Dispositivos", t["hosts"]),
                     ("Portas abertas", t["portas_abertas"]), ("Findings", t["findings"]),
                     ("Investigações", t.get("investigacoes", 0)),
                     ("Último scan", ultimo)])
    if agg["findings"]:
        linhas_f = []
        for f in agg["findings"]:
            ev = f.get("evidencia") or ""
            atr = f' class="click" data-ev="{_html.escape(ev, quote=True)}"' if ev else ""
            linhas_f.append(f'<tr{atr}><td><span class="pill sev-{_html.escape(f["sev"])}">{_html.escape(f["sev"])}</span></td>'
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
    def _host_label(h):
        lbl = _html.escape(h["ip"]) + (f' <span class="nomehost">({_html.escape(h["nome"])})</span>' if h.get("nome") else "")
        if h.get("sem_scan"):
            lbl += ' <span class="pill pill-gray">sem scan</span>'
        return lbl
    hosts_html = ("<table><tr><th>IP</th><th>Último scan</th><th>Scans</th><th>Portas abertas</th></tr>" +
                  "".join(f'<tr class="click" data-ip="{_html.escape(h["ip"], quote=True)}"><td class="mono">{_host_label(h)}</td><td>{_html.escape(_relativo_str(h["ultimo"]))}</td><td>{h.get("scans", 0)}</td><td>'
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
        f'<div class="invrow" data-inv="{_html.escape(i["nome"], quote=True)}">{_dot(i["nome"])}<b>{_html.escape(i["nome"])}</b> — {i["total"]} scan(s) · '
        f'{_html.escape(", ".join(i["perfis"]))} · último {_html.escape(i["ultimo"])}</div>'
        for i in agg.get("investigacoes") or []) or \
        "Nenhuma investigação ainda — use o campo Investigation na aba Scans."
    reports_html = "".join(_linha_relatorio_html(r) for r in (relatorios or [])[:25]) or \
        '<tr><td colspan="6">sem relatórios</td></tr>'
    rede = agg.get("rede") or {}
    if rede.get("total"):
        rede_txt = (f'{rede["total"]} dispositivo(s) no snapshot da LAN'
                    f' (gerado em {_html.escape(rede.get("gerado_em") or "—")}) · '
                    f'{t.get("hosts_sem_scan", 0)} sem scan ainda · tracejado = só descoberto')
    else:
        rede_txt = "Snapshot de descoberta LAN não carregado (spook-dashboard/network.json) — rode atualizar_rede.py no Arch."
    return {"__INVEST__": invest_html, "__AGORA__": _html.escape(st["agora"]), "__CARDS__": cards,
            "__MAPA__": _mapa_svg(agg["hosts"]), "__FINDINGS__": findings,
            "__HIST__": hist, "__HOSTS__": hosts_html, "__STATUS__": status_html,
            "__PERFIS__": _perfis_html(agg), "__REPORTS__": reports_html,
            "__SEVDONUT__": _donut_sev_html(agg), "__SERVICOS__": _servicos_html(agg),
            "__REDE__": _html.escape(rede_txt)}


PAGINA = """<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SPOOK Dashboard — Scans</title>
<style>
  body{background:#05070A;color:#E7E3F5;font-family:system-ui,sans-serif;font-size:15px;line-height:1.5;margin:0;padding:16px}
  ::selection{background:#00C85366}
  h1{color:#00C853;font-size:24px;margin:0;letter-spacing:.5px}
  h2{color:#FFD400;font-size:15px;margin:22px 0 8px;border-left:4px solid #00C853;padding-left:9px;text-transform:uppercase;letter-spacing:1px}
  h3{margin:0;font-size:16px;color:#00C853} h4{margin:14px 0 6px;font-size:13px;color:#FFD400;text-transform:uppercase;letter-spacing:.6px}
  .sub{color:#7C8A99;font-size:12px}
  .toolbar{position:sticky;top:0;background:rgba(5,7,10,.97);padding:10px 0;z-index:20;display:flex;gap:8px;flex-wrap:wrap;align-items:center;border-bottom:1px solid #1E2A35}
  .toolbar input,.toolbar select{background:#0B1016;color:#E7E3F5;border:1px solid #1E2A35;border-radius:6px;padding:7px 9px;font-size:13px;max-width:100%}
  .toolbar input[type=search]{min-width:200px;flex:1}
  .toolbar input:focus,.toolbar select:focus{outline:2px solid #00C85366;border-color:#00C853}
  .btn{background:#0B1016;color:#5CE1E6;border:1px solid #1E2A35;border-radius:6px;padding:7px 11px;font-size:12px;cursor:pointer;text-decoration:none;display:inline-block}
  .btn:hover{border-color:#00C853;color:#00C853}
  .btn.active{background:#00C853;color:#05070A;border-color:#00C853;font-weight:700}
  .btn:disabled{opacity:.4;cursor:default}
  kbd{background:#10161D;border:1px solid #2A3A49;border-bottom-width:2px;border-radius:4px;padding:1px 6px;font-family:ui-monospace,monospace;font-size:11px;color:#5CE1E6}
  .cards{display:flex;gap:10px;flex-wrap:wrap;margin-top:12px}
  .card{background:linear-gradient(180deg,#0D141D,#0B1016);border:1px solid #1E2A35;border-top:3px solid #00C853;border-radius:8px;padding:12px 16px;min-width:120px;flex:1}
  .card:nth-child(2){border-top-color:#FFC400}.card:nth-child(3){border-top-color:#5CE1E6}
  .card:nth-child(4){border-top-color:#FF6B4A}.card:nth-child(5){border-top-color:#B388FF}
  .card b{display:block;font-size:27px;color:#E7E3F5;white-space:nowrap;line-height:1.2}
  .card span{color:#7C8A99;font-size:12px;text-transform:uppercase;letter-spacing:.6px}
  .box{background:#0B1016;border:1px solid #1E2A35;border-radius:8px;padding:12px;margin-top:10px}
  .tablewrap{overflow-x:auto}
  table{border-collapse:collapse;width:100%;font-size:13px}
  th{color:#7C8A99;text-transform:uppercase;font-size:11px;letter-spacing:.6px}
  th,td{padding:6px 8px;text-align:left;border-bottom:1px solid #1E2A35;vertical-align:top}
  tbody tr:nth-child(even) td{background:#0D131B}
  tr.click{cursor:pointer} tr.click:hover td{background:#101A26}
  tr.sel td{background:#0E2E1D!important;box-shadow:inset 3px 0 0 #00C853}
  .mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px}
  .nomehost{color:#7C8A99}
  .pill{display:inline-block;padding:1px 9px;border:1px solid;border-radius:20px;font-size:11px;font-weight:700;white-space:nowrap;background:color-mix(in srgb,var(--c,#5CE1E6) 14%,transparent)}
  .pill-gray{--c:#90A4AE;color:#90A4AE;border-color:#90A4AE;font-weight:600}
  .sev-Crítico{--c:#FF3B3B;color:#FF3B3B;border-color:#FF3B3B}
  .sev-Alto{--c:#FF6B4A;color:#FF6B4A;border-color:#FF6B4A}
  .sev-Médio{--c:#FFC400;color:#FFC400;border-color:#FFC400}
  .sev-Baixo{--c:#5CE1E6;color:#5CE1E6;border-color:#5CE1E6}
  .sev-Info{--c:#7C8A99;color:#7C8A99;border-color:#7C8A99}
  .dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px;vertical-align:1px}
  .chips{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}
  .chip{background:#10161D;color:#7C8A99;border:1px solid #1E2A35;border-radius:20px;padding:4px 11px;font-size:12px;cursor:pointer}
  .chip.active{color:#05070A;background:#00C853;border-color:#00C853;font-weight:700}
  .findgrid{display:grid;grid-template-columns:1fr 210px;gap:16px;align-items:start}
  .donut{display:flex;align-items:center;gap:12px}
  .donut-leg{font-size:12px;color:#7C8A99;line-height:1.7}
  .bars{display:flex;align-items:flex-end;gap:3px;height:110px;overflow-x:auto}
  .bar{background:linear-gradient(180deg,#00E676,#00A152);min-width:10px;border-radius:3px 3px 0 0;flex:1}
  .dia{font-size:8px;color:#7C8A99;transform:rotate(-45deg);transform-origin:top left;white-space:nowrap}
  .barh-row{display:grid;grid-template-columns:180px 1fr 42px;gap:8px;align-items:center;margin:5px 0;font-size:12px}
  .barh-row span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .barh-track{background:#05070A;border-radius:4px;height:14px}
  .barh-fill{height:14px;border-radius:4px;background:#00C853}
  .ok{color:#00C853}.off{color:#FF3B3B}
  .invrow{cursor:pointer;padding:3px 0}.invrow:hover{color:#00C853}
  .hostnode{cursor:pointer}
  .grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px}
  .pager{display:flex;gap:8px;align-items:center;margin-top:8px;font-size:12px;color:#7C8A99}
  .meta{color:#7C8A99;font-size:12px;margin:8px 0;white-space:pre-line}
  .hidden{display:none!important}
  .modal{position:fixed;inset:0;background:rgba(0,0,0,.78);display:flex;align-items:flex-start;justify-content:center;padding:18px;z-index:50}
  .modal-box{background:#0B1016;border:1px solid #1E2A35;border-radius:10px;max-width:920px;width:100%;max-height:92vh;overflow:auto;padding:16px}
  .modal-head{display:flex;justify-content:space-between;align-items:center;gap:10px}
  pre{white-space:pre-wrap;word-break:break-word;font-size:12px;background:#05070A;padding:10px;border-radius:6px;line-height:1.45}
  .legrow{display:flex;gap:8px;align-items:center;margin:4px 0;font-size:13px}
  .swatch{display:inline-block;width:14px;height:14px;border-radius:4px;border:2px solid}
  .keys{display:grid;grid-template-columns:150px 1fr;gap:5px 14px;font-size:13px;margin:6px 0}
  .footer-hints{margin:26px 0 6px;border-top:1px solid #1E2A35;padding-top:10px;line-height:2}
  ::-webkit-scrollbar{width:9px;height:9px}::-webkit-scrollbar-thumb{background:#1E2A35;border-radius:5px}::-webkit-scrollbar-track{background:transparent}
  @media(max-width:900px){.findgrid{grid-template-columns:1fr}}
  @media(max-width:760px){.grid2{grid-template-columns:1fr}.card{min-width:100px}.card b{font-size:21px}.barh-row{grid-template-columns:120px 1fr 36px}body{padding:10px}.keys{grid-template-columns:110px 1fr}}
</style></head><body>
<h1>SPOOK Dashboard</h1>
<div class="sub">Módulo Scans — somente leitura · atualizado <span id="agora">__AGORA__</span> · <span id="attIn">att em 60s</span></div>

<div class="toolbar">
  <input type="search" id="fQ" placeholder="Buscar perfil, alvo, investigação, arquivo… ( / )">
  <select id="fPerfil"><option value="">Todos os perfis</option></select>
  <select id="fInv"><option value="">Todas as investigações</option></select>
  <input type="text" id="fHost" placeholder="Host/IP alvo ou executor" size="18">
  <button class="btn" id="btnRefresh" type="button">Atualizar (r)</button>
  <button class="btn" id="btnAuto" type="button">Auto: ligado (a)</button>
  <button class="btn" id="btnHelp" type="button">Ajuda (?)</button>
  <a class="btn" href="/api/export?tipo=findings">CSV findings</a>
  <a class="btn" href="/api/export?tipo=reports">CSV relatórios</a>
  <a class="btn" href="/api/export?tipo=hosts">CSV hosts</a>
</div>

<div class="cards" id="cards">__CARDS__</div>
<h2>Mapa de rede</h2><div class="box" id="mapa">__MAPA__</div>
<div class="sub" id="redeInfo">__REDE__</div>
<h2>Findings</h2><div class="box" id="findingsWrap"><div class="chips" id="sevChips"></div><div class="findgrid"><div class="tablewrap" id="findings">__FINDINGS__</div><div id="sevDonut" class="donut">__SEVDONUT__</div></div></div>
<h2>Investigações</h2><div class="box" id="invest">__INVEST__</div>
<h2 id="reportsSec">Relatórios recentes</h2>
<div class="box">
  <div class="tablewrap"><table>
    <tr><th>Quando</th><th>Perfil</th><th>Alvo</th><th>Investigação</th><th>Host exec.</th><th>Portas</th></tr>
    <tbody id="reportsBody">__REPORTS__</tbody>
  </table></div>
  <div class="pager">
    <button class="btn" id="btnPrev" type="button">◀ Anterior (p)</button>
    <span id="reportsInfo"></span>
    <button class="btn" id="btnNext" type="button">Próxima (n) ▶</button>
  </div>
</div>
<div class="grid2">
  <div><h2>Perfis mais usados</h2><div class="box" id="perfis">__PERFIS__</div></div>
  <div id="histBox"><h2>Histórico de scans (30 dias)</h2>
    <div style="display:flex;gap:6px;margin-bottom:6px">
      <button class="btn active" id="btnHistBarras" type="button">Barras</button>
      <button class="btn" id="btnHistArea" type="button">Área (t)</button>
    </div>
    <div class="box" style="margin-top:0"><div id="hist">__HIST__</div></div>
  </div>
</div>
<h2>Serviços mais vistos</h2><div class="box" id="servicos">__SERVICOS__</div>
<h2>Hosts e portas (estado mais recente)</h2><div class="box"><div class="tablewrap" id="hosts">__HOSTS__</div></div>
<div class="box hidden" id="hostPanel">
  <div class="modal-head"><h3 id="hostTitulo"></h3><button class="btn" type="button" onclick="closeHost()">✕ Fechar</button></div>
  <div class="meta" id="hostMeta"></div>
  <div class="tablewrap" id="hostPortas"></div>
  <h4>Relatórios recentes deste host</h4>
  <div class="tablewrap"><table><tr><th>Quando</th><th>Perfil</th><th>Alvo</th><th>Portas</th></tr><tbody id="hostRecentes"></tbody></table></div>
</div>
<h2>Estado do hub</h2><div class="box" id="status">__STATUS__</div>

<div class="sub footer-hints">Teclas: <kbd>/</kbd> buscar · <kbd>?</kbd> ajuda · <kbd>j</kbd>/<kbd>k</kbd> navegar relatórios · <kbd>Enter</kbd> abrir · <kbd>n</kbd>/<kbd>p</kbd> páginas · <kbd>r</kbd> atualizar · <kbd>a</kbd> auto · <kbd>t</kbd> gráfico · <kbd>1</kbd>–<kbd>6</kbd> seções · <kbd>Esc</kbd> fechar</div>

<div class="modal hidden" id="reportModal">
  <div class="modal-box">
    <div class="modal-head"><h3 id="repTitulo"></h3><button class="btn" type="button" onclick="closeReport()">✕ Fechar</button></div>
    <div class="meta" id="repMeta"></div>
    <div id="repStruct"></div>
    <pre id="repTexto"></pre>
  </div>
</div>

<div class="modal hidden" id="helpModal">
  <div class="modal-box">
    <div class="modal-head"><h3>Ajuda — atalhos, legenda e como ler</h3><button class="btn" type="button" onclick="closeHelp()">✕ Fechar (Esc)</button></div>

    <h4>Como ler o painel</h4>
    <div class="meta">Os cards são o resumo geral. O mapa mostra a rede: Internet → gateway → dispositivos (clique num nó para o detalhe do host). Findings são alertas derivados das portas/serviços vistos; clique num finding para abrir o relatório-evidência. Investigações agrupam scans feitos sob o mesmo nome no app; clicar filtra a tabela de relatórios. Datas aparecem relativas (“há 2h”) — passe o mouse para a data completa.</div>

    <h4>Legenda — severidade dos findings</h4>
    <div class="legrow"><span class="pill sev-Crítico">Crítico</span> exige atenção imediata (ex.: certificado expirado)</div>
    <div class="legrow"><span class="pill sev-Alto">Alto</span> risco relevante (ex.: TLS expirando)</div>
    <div class="legrow"><span class="pill sev-Médio">Médio</span> exposição a revisar (ex.: API interna na LAN)</div>
    <div class="legrow"><span class="pill sev-Baixo">Baixo</span> observação (ex.: SSH na LAN, serviço não identificado)</div>
    <div class="legrow"><span class="pill sev-Info">Info</span> informativo (ex.: DNS, relay SPOOK)</div>

    <h4>Legenda — cores do mapa (tipo de dispositivo)</h4>
    <div class="legrow"><span class="swatch" style="border-color:#FFC400"></span> gateway (roteador)</div>
    <div class="legrow"><span class="swatch" style="border-color:#5CE1E6"></span> servidor</div>
    <div class="legrow"><span class="swatch" style="border-color:#B388FF"></span> notebook</div>
    <div class="legrow"><span class="swatch" style="border-color:#00C853"></span> celular</div>
    <div class="legrow"><span class="swatch" style="border-color:#FF6B9D"></span> impressora</div>
    <div class="legrow"><span class="swatch" style="border-color:#90A4AE"></span> host genérico</div>
    <div class="legrow"><span class="swatch" style="border-color:#90A4AE;border-style:dashed"></span> <b>tracejado = “sem scan”</b>: dispositivo descoberto na LAN, mas ainda sem nenhum relatório</div>
    <div class="meta">A cor de cada perfil de scan e de cada investigação é uma identidade visual fixa derivada do nome (hash) — serve só para reconhecer o mesmo perfil/investigação em lugares diferentes, sem significado de risco.</div>

    <h4>Atalhos de teclado</h4>
    <div class="keys">
      <span><kbd>/</kbd></span><span>ir para a busca</span>
      <span><kbd>?</kbd></span><span>abrir/fechar esta ajuda</span>
      <span><kbd>j</kbd> / <kbd>k</kbd></span><span>descer / subir na tabela de relatórios</span>
      <span><kbd>Enter</kbd> ou <kbd>o</kbd></span><span>abrir o relatório selecionado</span>
      <span><kbd>n</kbd> / <kbd>p</kbd></span><span>próxima / anterior página de relatórios</span>
      <span><kbd>r</kbd></span><span>atualizar o painel agora</span>
      <span><kbd>a</kbd></span><span>ligar/desligar a atualização automática (60s)</span>
      <span><kbd>t</kbd></span><span>alternar gráfico de histórico: barras / área</span>
      <span><kbd>1</kbd> <kbd>2</kbd> <kbd>3</kbd> <kbd>4</kbd> <kbd>5</kbd> <kbd>6</kbd></span><span>ir para Findings, Relatórios, Investigações, Histórico, Hosts, Estado do hub</span>
      <span><kbd>0</kbd></span><span>voltar ao topo</span>
      <span><kbd>Esc</kbd></span><span>fechar modais/painéis e limpar a seleção</span>
    </div>
    <div class="meta">Atalhos não funcionam enquanto você digita nos campos de busca/filtros (use Esc para sair do campo).</div>

    <h4>Rede inteira (dispositivos descobertos)</h4>
    <div class="meta">Além dos hosts que aparecem nos scans, o painel pode mesclar um snapshot de descoberta da LAN (ping sweep): dispositivos sem scan entram no mapa com contorno tracejado e na tabela com o selo “sem scan”, e o detalhe do host mostra “descoberto, ainda sem scan”. Para regenerar o snapshot a partir do Arch:</div>
    <pre>python3 spook-dashboard/atualizar_rede.py --enviar</pre>
    <div class="meta">O arquivo network.json fica só no Umbrel (~/spook-dashboard/) e o dashboard apenas o lê — nada é escrito nos dados do SPOOK.</div>
  </div>
</div>

<script>
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const NL = String.fromCharCode(10);
const state = {q:'', perfil:'', inv:'', host:'', sev:'TODAS', offset:0, limite:25, auto:true, count:60, total:0, sel:-1, histTipo:'barras'};
let _ultResumo = null;
async function api(p){ const r = await fetch(p); return r.json(); }
const $ = id => document.getElementById(id);
function corPara(nome){
  let h = 0; const s = String(nome || '');
  for(let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
  return `hsl(${h},65%,65%)`;
}
function relTime(s){
  if(!s) return '—';
  let d = null;
  let m = String(s).match(/^(\\d{2})\\/(\\d{2})\\/(\\d{4}) (\\d{2}):(\\d{2})$/);
  if(m) d = new Date(+m[3], +m[2]-1, +m[1], +m[4], +m[5]);
  else {
    m = String(s).match(/^(\\d{2})\\/(\\d{2}) (\\d{2}):(\\d{2})$/);
    if(!m) return s;
    const agora = new Date();
    d = new Date(agora.getFullYear(), +m[1]-1, +m[2], +m[3], +m[4]);
    if(d > agora) d.setFullYear(d.getFullYear() - 1);
  }
  const seg = Math.max(0, (Date.now() - d.getTime()) / 1000);
  if(seg < 60) return 'agora';
  if(seg < 3600) return 'há ' + Math.floor(seg/60) + 'min';
  if(seg < 86400) return 'há ' + Math.floor(seg/3600) + 'h';
  return 'há ' + Math.floor(seg/86400) + 'd';
}
function pillPerfil(nome){
  const cor = corPara(nome);
  return `<span class="pill" style="--c:${cor};border-color:${cor};color:${cor}">${esc(nome)}</span>`;
}
function dotInv(nome){ return `<span class="dot" style="background:${corPara(nome)}"></span>`; }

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
      lista.map(f => `<tr${f.evidencia ? ` class="click" data-ev="${esc(f.evidencia)}"` : ''}><td><span class="pill sev-${esc(f.sev)}">${esc(f.sev)}</span></td><td>${esc(f.titulo)}</td><td>${esc(f.alvo)}</td><td>${esc(f.detalhe)}</td></tr>`).join('') + '</table>'
    : 'Nenhum finding para este filtro.';
}
const CORES_SEV = {'Crítico':'#FF3B3B','Alto':'#FF6B4A','Médio':'#FFC400','Baixo':'#5CE1E6','Info':'#7C8A99'};
function renderDonut(resumo){
  const cont = resumo.findings_por_sev || {};
  const ordem = ['Crítico','Alto','Médio','Baixo','Info'];
  const total = ordem.reduce((acc, s) => acc + (cont[s] || 0), 0);
  const el = $('sevDonut');
  if(!total){ el.innerHTML = '<div class="meta">sem findings</div>'; return; }
  const circ = 2 * Math.PI * 44;
  let acc = 0, segs = '';
  ordem.forEach(sev => {
    const n = cont[sev] || 0; if(!n) return;
    const dash = circ * n / total;
    segs += `<circle cx="60" cy="60" r="44" fill="none" stroke="${CORES_SEV[sev]}" stroke-width="15" stroke-dasharray="${dash.toFixed(1)} ${(circ-dash).toFixed(1)}" stroke-dashoffset="${(-acc).toFixed(1)}" transform="rotate(-90 60 60)"><title>${esc(sev)}: ${n}</title></circle>`;
    acc += dash;
  });
  const legenda = ordem.filter(s => cont[s]).map(s => `<div><span class="dot" style="background:${CORES_SEV[s]}"></span>${esc(s)}: <b>${cont[s]}</b></div>`).join('');
  el.innerHTML = `<svg viewBox="0 0 120 120" width="120" height="120"><circle cx="60" cy="60" r="44" fill="none" stroke="#1E2A35" stroke-width="15"/>${segs}<text x="60" y="66" text-anchor="middle" fill="#E7E3F5" font-size="20" font-weight="700">${total}</text></svg><div class="donut-leg">${legenda}</div>`;
}
function renderPerfis(resumo){
  const lista = resumo.perfis || [];
  if(!lista.length){ $('perfis').textContent = 'sem dados'; return; }
  const mx = Math.max(1, ...lista.map(p => p.total));
  $('perfis').innerHTML = lista.map(p =>
    `<div class="barh-row"><span title="${esc(p.nome)}">${esc(p.nome)}</span><div class="barh-track"><div class="barh-fill" style="width:${Math.round(100*p.total/mx)}%;background:${corPara(p.nome)}"></div></div><b>${p.total}</b></div>`).join('');
}
function renderServicos(resumo){
  const lista = resumo.top_portas || [];
  if(!lista.length){ $('servicos').textContent = 'sem dados'; return; }
  const mx = Math.max(1, ...lista.map(p => p.total));
  $('servicos').innerHTML = lista.map(p =>
    `<div class="barh-row"><span title="${esc(p.servico)} · ${p.hosts} host(s)">${esc(p.servico)}</span><div class="barh-track"><div class="barh-fill" style="width:${Math.round(100*p.total/mx)}%;background:${corPara(p.servico)}"></div></div><b>${p.total}</b></div>`).join('');
}
function renderHist(resumo){
  const hist = resumo.historico || [];
  $('btnHistBarras').classList.toggle('active', state.histTipo === 'barras');
  $('btnHistArea').classList.toggle('active', state.histTipo === 'area');
  if(state.histTipo === 'barras' || !hist.length){
    const max = Math.max(1, ...hist.map(h => h.total));
    $('hist').innerHTML = `<div class="bars">${hist.map(h =>
      `<div><div class="bar" style="height:${Math.round(100*h.total/max)}px" title="${esc(h.dia)}: ${h.total}"></div><div class="dia">${esc(h.dia.slice(5))}</div></div>`).join('')}</div>` || 'sem dados';
    return;
  }
  const W = 900, H = 170, pad = 34;
  const max = Math.max(1, ...hist.map(h => h.total));
  const pts = hist.map((h, i) => {
    const x = pad + (W - 2*pad) * (hist.length === 1 ? .5 : i/(hist.length-1));
    const y = H - pad - (h.total/max) * (H - 2*pad - 14);
    return [x, y, h];
  });
  const linha = pts.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
  const area = `${pad},${H-pad} ${linha} ${(W-pad).toFixed(1)},${H-pad}`;
  const pontos = pts.map(p => `<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="3.5" fill="#00C853"><title>${esc(p[2].dia)}: ${p[2].total}</title></circle>`).join('');
  $('hist').innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%">` +
    `<polygon points="${area}" fill="#00C853" opacity="0.18"/>` +
    `<polyline points="${linha}" fill="none" stroke="#00C853" stroke-width="2.5"/>${pontos}` +
    `<text x="${pad}" y="${H-10}" fill="#7C8A99" font-size="11">${esc(hist[0].dia.slice(5))}</text>` +
    `<text x="${W-pad}" y="${H-10}" fill="#7C8A99" font-size="11" text-anchor="end">${esc(hist[hist.length-1].dia.slice(5))}</text>` +
    `<text x="${pad}" y="16" fill="#7C8A99" font-size="11">máx ${max}/dia</text></svg>`;
}
function toggleHist(){
  state.histTipo = state.histTipo === 'barras' ? 'area' : 'barras';
  if(_ultResumo) renderHist(_ultResumo);
}
async function loadReports(){
  const qs = new URLSearchParams({q:state.q, perfil:state.perfil, investigation:state.inv, host:state.host, limite:state.limite, offset:state.offset});
  const d = await api('/api/reports?' + qs);
  state.total = d.total || 0;
  state.sel = -1;
  if(d.meta){
    const mantem = (id, valor, rotulo) => {
      const el = $(id); const atual = el.value;
      el.innerHTML = `<option value="">${rotulo}</option>` + (Array.isArray(valor) ? valor : []).map(v => `<option value="${esc(v)}">${esc(v)}</option>`).join('');
      if(atual && [...el.options].some(o => o.value === atual)) el.value = atual;
    };
    mantem('fPerfil', d.meta.perfis, 'Todos os perfis');
    mantem('fInv', d.meta.investigacoes, 'Todas as investigações');
    $('fPerfil').value = state.perfil; $('fInv').value = state.inv;
  }
  const itens = d.itens || [];
  $('reportsBody').innerHTML = itens.length
    ? itens.map(r => `<tr class="click" data-base="${esc(r.base)}"><td><span title="${esc(r.data)}">${esc(relTime(r.data))}</span></td><td>${pillPerfil(r.perfil)}</td><td class="mono">${esc(r.alvo)}</td><td>${r.investigacao ? dotInv(r.investigacao) + esc(r.investigacao) : ''}</td><td>${esc(r.host_exec)}</td><td>${r.portas_abertas}</td></tr>`).join('')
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
function reportRows(){ return [...$('reportsBody').querySelectorAll('tr[data-base]')]; }
function clearSel(){
  state.sel = -1;
  reportRows().forEach(tr => tr.classList.remove('sel'));
}
function moveSel(delta){
  const rows = reportRows();
  if(!rows.length) return;
  state.sel = state.sel < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, state.sel + delta));
  rows.forEach((tr, i) => tr.classList.toggle('sel', i === state.sel));
  rows[state.sel].scrollIntoView({block:'nearest'});
}
function openSelected(){
  const rows = reportRows();
  if(state.sel >= 0 && rows[state.sel]) openReport(rows[state.sel].dataset.base);
}
function gotoId(id){
  const el = $(id);
  if(el) el.scrollIntoView({behavior:'smooth', block:'start'});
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
      d.comando ? `Comando: ${d.comando}` : '', `Arquivo: ${d.base}.txt`].filter(Boolean).join(NL);
    if(d.estruturado && Array.isArray(d.estruturado.findings) && d.estruturado.findings.length){
      const linhas = d.estruturado.findings.slice(0,60).map(f =>
        f.type === 'port' ? `${f.host || ''}:${f.porta}/${f.proto} ${f.servico || ''} ${f.versao || ''}`.trim() :
        f.type === 'host_up' ? `host up: ${f.host || ''}` : (f.linha || f.type || '')).filter(Boolean);
      if(linhas.length) $('repStruct').innerHTML = `<h4>Findings estruturados (${d.estruturado.findings.length})</h4><pre>${esc(linhas.join(NL))}</pre>`;
    }
    $('repTexto').textContent = d.texto || '(vazio)';
  }catch(e){ $('repTitulo').textContent = 'Erro'; $('repTexto').textContent = String(e); }
}
function closeReport(){ $('reportModal').classList.add('hidden'); }
function openHelp(){ $('helpModal').classList.remove('hidden'); }
function closeHelp(){ $('helpModal').classList.add('hidden'); }
async function openHost(ip){
  const p = $('hostPanel'); p.classList.remove('hidden');
  $('hostTitulo').textContent = 'Carregando ' + ip + '…'; $('hostMeta').textContent=''; $('hostPortas').innerHTML=''; $('hostRecentes').innerHTML='';
  try{
    const d = await api('/api/host?ip=' + encodeURIComponent(ip));
    if(d.erro){ $('hostTitulo').textContent = 'Erro'; $('hostMeta').textContent = d.erro; return; }
    $('hostTitulo').textContent = `${d.nome ? d.nome + ' · ' : ''}${d.ip} (${d.tipo})`;
    $('hostMeta').textContent = (d.sem_scan
      ? 'Descoberto na LAN, ainda sem scan. Rode um scan (ex.: LIVE HOST) para popular portas e histórico.'
      : `Primeiro scan: ${d.primeiro || '—'} · Último scan: ${d.ultimo || '—'} · Scans envolvendo: ${d.scans}`);
    $('hostPortas').innerHTML = d.portas.length
      ? '<table><tr><th>Porta</th><th>Serviço</th><th>Versão</th><th>Desde</th></tr>' +
        d.portas.map(x => `<tr${x.base ? ` class="click" data-base="${esc(x.base)}"` : ''}><td class="mono">${x.porta}/${esc(x.proto)}</td><td>${esc(x.servico)}</td><td>${esc(x.versao)}</td><td>${esc(x.desde || '')}</td></tr>`).join('') + '</table>'
      : '<div class="meta">Nenhuma porta aberta registrada.</div>';
    $('hostRecentes').innerHTML = d.recentes.length
      ? d.recentes.map(r => `<tr class="click" data-base="${esc(r.base)}"><td><span title="${esc(r.data)}">${esc(relTime(r.data))}</span></td><td>${pillPerfil(r.perfil)}</td><td class="mono">${esc(r.alvo)}</td><td>${r.portas_abertas}</td></tr>`).join('')
      : '<tr><td colspan="4">sem relatórios</td></tr>';
    p.scrollIntoView({behavior:'smooth', block:'nearest'});
  }catch(e){ $('hostTitulo').textContent = 'Erro'; $('hostMeta').textContent = String(e); }
}
function closeHost(){ $('hostPanel').classList.add('hidden'); }

async function renderDash() {
  const [resumo, st] = await Promise.all([api('/api/summary'), api('/api/status')]);
  _ultResumo = resumo;
  $('agora').textContent = st.agora;
  const t = resumo.totais;
  $('cards').innerHTML =
    [['Relatórios', t.relatorios], ['Dispositivos', t.hosts],
     ['Portas abertas', t.portas_abertas], ['Findings', t.findings],
     ['Investigações', t.investigacoes ?? (resumo.investigacoes || []).length],
     ['Último scan', t.ultimo_scan || '—']]
    .map(([k,v]) => `<div class="card"><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join('');
  if(resumo.rede) $('redeInfo').textContent = resumo.rede.total
    ? `${resumo.rede.total} dispositivo(s) no snapshot da LAN (gerado em ${resumo.rede.gerado_em || '—'}) · ${t.hosts_sem_scan || 0} sem scan ainda · tracejado = só descoberto`
    : 'Snapshot de descoberta LAN não carregado (spook-dashboard/network.json) — rode atualizar_rede.py no Arch.';
  const hosts = resumo.hosts;
  const gw = hosts.find(h => h.tipo === 'gateway')?.ip || hosts[0]?.ip || '—';
  const outros = hosts.filter(h => h.ip !== gw);
  const W = 900, cx = W/2;
  const cols = Math.min(5, Math.max(1, outros.length));
  const rowsN = outros.length ? Math.ceil(outros.length / cols) : 1;
  const H = 190 + rowsN * 100;
  const CORES_TIPO = {gateway:'#FFC400', server:'#5CE1E6', notebook:'#B388FF', phone:'#00C853', printer:'#FF6B9D', host:'#90A4AE'};
  let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%">`;
  svg += `<circle cx="${cx}" cy="42" r="22" fill="#10161D" stroke="#5CE1E6"/><text x="${cx}" y="38" fill="#5CE1E6" font-size="11" text-anchor="middle">Internet</text>`;
  svg += `<line x1="${cx}" y1="64" x2="${cx}" y2="110" stroke="#00C853" stroke-width="2"/>`;
  svg += `<circle cx="${cx}" cy="132" r="24" fill="#0B1016" stroke="#FFC400" stroke-width="2"/><text x="${cx}" y="128" fill="#00C853" font-size="11" text-anchor="middle">${esc(gw)}</text><text x="${cx}" y="143" fill="#7C8A99" font-size="9" text-anchor="middle">Gateway</text>`;
  outros.forEach((h,i) => {
    const col = i % cols, row = Math.floor(i / cols);
    const naLinha = Math.min(cols, outros.length - row * cols);
    const x = naLinha === 1 ? 450 : 90 + (W - 180) * (col / (naLinha - 1));
    const y = 240 + row * 100;
    const cor = CORES_TIPO[h.tipo] || CORES_TIPO.host;
    const svcs = h.portas.slice(0,3).map(p => p.porta+'/'+p.servico).join(' ');
    const sub = h.sem_scan ? (h.nome ? h.ip + ' · sem scan' : 'sem scan') : (h.nome ? h.ip + ' ' + svcs : svcs);
    svg += `<line x1="${cx}" y1="156" x2="${x}" y2="${y-18}" stroke="${cor}" stroke-width="2" opacity="0.55"/>`;
    const ICONS = {gateway:'🌐', server:'🖥️', notebook:'💻', phone:'📱', printer:'🖨️', host:'📟'};
    svg += `<g class="hostnode" data-ip="${esc(h.ip)}">`;
    svg += `<text x="${x}" y="${y-26}" font-size="16" text-anchor="middle">${ICONS[h.tipo] || '📟'}</text>`;
    svg += `<circle cx="${x}" cy="${y}" r="18" fill="#0B1016" stroke="${cor}" stroke-width="2"${h.sem_scan ? ' stroke-dasharray="4 3"' : ''}/>`;
    svg += `<text x="${x}" y="${y+4}" fill="#E7E3F5" font-size="10" text-anchor="middle">${esc(h.nome || h.ip)}</text>`;
    svg += `<text x="${x}" y="${y+34}" fill="#7C8A99" font-size="9" text-anchor="middle">${esc(sub)}</text></g>`;
  });
  svg += '</svg>';
  $('mapa').innerHTML = svg;
  renderChips(resumo);
  renderFindings(resumo);
  renderDonut(resumo);
  $('invest').innerHTML = resumo.investigacoes?.length
    ? resumo.investigacoes.map(i => `<div class="invrow" data-inv="${esc(i.nome)}">${dotInv(i.nome)}<b>${esc(i.nome)}</b> — ${i.total} scan(s) · ${esc(i.perfis.join(', '))} · último ${esc(i.ultimo)}</div>`).join('')
    : 'Nenhuma investigação ainda — use o campo Investigation na aba Scans.';
  renderPerfis(resumo);
  renderServicos(resumo);
  renderHist(resumo);
  $('hosts').innerHTML = '<table><tr><th>IP</th><th>Último scan</th><th>Scans</th><th>Portas abertas</th></tr>' +
    hosts.map(h => `<tr class="click" data-ip="${esc(h.ip)}"><td class="mono">${esc(h.ip)}${h.nome ? ` <span class="nomehost">(${esc(h.nome)})</span>` : ''}${h.sem_scan ? ' <span class="pill pill-gray">sem scan</span>' : ''}</td><td><span title="${esc(h.ultimo)}">${esc(relTime(h.ultimo))}</span></td><td>${h.scans || 0}</td><td>${h.portas.map(p => p.porta + '/' + p.proto + ' ' + esc(p.servico)).join(' · ')}</td></tr>`).join('') + '</table>';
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
$('btnHelp').onclick = () => openHelp();
$('btnHistBarras').onclick = () => { state.histTipo = 'barras'; if(_ultResumo) renderHist(_ultResumo); };
$('btnHistArea').onclick = () => { state.histTipo = 'area'; if(_ultResumo) renderHist(_ultResumo); };
$('btnAuto').onclick = () => {
  state.auto = !state.auto; state.count = 60;
  $('btnAuto').textContent = state.auto ? 'Auto: ligado (a)' : 'Auto: desligado (a)';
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
$('helpModal').addEventListener('click', e => { if(e.target === $('helpModal')) closeHelp(); });

document.addEventListener('keydown', e => {
  if(e.key === 'Escape'){
    closeReport(); closeHelp(); closeHost(); clearSel();
    if(document.activeElement) document.activeElement.blur();
    return;
  }
  const tag = (document.activeElement?.tagName || '').toLowerCase();
  if(['input','select','textarea'].includes(tag)) return;
  if(!$('reportModal').classList.contains('hidden') || !$('helpModal').classList.contains('hidden')) return;
  switch(e.key){
    case '/': e.preventDefault(); $('fQ').focus(); $('fQ').select(); break;
    case '?': openHelp(); break;
    case 'r': case 'R': state.count = 60; renderDash(); loadReports(); break;
    case 'a': case 'A': $('btnAuto').click(); break;
    case 't': case 'T': toggleHist(); break;
    case 'j': case 'J': moveSel(1); break;
    case 'k': case 'K': moveSel(-1); break;
    case 'Enter': case 'o': case 'O': openSelected(); break;
    case 'n': case 'N': paginaReports(1); break;
    case 'p': case 'P': paginaReports(-1); break;
    case '1': gotoId('findingsWrap'); break;
    case '2': gotoId('reportsSec'); break;
    case '3': gotoId('invest'); break;
    case '4': gotoId('histBox'); break;
    case '5': gotoId('hosts'); break;
    case '6': gotoId('status'); break;
    case '0': window.scrollTo({top:0, behavior:'smooth'}); break;
  }
});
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
                               "portas_abertas", "status"]]
                    for h in agg_e["hosts"]:
                        linhas.append([h["ip"], h.get("nome", ""), h.get("tipo", ""),
                                       h.get("primeiro", ""), h.get("ultimo", ""),
                                       h.get("scans", 0),
                                       "; ".join("%d/%s %s" % (p["porta"], p["proto"],
                                                              p["servico"]) for p in h["portas"]),
                                       "sem scan" if h.get("sem_scan") else "com scan"])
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
