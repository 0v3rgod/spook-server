#!/usr/bin/env python3
"""
localizacao.py — Armazenamento local de localização (Arch server).

Sem nuvem e sem sincronizacao externa: os dados vivem em disco local em
~/pentestlink-servidor/localizacao.json e sao replicados para o Hub
(Umbrel/Oracle) via hub_store.py quando necessario.
"""
import datetime
import fcntl
import json
import os
import urllib.request
from pathlib import Path

LOCALIZACAO_FILE = "localizacao.json"
GEO_API = "https://ipinfo.io/json"
MAPA_TEMPLATE = "https://www.google.com/maps?q={lat},{lon}"
LOCK_FILE = "/tmp/spook_localizacao.lock"

LOCAL_FILE = str(Path.home() / "pentestlink-servidor" / LOCALIZACAO_FILE)


def _ler_local() -> dict:
    try:
        with open(LOCAL_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _escrever_local(dados: dict) -> dict:
    """Escreve localmente (fonte de verdade)."""
    lock_fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        bloco = json.dumps(dados, ensure_ascii=False)
        tmp_local = LOCAL_FILE + ".tmp"
        try:
            with open(tmp_local, "w", encoding="utf-8") as f:
                f.write(bloco)
            os.replace(tmp_local, LOCAL_FILE)
        except Exception:
            pass
        return dados
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def _ler() -> dict:
    """Leitura simples do arquivo local."""
    return _ler_local()


def _escrever(dados: dict) -> dict:
    """Escrita simples no arquivo local."""
    return _escrever_local(dados)


def hora_dict(ts=None):
    ts = ts or datetime.datetime.now().timestamp()
    return datetime.datetime.fromtimestamp(ts).strftime("%d/%m %H:%M")


def ip_geoloc() -> dict:
    try:
        with urllib.request.urlopen(GEO_API, timeout=10) as r:
            d = json.loads(r.read().decode())
        loc = d.get("loc", "")
        lat, lon = loc.split(",") if loc else ("", "")
        return {
            "ip": d.get("ip"),
            "cidade": d.get("city"),
            "regiao": d.get("region"),
            "pais": d.get("country"),
            "org": d.get("org"),
            "lat": lat,
            "lon": lon,
        }
    except Exception:
        return {}


def atualizar_arch() -> dict:
    dados = _ler()
    geo = ip_geoloc()
    if geo.get("lat") and geo.get("lon"):
        dados["arch"] = {
            "lat": geo.get("lat"),
            "lon": geo.get("lon"),
            "cidade": geo.get("cidade"),
            "regiao": geo.get("regiao"),
            "pais": geo.get("pais"),
            "org": geo.get("org"),
            "ip": geo.get("ip"),
            "hora": hora_dict(),
        }
        _escrever(dados)
    return dados


def atualizar_celular(payload: dict) -> dict:
    lat = payload.get("lat")
    lon = payload.get("lon")
    if lat is None or lon is None:
        return _ler()
    dados = _ler()
    dados["celular"] = {
        "lat": lat,
        "lon": lon,
        "precisao": payload.get("precisao"),
        "provedor": payload.get("provedor"),
        "hora": hora_dict(),
    }
    _escrever(dados)
    return dados


def _cidade(lat, lon) -> str:
    try:
        url = f"https://nominatim.openstreetmap.org/reverse?format=json&lat={lat}&lon={lon}&accept-language=pt&zoom=10"
        req = urllib.request.Request(url, headers={"User-Agent": "SPOOK/1.0 (pentestlink)"})
        with urllib.request.urlopen(req, timeout=8) as r:
            d = json.loads(r.read().decode())
        addr = d.get("address", {}) or {}
        return addr.get("city") or addr.get("town") or addr.get("village") or addr.get("municipality") or ""
    except Exception:
        return ""


def estado() -> dict:
    dados = _ler()
    cel = dados.get("celular") or {}
    # O GPS do celular (precisão ~14m) é o canônico; o do Arch vem de
    # geolocalização por IP e pode ficar a dezenas de km de distância.
    if (
        cel.get("lat") is not None
        and cel.get("lon") is not None
        and not cel.get("cidade")
    ):
        cidade = _cidade(cel["lat"], cel["lon"])
        if cidade:
            dados["celular"]["cidade"] = cidade
            _escrever(dados)
    return dados


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--arch":
        print(json.dumps(atualizar_arch(), ensure_ascii=False))
    else:
        print(json.dumps(estado(), ensure_ascii=False))