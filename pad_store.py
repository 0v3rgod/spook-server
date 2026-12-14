#!/usr/bin/env python3
"""PAD — notas do Spook (Hub local).

Um arquivo por nota em SPOOK_PAD_DIR (<SPOOK_DADOS>/pad/<id>.json), replicado
Umbrel -> Oracle via Tailscale rsync. Sem rclone e sem Google Drive:
  * hash sha256 do texto (dedupe: mesmo conteudo = nada a fazer)
  * base_hash: conflito -> cliente faz merge 3 vias
  * historico de versoes dentro do proprio arquivo (ultimas 20) + restaurar
  * lapide (removido/removido_em)
"""
import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path

_DADOS = Path(os.environ.get("SPOOK_DADOS", str(Path(__file__).resolve().parent / "data")))
_PAD_DIR = Path(os.environ.get("SPOOK_PAD_DIR", str(_DADOS / "pad")))
_PAD_DIR.mkdir(parents=True, exist_ok=True)
_LOCK = threading.RLock()
_MAX_VERSOES = 20
_MAX_TEXTO = 256 * 1024


def _agora() -> int:
    return int(time.time() * 1000)


def _hash(texto: str) -> str:
    return hashlib.sha256((texto or "").encode("utf-8")).hexdigest()


def _caminho(nid: str) -> Path:
    return _PAD_DIR / f"{nid}.json"


def _gravar_espelho(rec: dict):
    try:
        _PAD_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _caminho(rec["id"]).with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _caminho(rec["id"]))
    except Exception:
        pass


def _ler_espelho(nid: str):
    try:
        return json.loads(_caminho(nid).read_text(encoding="utf-8"))
    except Exception:
        return None


def listar() -> list:
    """Todas as notas (inclusive lapides), mais novas primeiro."""
    notas = {}
    try:
        if _PAD_DIR.exists():
            for f in _PAD_DIR.glob("*.json"):
                try:
                    r = json.loads(f.read_text(encoding="utf-8"))
                    if r.get("id"):
                        notas[r["id"]] = r
                except Exception:
                    continue
    except Exception:
        pass
    lista = []
    for r in notas.values():
        item = dict(r)
        item.pop("historico", None)
        item["n_versoes"] = len(r.get("historico") or [])
        lista.append(item)
    lista.sort(key=lambda x: (x.get("em", 0), x.get("versao", 0)), reverse=True)
    return lista


def obter(nid: str):
    return _ler_espelho(nid)


def _proxima_versao(atual) -> int:
    base = int((atual or {}).get("versao", 0)) + 1
    return max(base, 1)


def _empilha_historico(rec: dict, anterior: dict):
    if not anterior:
        return
    hist = list(rec.get("historico") or [])
    hist.append(
        {
            "em": anterior.get("em", 0),
            "device": anterior.get("device", ""),
            "hash": anterior.get("hash", ""),
            "texto": anterior.get("texto", ""),
            "versao": anterior.get("versao", 0),
        }
    )
    rec["historico"] = hist[-_MAX_VERSOES:]


def criar(titulo: str, texto: str = "", device: str = "android", nid: str = None,
          pasta: str = "") -> dict:
    agora = _agora()
    nid = nid or str(uuid.uuid4())
    rec = {
        "id": nid,
        "titulo": (titulo or "sem titulo").strip()[:120] or "sem titulo",
        "texto": (texto or "")[:_MAX_TEXTO],
        "pasta": (pasta or "").strip()[:80],
        "hash": _hash(texto),
        "em": agora,
        "device": device or "android",
        "criado_em": agora,
        "versao": 1,
        "removido": False,
        "removido_em": 0,
        "historico": [],
    }
    with _LOCK:
        _gravar_espelho(rec)
    return rec


