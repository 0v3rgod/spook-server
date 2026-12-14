#!/usr/bin/env python3
"""Resultados estruturados de scan (sidecar .json ao lado do relatorio).

O hub (relay) chama gerar_sidecar() logo apos salvar/converter o relatorio
em _subir_relatorio; o dashboard prefere o sidecar quando ele existe e cai
para o parse do texto quando nao existe. A saida bruta continua sendo a
fonte oficial — o JSON e uma camada derivada, regeneravel a qualquer hora
a partir do .txt/.log.
"""
import json
import re
from pathlib import Path

SCHEMA = 1

RE_CAMPO = re.compile(r"^\s*(PROFILE|TARGET|DATE|HOST|COMMAND|SOURCE|ID|INVESTIGATION)\s*:\s*(.*)$")
RE_PORTA = re.compile(r"^(\d+)/(tcp|udp)\s+open\s+(\S+)(?:\s+(.*))?$")
RE_CERT_FIM = re.compile(r"Not valid after:\s*(\d{4}-\d\d-\d\d)")
RE_CERT_CN = re.compile(r"Subject: .*commonName=([^/\s]+)")
RE_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x1b\[2K")


def _parse(texto):
    texto = RE_ANSI.sub("", texto)
    campos = {}
    for linha in texto.splitlines()[:15]:
        m = RE_CAMPO.match(linha)
        if m and m.group(1) not in campos:
            campos[m.group(1)] = m.group(2).strip()
    findings = []
    atual = None
    headers = {}
    status_http = ""
    dns_nome = ""
    for linha in texto.splitlines():
        t = linha.strip()
        mh = re.match(r"Nmap scan report for (?:\S+ )?\((\d+\.\d+\.\d+\.\d+)\)", t)
        if mh:
            atual = mh.group(1)
            continue
        mh = re.match(r"Nmap scan report for (\S+)", t)
        if mh:
            atual = mh.group(1).rstrip(")")
            continue
        if "Host is up" in t and atual:
            findings.append({"type": "host_up", "host": atual})
            continue
        mp = RE_PORTA.match(t)
        if mp and atual:
            findings.append({"type": "port", "host": atual, "porta": int(mp.group(1)),
                             "proto": mp.group(2), "servico": mp.group(3),
                             "versao": (mp.group(4) or "").strip()})
            continue
        if t.startswith("+ [") and "Suggested" in t or ": " in t and t.startswith("+ ["):
            findings.append({"type": "nikto", "linha": t})
            continue
        mg = re.match(r"^/(\S+)\s+\(Status: (\d+)\)", t)
        if mg:
            findings.append({"type": "web_path", "path": "/" + mg.group(1),
                             "status": int(mg.group(2))})
            continue
        if t.startswith("HTTP/") and not status_http:
            status_http = t
            continue
        mn = re.match(r"^Name:\s*(\S+)", t)
        if mn:
            dns_nome = mn.group(1)
            continue
        ma = re.match(r"^Address:\s*(\S+)", t)
        if ma and dns_nome:
            findings.append({"type": "dns", "name": dns_nome, "address": ma.group(1)})
            continue
        mh2 = re.match(r"^([A-Za-z][A-Za-z0-9-]*):\s*(.+)$", t)
        if mh2 and status_http and " " not in mh2.group(1):
            headers[mh2.group(1)] = mh2.group(2).strip()
            continue
    certs = RE_CERT_FIM.findall(texto)
    cn = RE_CERT_CN.search(texto)
    return {
        "schema": SCHEMA,
        "profile": campos.get("PROFILE", ""),
        "target": campos.get("TARGET", ""),
        "date": campos.get("DATE", ""),
        "host_exec": campos.get("HOST", ""),
        "investigation": campos.get("INVESTIGATION", ""),
        "command": campos.get("COMMAND", ""),
        "status_http": status_http,
        "headers": headers,
        "cert_fim": certs[-1] if certs else "",
        "cert_cn": cn.group(1) if cn else "",
        "counts": {
            "portas_abertas": sum(1 for f in findings if f["type"] == "port"),
            "hosts_up": len({f["host"] for f in findings if f["type"] == "host_up"}),
            "findings": len(findings),
        },
        "findings": findings,
    }


def estruturar_texto(texto):
    return _parse(texto)


def gerar_sidecar(caminho):
    """Le o relatorio (txt/log) e grava <base>.json ao lado. Devolve o dict
    ou None se nao conseguiu ler. Nunca levanta (uso dentro do upload)."""
    try:
        caminho = Path(caminho)
        texto = caminho.read_text(encoding="utf-8", errors="ignore")[:2_000_000]
        dados = _parse(texto)
        base = caminho.name.rsplit(".", 1)[0]
        destino = caminho.with_name(base + ".json")
        tmp = destino.with_suffix(".tmp")
        tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(destino)
        return dados
    except Exception:
        return None
