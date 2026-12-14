#!/usr/bin/env python3
"""Agenda de scans do RADAR: estado compartilhado entre o overlay e o agendador.

O overlay so mostra, adiciona e cancela. Quem executa - com o overlay aberto ou
fechado - e o spook-agendador.py, que reivindica o item vencido sob flock antes
de rodar. Assim nunca ha execucao dupla e o agendamento sobrevive a reinicios.
"""
import fcntl
import ipaddress
import json
import os
import time
import uuid
from pathlib import Path

SCAN_PRESETS = {
    "COMMON PORTS": ("nmap -sT --top-ports 100 {alvo}", "Top 100 TCP ports"),
    "SERVICE SCAN": ("nmap -sT -sV --top-ports 100 {alvo}", "Service versions on common ports"),
    "COMPLETE SCAN": ("nmap -sC -sV {alvo}", "Default scripts + version detection"),
    "FULL PORTS": ("nmap -p- --min-rate 3000 {alvo}", "All 65535 TCP ports"),
    "VULN TARGETED": ("nmap -sV --script vuln -p80,443,445,3389 {alvo}", "Vuln scripts on web/common ports"),
}


def caminho_agendados():
    return Path.home() / ".config" / "spook" / "radar_agendados.json"


def caminho_lock():
    return Path.home() / ".config" / "spook" / "radar_agendados.lock"


class Trava:
    """flock exclusivo: serializa leitura-modificacao-escrita entre processos."""

    def __enter__(self):
        arq = caminho_lock()
        arq.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(arq, "a+")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_exc):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


def ler_agendados():
    try:
        dados = json.loads(caminho_agendados().read_text(encoding="utf-8"))
    except Exception:
        return {"itens": []}
    if not isinstance(dados, dict) or not isinstance(dados.get("itens"), list):
        return {"itens": []}
    return dados


def gravar_agendados(dados, caminho=None):
    arq = Path(caminho or caminho_agendados())
    arq.parent.mkdir(parents=True, exist_ok=True)
    tmp = arq.with_name(arq.name + ".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, arq)


def adicionar(nome, alvo, minutos, recorrencia="once", dispara_em=None):
    if dispara_em is None:
        dispara_em = time.time() + max(1, min(int(minutos), 1440)) * 60
    item = {"id": uuid.uuid4().hex[:12], "nome": nome, "alvo": alvo,
            "recorrencia": recorrencia, "dispara_em": dispara_em}
    with Trava():
        dados = ler_agendados()
        dados.setdefault("itens", []).append(item)
        gravar_agendados(dados)
    return item


def proximo_disparo(item, agora=None):
    """Proximo horario de um agendamento diario/semanal (pula atrasados)."""
    agora = time.time() if agora is None else agora
    passo = 7 * 86400 if item.get("recorrencia") == "weekly" else 86400
    quando = float(item.get("dispara_em") or agora) + passo
    while quando <= agora:
        quando += passo
    return quando


def readicionar(item):
    """Reinsere um agendamento recorrente com id novo (apos executar)."""
    novo = {k: item[k] for k in ("nome", "alvo", "dispara_em", "recorrencia") if k in item}
    novo["id"] = uuid.uuid4().hex[:12]
    with Trava():
        dados = ler_agendados()
        dados.setdefault("itens", []).append(novo)
        gravar_agendados(dados)
    return novo


def cancelar(item_id=None):
    """Sem id cancela tudo; devolve quantos itens sairam."""
    with Trava():
        dados = ler_agendados()
        itens = dados.get("itens") or []
        if item_id is None:
            restantes = []
        else:
            restantes = [i for i in itens if i.get("id") != item_id]
        dados["itens"] = restantes
        gravar_agendados(dados)
    return len(itens) - len(restantes)


def reivindicar_vencidos(agora=None):
    """Remove e devolve os itens vencidos; quem chama deve executa-los."""
    agora = time.time() if agora is None else agora
    with Trava():
        dados = ler_agendados()
        itens = dados.get("itens") or []
        prontos = [i for i in itens if float(i.get("dispara_em") or 0) <= agora]
        if prontos:
            dados["itens"] = [i for i in itens if i not in prontos]
            gravar_agendados(dados)
    return prontos


def alvos_permitidos():
    try:
        from spook_hosts import DADOS
    except Exception:
        DADOS = {}
    alvos = {"127.0.0.1"}
    for nome in ("arch", "umbrel", "oracle", "poco", "gateway"):
        v = (DADOS.get("ips") or {}).get(nome)
        if v:
            alvos.add(str(v))
    for extra in (DADOS.get("scan_allowlist") or []):
        alvos.add(str(extra))
    return alvos


def alvo_permitido(alvo):
    alvo = (alvo or "").strip()
    if not alvo:
        return False
    try:
        ip_obj = ipaddress.ip_address(alvo.split("/")[0])
    except Exception:
        return alvo in alvos_permitidos()
    for item in alvos_permitidos():
        try:
            if "/" in item:
                if ip_obj in ipaddress.ip_network(item, strict=False):
                    return True
            elif ip_obj == ipaddress.ip_address(item):
                return True
        except Exception:
            continue
    return False