def salvar(nid: str, titulo: str, texto: str, em: int, base_hash: str, device: str,
           pasta: str = None) -> dict:
    texto = (texto or "")[:_MAX_TEXTO]
    h = _hash(texto)
    with _LOCK:
        atual = obter(nid)
        if atual is None:
            rec = criar(titulo, texto, device, nid, pasta or "")
            rec["em"] = em or rec["em"]
            _gravar_espelho(rec)
            return {"nota": rec, "conflito": False}
        if atual.get("hash") == h and not atual.get("removido"):
            # Texto igual, mas a PASTA pode ter mudado: atualiza so a pasta
            # (bump de versao para os clientes verem a mudanca no merge).
            if pasta is not None and (pasta or "").strip()[:80] != atual.get("pasta", ""):
                rec = dict(atual)
                rec.update(
                    pasta=(pasta or "").strip()[:80],
                    em=max(int(em or 0), int(atual.get("em", 0)) + 1),
                    device=device or "android",
                    versao=_proxima_versao(atual),
                )
                _gravar_espelho(rec)
                return {"nota": rec, "conflito": False}
            return {"nota": atual, "conflito": False, "igual": True}
        if em and em < int(atual.get("em", 0)) - 500:
            return {"nota": atual, "conflito": False, "antiga": True}
        if base_hash and base_hash != atual.get("hash"):
            return {"nota": atual, "conflito": True}

        rec = dict(atual)
        _empilha_historico(rec, atual)
        rec.update(
            {
                "titulo": (titulo or atual.get("titulo") or "sem titulo").strip()[:120],
                "texto": texto,
                "pasta": (pasta if pasta is not None else atual.get("pasta", "") or "").strip()[:80],
                "hash": h,
                "em": max(int(em or 0), int(atual.get("em", 0)) + 1),
                "device": device or "android",
                "versao": _proxima_versao(atual),
                "removido": False,
                "removido_em": 0,
            }
        )
        _gravar_espelho(rec)
        return {"nota": rec, "conflito": False}


def apagar(nid: str, device: str = "android") -> dict:
    with _LOCK:
        atual = obter(nid)
        if not atual:
            return {"id": nid, "removido": True}
        rec = dict(atual)
        agora = _agora()
        rec.update(
            {
                "removido": True,
                "removido_em": agora,
                "em": max(agora, int(atual.get("em", 0)) + 1),
                "device": device or "android",
                "versao": _proxima_versao(atual),
            }
        )
        _gravar_espelho(rec)
        return rec


def historico(nid: str) -> list:
    rec = obter(nid)
    if not rec:
        return []
    hist = list(rec.get("historico") or [])
    hist.append(
        {
            "em": rec.get("em", 0),
            "device": rec.get("device", ""),
            "hash": rec.get("hash", ""),
            "texto": rec.get("texto", ""),
            "versao": rec.get("versao", 0),
            "atual": True,
        }
    )
    hist.reverse()
    return hist


def restaurar(nid: str, em: int, device: str = "android") -> dict:
    with _LOCK:
        atual = obter(nid)
        if not atual:
            return {"ok": False, "erro": "nota nao encontrada"}
        alvo = None
        for v in atual.get("historico") or []:
            if int(v.get("em", 0)) == int(em):
                alvo = v
                break
        if alvo is None and int(atual.get("em", 0)) == int(em):
            return {"ok": True, "nota": atual}
        if alvo is None:
            return {"ok": False, "erro": "versao nao encontrada"}
        rec = dict(atual)
        _empilha_historico(rec, atual)
        rec.update(
            {
                "texto": alvo.get("texto", ""),
                "hash": _hash(alvo.get("texto", "")),
                "em": max(_agora(), int(atual.get("em", 0)) + 1),
                "device": device or "android",
                "versao": _proxima_versao(atual),
            }
        )
        _gravar_espelho(rec)
        return {"ok": True, "nota": rec}


# ---- nota automatica de scan (pasta SCANS do PAD) ----
import re as _re

_SCANS_PERFIS = {
    'LIVE HOST',
    'NETWORK SCANNER',
    'COMMON PORTS',
    'FAST NMAP GATEWAY',
    'SPEED TEST',
    'SERVICES',
    'FULL PORTS',
    'OS DETECTION',
    'COMPLETE SCAN',
    'VULN SCAN',
    'VULN TARGETED',
    'BANNER GRAB',
    'AGGRESSIVE SCAN',
    'SERVICE SCAN',
    'HTTP HEADERS',
    'HTTP RESPONSE',
    'GOBUSTER DIRS',
    'NIKTO',
    'TLS AUDIT',
    'DNS RECORDS',
    'DNS ANY',
    'SUBDOMAINS',
    'SMB ENUM',
    'FTP ANON',
    'SSH AUDIT',
    'SSL/TLS INFO',
    'WHOIS',
    'PUBLIC IP',
    'MY NETWORK',
    'LOCAL ENUM',
    'SUID FIND',
    'CAPABILITIES',
    'TERMUX SERVICES',
    'WIFI INFO',
    'TCP CONNECT TEST',
    'LOG ANALYZER',
    'DEVICE HEALTH',
    'HASH ID',
    'JOHN',
    'JOHN SHOW',
    'HASHCAT MD5',
    'AUTO PENTEST',
    'WORKFLOW QUICK',
    'WORKFLOW STANDARD',
    'WORKFLOW DEEP',
}


