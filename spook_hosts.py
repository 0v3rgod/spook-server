#!/usr/bin/env python3
"""Enderecos locais do SPOOK (fora do repositorio).

O repositorio publico nao carrega IPs da rede do usuario. Cada maquina guarda
os enderecos em ~/.config/spook/hosts.json (ou no caminho de SPOOK_HOSTS_FILE):

    {
      "ips": {"arch": "...", "umbrel": "...", "oracle": "...", "poco": "...",
              "gateway": "..."},
      "urls": {"nine": "...", "dashboard": "..."},
      "lan_names": {"192.0.2.1": "gateway", "...": "..."},
      "dns_resolver": "192.0.2.1"
    }

Sem o arquivo, tudo cai em padroes neutros (127.0.0.1), sem quebrar import.
"""
import json
import os
from pathlib import Path

ARQUIVO = Path(os.environ.get("SPOOK_HOSTS_FILE")
               or (Path.home() / ".config" / "spook" / "hosts.json"))

try:
    DADOS = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    if not isinstance(DADOS, dict):
        DADOS = {}
except Exception:
    DADOS = {}


def valor(chave: str, padrao: str = "") -> str:
    """Valor de topo (ou de urls) do hosts.json; padrao se ausente."""
    v = DADOS.get(chave)
    if v in (None, "") and chave.endswith("_url"):
        v = (DADOS.get("urls") or {}).get(chave[:-4])
    if v in (None, ""):
        v = (DADOS.get("urls") or {}).get(chave)
    return padrao if v in (None, "") else str(v)


def ip(nome: str, padrao: str = "127.0.0.1") -> str:
    """IP do dispositivo pelo nome (arch/umbrel/oracle/poco/gateway/...)."""
    mapa = DADOS.get("ips") or {}
    return str(mapa.get(nome) or padrao)


def nome_host(endereco: str) -> str:
    """Nome amigavel de um IP da LAN, se configurado."""
    mapa = DADOS.get("lan_names") or {}
    return str(mapa.get(str(endereco)) or "")