def nota_de_scan(caminho, nome):
    """Cria/atualiza a nota do PAD (pasta SCANS) a partir do relatorio salvo.

    So scans (perfil no catalogo); diagnosticos/IP nao viram nota.
    Id deterministico pelo nome do arquivo: re-upload nao duplica a nota.
    Devolve o registro criado ou None se nao for scan.
    """
    try:
        bruto = Path(caminho).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    campos = {}
    comando = ""
    for linha in bruto.splitlines()[:25]:
        m = _re.match(r"\s*(PROFILE|TARGET|DATE|COMMAND|HOST|SOURCE|ID|INVESTIGATION)\s*:\s*(.*)", linha)
        if m and m.group(1) not in campos:
            campos[m.group(1)] = m.group(2).strip()
        if not comando and linha.strip().startswith("$ "):
            comando = linha.strip()[2:].strip()
    perfil = (campos.get("PROFILE") or "").strip()
    alvo = campos.get("TARGET", "")
    if perfil.upper() not in _SCANS_PERFIS:
        achou = next((p for p in _SCANS_PERFIS if p in perfil.upper()), None)
        if not achou:
            return None
        if not alvo:
            m = _re.search(_re.escape(achou), perfil, _re.I)
            alvo = perfil[m.end():].strip() if m else ""
        perfil = achou
    comando = comando or campos.get("COMMAND", "")
    titulo = perfil + (f" \u2014 {alvo}" if alvo else "")
    corpo = bruto
    if len(corpo) > 12000:
        corpo = corpo[:12000] + ("\n\n[... saida truncada na nota (limite 12000 caracteres); "
                                  "arquivo completo em Scans > REPORTS: %s ...]" % nome)
    linhas = [f"# {titulo}", ""]
    if alvo:
        linhas.append(f"Alvo: {alvo}")
    if campos.get("DATE"):
        linhas.append(f"Data: {campos['DATE']}")
    if comando:
        linhas.append(f"Comando: {comando}")
    if campos.get("HOST"):
        linhas.append(f"Host de execucao: {campos['HOST']}")
    linhas.append(f"Arquivo: {nome} (Scans > REPORTS)")
    _inv = campos.get("INVESTIGATION", "")
    if _inv:
        linhas.append(f"Investigacao: {_inv}")

    try:
        _ant = [n for n in listar() if (n.get("pasta") or "") == "SCANS" and not n.get("removido")
                and n.get("titulo") == titulo and n.get("texto") != bruto]
        if _ant:
            _ant.sort(key=lambda n: int(n.get("em") or 0))
            _prev = _ant[-1]
            def _portas(t):
                return set(_re.findall(r"(\d+/(?:tcp|udp))\s+open\b", t or ""))
            def _hosts(t):
                return set(_re.findall(r"scan report for (\S+)", t or ""))
            _pn, _po = _portas(bruto), _portas(_prev.get("texto") or "")
            _hn, _ho = _hosts(bruto), _hosts(_prev.get("texto") or "")
            _data_ant = time.strftime("%d/%m %H:%M", time.localtime(int(_prev.get("em") or 0) / 1000))
            linhas.append("")
            linhas.append(f"Mudancas desde {_data_ant}:")
            if _pn - _po:
                linhas.append(f"+ portas abertas: {', '.join(sorted(_pn - _po))}")
            if _po - _pn:
                linhas.append(f"- portas fechadas: {', '.join(sorted(_po - _pn))}")
            if _hn - _ho:
                linhas.append(f"+ hosts: {', '.join(sorted(_hn - _ho))}")
            if _ho - _hn:
                linhas.append(f"- hosts: {', '.join(sorted(_ho - _hn))}")
            if not (_pn ^ _po) and not (_hn ^ _ho):
                linhas.append("nenhuma mudanca (mesmas portas/hosts)")
    except Exception:
        pass
    linhas.append("")
    linhas.append("---")
    linhas.append("")
    base = Path(str(nome)).name
    for ext in (".pdf", ".docx", ".txt", ".log", ".md"):
        if base.lower().endswith(ext):
            base = base[:-len(ext)]
            break
    base = base.rstrip("_")
    return criar(titulo, "\n".join(linhas) + corpo, device="spook-scan",
                 nid=str(uuid.uuid5(uuid.NAMESPACE_URL, "spook-scan-note:" + base)),
                 pasta="SCANS")

