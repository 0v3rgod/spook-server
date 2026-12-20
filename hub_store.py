#!/usr/bin/env python3
"""
hub_store.py — Armazenamento local do Hub SPOOK (Arch server).

Sem nuvem e sem sincronizacao externa: todos os dados vivem em disco local sob
SPOOK_DADOS e sao replicados Umbrel -> Oracle via Tailscale rsync.
Escritas sao atomicas (.tmp + os.replace) protegidas por locks.
"""
import fcntl
import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

CHAT = "chat"
MEDIA = "media"
TASKS = "tasks"
FINANCE = "finance"
ORIGEM = os.environ.get("SPOOK_ORIGEM", "arch")

_DADOS = Path(os.environ.get("SPOOK_DADOS", str(Path(__file__).resolve().parent / "data")))
# One folder per app tab. Legacy data (spook_*_local, media, livros) is
# migrated once by the deploy script; new writes always use these paths.
_READER_DIR = _DADOS / Path(os.environ.get("SPOOK_READER_DIR", "reader"))
# Public alias used by relay.py and other modules.
READER_DIR = _READER_DIR
_CHAT_DIR = _DADOS / Path(os.environ.get("SPOOK_CHAT_DIR", "chat"))
_TASKS_DIR = _DADOS / Path(os.environ.get("SPOOK_TASKS_DIR", "tasks"))
_TASKS_CACHE = _TASKS_DIR / Path(os.environ.get("SPOOK_TASKS_CACHE", "cache.json"))
_FINANCE_DIR = _DADOS / Path(os.environ.get("SPOOK_FINANCE_DIR", "finance"))
_FINANCE_CACHE = _FINANCE_DIR / Path(os.environ.get("SPOOK_FINANCE_CACHE", "cache.json"))
_MEDIA_DIR = Path(os.environ.get("SPOOK_MEDIA_DIR", str(_DADOS / "galeria")))
_RELATORIOS_DIR = Path(os.environ.get("SPOOK_RELATORIOS_DIR", str(_DADOS / "relatorios")))
LIVROS_DIR = _READER_DIR / Path(os.environ.get("SPOOK_LIVROS_DIR", "livros"))
LIVROS_ARQ_DIR = _READER_DIR / Path(os.environ.get("SPOOK_LIVROS_ARQ_DIR", "arquivos"))
READING_DIR = _READER_DIR / Path(os.environ.get("SPOOK_READING_DIR", "reading"))
LIVROS_LOCAL_DIR = _READER_DIR / Path(os.environ.get("SPOOK_LIVROS_LOCAL_DIR", "livros_local"))
READER_INBOX_DIR = _READER_DIR / Path(os.environ.get("SPOOK_READER_INBOX", "inbox"))
_HOME_DIR = _DADOS / Path(os.environ.get("SPOOK_HOME_DIR", "home"))
_LOCALIZACAO_FILE = _HOME_DIR / "localizacao.json"
_LOCALIZACAO_LOCK_PATH = "/tmp/spook_hub_localizacao.lock"

for _d in (
    _DADOS,
    _READER_DIR,
    _CHAT_DIR,
    _TASKS_DIR,
    _FINANCE_DIR,
    _MEDIA_DIR,
    _RELATORIOS_DIR,
    LIVROS_DIR,
    LIVROS_ARQ_DIR,
    READING_DIR,
    LIVROS_LOCAL_DIR,
    READER_INBOX_DIR,
    _HOME_DIR,
):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

_CHAT_LOCK = threading.RLock()
_TASKS_LOCK = threading.RLock()
_FINANCE_LOCK = threading.RLock()
_LIV_WRITE_LOCK = threading.RLock()
_LOC_LOCK = threading.RLock()


def _write_json_atomic(path: Path, data, indent=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
    os.replace(tmp, path)


# ============================ CHAT + MEDIA ============================

def _ler_chat_local():
    msgs = []
    if _CHAT_DIR.exists():
        for f in _CHAT_DIR.iterdir():
            if not f.name.endswith(".json"):
                continue
            try:
                msg = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(msg, dict) and msg.get("id"):
                    msg["_arquivo"] = str(f)
                    msgs.append(msg)
            except Exception:
                continue
    return sorted(msgs, key=lambda m: m.get("ts", 0))


def _gravar_msg_local(msg):
    _write_json_atomic(_CHAT_DIR / f"{msg['id']}.json", msg)


def _ler_msg_local(msg_id):
    try:
        return json.loads((_CHAT_DIR / f"{msg_id}.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def listar_mensagens():
    return _ler_chat_local()


def pendentes_ids():
    """IDs of messages not yet confirmed by the relay.

    The Arch local store has no outbox (messages are sent by the relay), but
    the overlay calls this function while rendering chat. Keeping the contract
    avoids an AttributeError taking down the whole chat render.
    """
    try:
        return {
            m.get("id")
            for m in _ler_chat_local()
            if m.get("id") and m.get("pendente")
        }
    except Exception:
        return set()


def apagar_mensagem(msg_id):
    with _CHAT_LOCK:
        msg = _ler_msg_local(msg_id)
        try:
            (_CHAT_DIR / f"{msg_id}.json").unlink(missing_ok=True)
        except Exception:
            pass
        arq = msg.get("arquivo", "")
        if arq:
            try:
                (_MEDIA_DIR / Path(arq).name).unlink(missing_ok=True)
            except Exception:
                pass
    return True


def enviar_texto(texto, origem=ORIGEM):
    msg = {
        "id": str(uuid.uuid4()),
        "ts": int(time.time() * 1000),
        "from": origem,
        "tipo": "texto",
        "texto": (texto or "").strip(),
        "arquivo": "",
    }
    with _CHAT_LOCK:
        _gravar_msg_local(msg)
    return msg


def enviar_texto_id(texto, origem=ORIGEM, msg_id=None, tipo="texto", arquivo=""):
    mid = msg_id or str(uuid.uuid4())
    with _CHAT_LOCK:
        existente = _ler_msg_local(mid)
        if existente:
            return existente
        msg = {
            "id": mid,
            "ts": int(time.time() * 1000),
            "from": origem,
            "tipo": tipo or "texto",
            "texto": (texto or "").strip(),
            "arquivo": arquivo or "",
        }
        _gravar_msg_local(msg)
    return msg


def enviar_arquivo(caminho, tipo="arquivo", caption="", msg_id=None):
    p = Path(caminho)
    nome_dest = f"{int(time.time() * 1000)}-{p.name}"
    destino = f"{MEDIA}/{nome_dest}"
    _MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(p, _MEDIA_DIR / nome_dest)
    msg = {
        "id": msg_id or str(uuid.uuid4()),
        "ts": int(time.time() * 1000),
        "from": ORIGEM,
        "tipo": tipo,
        "texto": caption,
        "arquivo": destino,
    }
    with _CHAT_LOCK:
        _gravar_msg_local(msg)
    return msg


def enviar_midia_server(msg_id, texto, origem, tipo, arquivo_nome, caminho_bytes):
    mid = msg_id or str(uuid.uuid4())
    seguro = Path(arquivo_nome).name
    _MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    dest = _MEDIA_DIR / seguro
    src = Path(caminho_bytes)
    if src.exists() and src.resolve() != dest.resolve():
        shutil.copyfile(src, dest)
    with _CHAT_LOCK:
        existente = _ler_msg_local(mid)
        if existente:
            return existente
        msg = {
            "id": mid,
            "ts": int(time.time() * 1000),
            "from": origem,
            "tipo": tipo or "arquivo",
            "texto": (texto or "").strip(),
            "arquivo": f"{MEDIA}/{seguro}",
        }
        _gravar_msg_local(msg)
    return msg


def baixar_midia(nome):
    seguro = Path(str(nome).rsplit("/", 1)[-1]).name
    destino = _MEDIA_DIR / seguro
    if destino.exists() and destino.stat().st_size > 0:
        return str(destino)
    return None


def listar_media():
    nomes = set()
    try:
        if _MEDIA_DIR.exists():
            for f in _MEDIA_DIR.iterdir():
                if f.is_file() and f.stat().st_size > 0:
                    nomes.add(f.name)
    except Exception:
        pass
    return sorted(nomes)


# ============================ TASKS ============================

def _ler_cache_tasks():
    try:
        d = json.loads(_TASKS_CACHE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and "tasks" in d:
            return {t["id"]: t for t in d["tasks"] if isinstance(t, dict) and t.get("id")}
    except Exception:
        pass
    return {}


def _salvar_cache_tasks(tasks_dict):
    try:
        _write_json_atomic(_TASKS_CACHE, {"tasks": list(tasks_dict.values())})
    except Exception:
        pass


def _gravar_task_local(task):
    if not task or not task.get("id"):
        return
    _write_json_atomic(_TASKS_DIR / f"{task['id']}.json", task)


_PRIO_ORDEM = {"alta": 0, "media": 1, "baixa": 2}
_RECORRENCIA_MS = {"diaria": 86_400_000, "semanal": 604_800_000}
_CAMPOS_META = ("prioridade", "notas", "recorrencia")


def _chave_task(t):
    """Pendentes primeiro; com vencimento antes de sem vencimento; atrasadas /
    mais próximas primeiro; prioridade desempata; por fim as mais recentes."""
    feito = bool(t.get("feito"))
    due = int(t.get("due_date") or 0)
    prio = _PRIO_ORDEM.get(str(t.get("prioridade") or "").lower(), 1)
    ts = int(t.get("ts") or 0)
    if feito:
        return (1, 0, 0, 0, -ts)
    return (0, 0 if due else 1, due, prio, -ts)


def _sorted_tasks(merged: dict):
    return sorted(merged.values(), key=_chave_task)


def _carregar_todas_tasks_disco():
    locais = {}
    if _TASKS_DIR.exists():
        for f in _TASKS_DIR.glob("*.json"):
            if f.name == "tasks.json":
                continue
            try:
                t = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(t, dict) and t.get("id"):
                    locais[t["id"]] = t
            except Exception:
                continue
    return locais


def listar_tasks():
    with _TASKS_LOCK:
        locais = _carregar_todas_tasks_disco()
        _salvar_cache_tasks(locais)
    return _sorted_tasks(locais)


def salvar_tasks(tasks):
    with _TASKS_LOCK:
        locais = _carregar_todas_tasks_disco()
        for t in tasks or []:
            if not isinstance(t, dict) or not t.get("id"):
                continue
            locais[t["id"]] = t
            _gravar_task_local(t)
        _salvar_cache_tasks(locais)


def criar_task(titulo, due_date=None, task_id=None, prioridade=None, notas=None, recorrencia=None):
    tid = str(task_id or "").strip() or str(uuid.uuid4())
    nova = {
        "id": tid,
        "titulo": (titulo or "").strip(),
        "feito": False,
        "criado_por": ORIGEM,
        "ts": int(time.time() * 1000),
    }
    if due_date:
        nova["due_date"] = int(due_date)
    for campo, valor in (("prioridade", prioridade), ("notas", notas), ("recorrencia", recorrencia)):
        valor = str(valor or "").strip()
        if valor:
            nova[campo] = valor
    with _TASKS_LOCK:
        merged = _carregar_todas_tasks_disco()
        if tid in merged:
            return merged[tid], _sorted_tasks(merged)
        merged[tid] = nova
        _salvar_cache_tasks(merged)
        _gravar_task_local(nova)
    return nova, _sorted_tasks(merged)


def _criar_proxima_recorrencia(merged, antiga):
    """Cria a próxima ocorrência de uma task recorrente que acabou de ser
    concluída. A nova due_date avança de período em período até o futuro."""
    periodo = _RECORRENCIA_MS.get(str(antiga.get("recorrencia") or "").lower())
    due = int(antiga.get("due_date") or 0)
    if not periodo or not due:
        return None
    agora = int(time.time() * 1000)
    proxima = due + periodo
    while proxima <= agora:
        proxima += periodo
    nova = {
        "id": str(uuid.uuid4()),
        "titulo": antiga.get("titulo") or "",
        "feito": False,
        "criado_por": antiga.get("criado_por") or ORIGEM,
        "ts": agora,
        "due_date": proxima,
    }
    for campo in ("prioridade", "notas", "recorrencia"):
        if antiga.get(campo):
            nova[campo] = antiga[campo]
    merged[nova["id"]] = nova
    _gravar_task_local(nova)
    return nova


def marcar_task(task_id, feito, due_date=None):
    agora = int(time.time() * 1000)
    with _TASKS_LOCK:
        merged = _carregar_todas_tasks_disco()
        if task_id not in merged:
            return _sorted_tasks(merged)
        antiga = merged[task_id]
        update = {"feito": bool(feito), "ts": agora}
        if due_date is not None and due_date:
            update["due_date"] = int(due_date)
        merged[task_id] = {**antiga, **update}
        _salvar_cache_tasks(merged)
        _gravar_task_local(merged[task_id])
        if feito and not antiga.get("feito"):
            if _criar_proxima_recorrencia(merged, antiga):
                _salvar_cache_tasks(merged)
    return _sorted_tasks(merged)


def atualizar_task_meta(task_id, updates):
    """Atualiza prioridade/notas/recorrência. Só mexe nos campos presentes em
    `updates`; valor vazio remove o campo."""
    agora = int(time.time() * 1000)
    with _TASKS_LOCK:
        merged = _carregar_todas_tasks_disco()
        if task_id not in merged:
            return _sorted_tasks(merged)
        t = dict(merged[task_id])
        for campo in _CAMPOS_META:
            if campo not in (updates or {}):
                continue
            valor = str(updates.get(campo) or "").strip()
            if valor:
                t[campo] = valor
            else:
                t.pop(campo, None)
        t["ts"] = agora
        merged[task_id] = t
        _salvar_cache_tasks(merged)
        _gravar_task_local(t)
    return _sorted_tasks(merged)


def atualizar_task(task_id, updates):
    feito = updates.get("feito")
    due_date = updates.get("due_date")
    if feito is None and due_date is None:
        return listar_tasks()
    if feito is None:
        with _TASKS_LOCK:
            merged = _carregar_todas_tasks_disco()
            feito = (merged.get(task_id) or {}).get("feito", False)
    return marcar_task(task_id, feito, due_date=due_date)


def atualizar_task_due_date(task_id, due_date):
    agora = int(time.time() * 1000)
    with _TASKS_LOCK:
        merged = _carregar_todas_tasks_disco()
        if task_id not in merged:
            return _sorted_tasks(merged)
        t = dict(merged[task_id])
        if due_date:
            t["due_date"] = int(due_date)
        else:
            t.pop("due_date", None)
        t["ts"] = agora
        merged[task_id] = t
        _salvar_cache_tasks(merged)
        _gravar_task_local(t)
    return _sorted_tasks(merged)


def apagar_task(task_id):
    with _TASKS_LOCK:
        merged = _carregar_todas_tasks_disco()
        merged.pop(task_id, None)
        _salvar_cache_tasks(merged)
        try:
            (_TASKS_DIR / f"{task_id}.json").unlink(missing_ok=True)
        except Exception:
            pass
    return _sorted_tasks(merged)


# ============================ FINANCE (field-level + per-installment LWW) ============================

FORMAS_A_VISTA = {
    "pix",
    "cartão de débito", "cartao de debito", "debit card",
    "dinheiro", "cash",
    "transferência", "transferencia", "transfer",
    "boleto",
}

_FINANCE_TRACKED_FIELDS = (
    "title",
    "total_amount",
    "category",
    "purchase_date",
    "installments",
    "installment_amount",
    "first_due_date",
    "payment_method",
    "card_id",
    "removido",
)

_FIELD_TS_ALIASES = {
    "description": "title",
    "titulo": "title",
    "totalAmount": "total_amount",
    "valorTotal": "total_amount",
    "purchaseDate": "purchase_date",
    "dataCompra": "purchase_date",
    "installmentAmount": "installment_amount",
    "valorParcela": "installment_amount",
    "firstDueDate": "first_due_date",
    "primeiroVencimento": "first_due_date",
    "paymentMethod": "payment_method",
    "formaPagamento": "payment_method",
    "cardId": "card_id",
    "removed": "removido",
}


def _normaliza_field_ts(fts):
    if not isinstance(fts, dict):
        return {}
    out = {}
    for k, v in fts.items():
        canon = _FIELD_TS_ALIASES.get(k, k)
        try:
            ts_val = int(v or 0)
        except (TypeError, ValueError):
            ts_val = 0
        if ts_val > 0 and canon in _FINANCE_TRACKED_FIELDS:
            out[canon] = max(out.get(canon, 0), ts_val)
    return out


def _normaliza_expense(d, partial=False):
    """Aceita camelCase (overlay/Android) e PT e devolve formato canonico."""
    if not isinstance(d, dict):
        return d
    d = dict(d)
    mapa = {
        "paymentMethod": "payment_method",
        "formaPagamento": "payment_method",
        "totalAmount": "total_amount",
        "valorTotal": "total_amount",
        "purchaseDate": "purchase_date",
        "dataCompra": "purchase_date",
        "installmentAmount": "installment_amount",
        "valorParcela": "installment_amount",
        "firstDueDate": "first_due_date",
        "primeiroVencimento": "first_due_date",
        "description": "title",
        "titulo": "title",
        "cardId": "card_id",
        "removed": "removido",
        "removedAt": "removidoEm",
    }
    for origem, destino in mapa.items():
        if destino not in d and origem in d and d.get(origem) not in (None, ""):
            d[destino] = d[origem]
        elif destino not in d and origem in d and d.get(origem) is False:
            d[destino] = d[origem]
    if "field_ts" in d:
        d["field_ts"] = _normaliza_field_ts(d["field_ts"])
    if not partial or "payment_method" in d:
        forma = d.get("payment_method") or "pix"
        if isinstance(forma, str):
            forma = forma.strip().lower()
            forma = {
                "cartao de credito": "credit card",
                "cartão de crédito": "credit card",
                "cartao de debito": "debit card",
                "cartão de débito": "debit card",
                "dinheiro": "cash",
                "transferencia": "transferência",
                "transfer": "transferência",
            }.get(forma, forma)
            d["payment_method"] = forma
    return d


def _normaliza_parcelas(parcelas, default_ts=0):
    out = []
    if not isinstance(parcelas, list):
        return out
    for idx, p in enumerate(parcelas):
        if not isinstance(p, dict):
            continue
        np = dict(p)
        num = np.get("installment_number")
        try:
            num = int(num) if num is not None else (idx + 1)
        except (TypeError, ValueError):
            num = idx + 1
        np["installment_number"] = num
        if "updated_at" not in np or np.get("updated_at") is None:
            np["updated_at"] = int(np.get("em") or default_ts or 0)
        else:
            try:
                np["updated_at"] = int(np["updated_at"] or 0)
            except (TypeError, ValueError):
                np["updated_at"] = int(default_ts or 0)
        out.append(np)
    return out


def _merge_expense(existing: dict, incoming: dict, now: int = None) -> dict:
    """Merge deterministico campo-a-campo (field_ts) e parcela-a-parcela."""
    now = now or int(time.time() * 1000)
    ex = _normaliza_expense(existing or {}, partial=False)
    inc = _normaliza_expense(incoming or {}, partial=True)

    ex_em = int(ex.get("em") or 0)
    inc_em = int(inc.get("em") or now)

    ex_fts = _normaliza_field_ts(ex.get("field_ts"))
    inc_fts = _normaliza_field_ts(inc.get("field_ts"))

    merged = dict(ex)
    merged["id"] = str(ex.get("id") or inc.get("id") or "")
    if not merged.get("origem"):
        merged["origem"] = inc.get("origem") or ORIGEM
    if not merged.get("created_at") and inc.get("created_at"):
        merged["created_at"] = inc.get("created_at")

    merged_fts = {}
    for field in _FINANCE_TRACKED_FIELDS:
        ex_has = field in ex and (ex[field] is not None or field == "card_id")
        inc_has = field in inc and (inc[field] is not None or field == "card_id")

        t_ex = int(ex_fts.get(field) or (ex_em if ex_has else 0))
        t_inc = int(inc_fts.get(field) or (inc_em if inc_has else 0))

        if inc_has and (not ex_has or t_inc >= t_ex):
            merged[field] = inc[field]
            merged_fts[field] = t_inc
            if field == "removido":
                if inc.get("removido"):
                    merged["removidoEm"] = int(inc.get("removidoEm") or t_inc or now)
                else:
                    merged["removidoEm"] = 0
        elif ex_has:
            merged[field] = ex[field]
            merged_fts[field] = t_ex
            if field == "removido" and ex.get("removido"):
                merged["removidoEm"] = int(ex.get("removidoEm") or t_ex)

    # Merge parcelas por installment_number
    ex_parcelas = _normaliza_parcelas(ex.get("parcelas") or [], default_ts=ex_em)
    if "parcelas" in inc and isinstance(inc.get("parcelas"), list):
        inc_parcelas = _normaliza_parcelas(inc.get("parcelas") or [], default_ts=inc_em)
        ex_map = {p["installment_number"]: p for p in ex_parcelas}
        inc_map = {p["installment_number"]: p for p in inc_parcelas}

        ex_struct_ts = max(
            merged_fts.get("installments", 0) if not (inc_fts.get("installments", 0) > ex_fts.get("installments", 0)) else 0,
            ex_fts.get("installments", ex_em if ex_parcelas else 0),
        )
        inc_struct_ts = inc_fts.get("installments", inc_em if inc_parcelas else 0)
        if len(ex_parcelas) != len(inc_parcelas) and len(inc_parcelas) > 0:
            if inc_struct_ts >= ex_struct_ts:
                numeros = sorted(inc_map.keys())
            else:
                numeros = sorted(ex_map.keys())
        else:
            numeros = sorted(set(ex_map.keys()) | set(inc_map.keys()))

        merged_parcelas = []
        for num in numeros:
            pa = ex_map.get(num)
            pb = inc_map.get(num)
            if pa and not pb:
                merged_parcelas.append(pa)
            elif pb and not pa:
                merged_parcelas.append(pb)
            else:
                ta = int(pa.get("updated_at") or ex_em or 0)
                tb = int(pb.get("updated_at") or inc_em or 0)
                if tb > ta or (tb == ta and inc_em >= ex_em):
                    vencedor = dict(pb)
                    if not vencedor.get("id") and pa.get("id"):
                        vencedor["id"] = pa["id"]
                    vencedor["updated_at"] = max(ta, tb)
                    merged_parcelas.append(vencedor)
                else:
                    vencedor = dict(pa)
                    if not vencedor.get("id") and pb.get("id"):
                        vencedor["id"] = pb["id"]
                    vencedor["updated_at"] = max(ta, tb)
                    merged_parcelas.append(vencedor)
        merged["parcelas"] = merged_parcelas
        merged["installments"] = len(merged_parcelas) if merged_parcelas else merged.get("installments", 0)
    else:
        merged["parcelas"] = ex_parcelas

    merged["field_ts"] = merged_fts
    max_p_ts = max((int(p.get("updated_at") or 0) for p in (merged.get("parcelas") or [])), default=0)
    max_f_ts = max((int(v) for v in merged_fts.values()), default=0)
    merged["em"] = max(ex_em, inc_em, max_p_ts, max_f_ts)
    return merged


def _gravar_finance_local(expense):
    try:
        _write_json_atomic(_FINANCE_DIR / f"{expense['id']}.json", expense)
    except Exception:
        pass


def _carregar_finance_disco():
    locais = {}
    if _FINANCE_DIR.exists():
        for f in _FINANCE_DIR.glob("*.json"):
            try:
                e = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(e, dict) and e.get("id"):
                    locais[e["id"]] = e
            except Exception:
                continue
    return locais


def _ler_cache_finance():
    if _FINANCE_CACHE.exists():
        try:
            d = json.loads(_FINANCE_CACHE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return _carregar_finance_disco()


def _salvar_cache_finance(merged):
    try:
        _write_json_atomic(_FINANCE_CACHE, merged)
    except Exception:
        pass


def _sorted_expenses(merged: dict):
    return sorted(merged.values(), key=lambda e: (-e.get("em", 0)))


def _reparar_avista(expenses):
    result = {}
    for fid, e in expenses.items():
        if e.get("removido"):
            continue
        result[fid] = e
    mudou = {}
    agora = int(time.time() * 1000)
    for e in result.values():
        forma = (e.get("payment_method") or e.get("formaPagamento") or "").lower()
        if forma not in FORMAS_A_VISTA:
            continue
        parcelas = e.get("parcelas", [])
        if len(parcelas) != 1:
            continue
        devendo = [p for p in parcelas if not p.get("paga")]
        if not devendo:
            continue
        for p in devendo:
            p["paga"] = True
            if not p.get("paidDate"):
                p["paidDate"] = agora
            p["updated_at"] = agora
        e["em"] = max(int(e.get("em") or 0), agora)
        mudou[e["id"]] = e
    if mudou:
        with _FINANCE_LOCK:
            merged = _carregar_finance_disco()
            merged.update(mudou)
            _salvar_cache_finance(merged)
            for e in mudou.values():
                _gravar_finance_local(e)
    return result


def listar_expenses(incluir_removidos=False):
    with _FINANCE_LOCK:
        locais = _carregar_finance_disco()
        _salvar_cache_finance(locais)
    if incluir_removidos:
        _reparar_avista(locais)
        return _sorted_expenses(locais)
    return _sorted_expenses(_reparar_avista(locais))


def criar_expense(expense_data):
    agora = int(time.time() * 1000)
    expense_data = _normaliza_expense(expense_data or {}, partial=False)
    fid = str(expense_data.get("id") or "").strip() or str(uuid.uuid4())
    em = int(expense_data.get("em") or agora)
    payment_method = (expense_data.get("payment_method") or "pix").lower()
    is_avista = payment_method in FORMAS_A_VISTA

    parcelas = expense_data.get("parcelas")
    if not isinstance(parcelas, list) or not parcelas:
        try:
            installments = int(expense_data.get("installments") or 1)
        except (TypeError, ValueError):
            installments = 1
        installments = max(1, installments)
        installment_amount = expense_data.get("installment_amount", 0)
        first_due = expense_data.get("first_due_date", em)
        parcelas = []
        base_due = first_due
        for i in range(installments):
            if i > 0:
                base_due += 30 * 24 * 60 * 60 * 1000
            parcelas.append({
                "installment_number": i + 1,
                "valor": installment_amount,
                "dueDate": base_due,
                "paga": is_avista,
                "paidDate": em if is_avista else None,
                "updated_at": em,
            })
    else:
        parcelas = _normaliza_parcelas(parcelas, default_ts=em)

    if is_avista:
        for _p in parcelas:
            _p["paga"] = True
            if not _p.get("paidDate"):
                _p["paidDate"] = em
            if not _p.get("updated_at"):
                _p["updated_at"] = em

    nova = {
        **{k: v for k, v in expense_data.items() if k not in ("parcelas", "payment_method", "id")},
        "id": fid,
        "em": em,
        "origem": expense_data.get("origem") or ORIGEM,
        "title": expense_data.get("title") or "Despesa",
        "parcelas": parcelas,
        "installments": len(parcelas),
        "payment_method": payment_method,
    }
    fts = _normaliza_field_ts(expense_data.get("field_ts"))
    for field in _FINANCE_TRACKED_FIELDS:
        if field in nova and field not in fts:
            fts[field] = em
    nova["field_ts"] = fts

    with _FINANCE_LOCK:
        merged = _carregar_finance_disco()
        if fid in merged:
            nova = _merge_expense(merged[fid], nova, now=agora)
        merged[fid] = nova
        _salvar_cache_finance(merged)
        _gravar_finance_local(nova)
    return nova, _sorted_expenses(merged)


def atualizar_expense(expense_id, updates):
    agora = int(time.time() * 1000)
    updates = _normaliza_expense(updates or {}, partial=True)
    with _FINANCE_LOCK:
        merged = _carregar_finance_disco()
        existing = merged.get(expense_id)
        if existing is None:
            if updates.get("title") or updates.get("parcelas"):
                updates["id"] = expense_id
                nova, lista = criar_expense(updates)
                return lista
            return _sorted_expenses(merged)
        if "em" not in updates or not updates.get("em"):
            updates["em"] = agora
        # So carimba um campo quando o VALOR realmente mudou: o Android manda
        # todos os campos no payload, e carimbar tudo faria um campo intocado
        # sobrescrever uma edicao mais nova feita em outro aparelho.
        fts = _normaliza_field_ts(updates.get("field_ts"))
        inc_em = int(updates["em"])
        for field in _FINANCE_TRACKED_FIELDS:
            if field not in updates or field in fts:
                continue
            atual = existing.get(field)
            novo = updates.get(field)
            if field == "removido":
                mudou = bool(novo) != bool(atual)
            elif field == "card_id":
                atual_norm = atual if atual not in (None, "") else None
                novo_norm = novo if novo not in (None, "") else None
                mudou = novo_norm != atual_norm
            else:
                mudou = novo != atual
            if mudou:
                fts[field] = inc_em
        updates["field_ts"] = fts
        atualizada = _merge_expense(existing, updates, now=agora)
        merged[expense_id] = atualizada
        _salvar_cache_finance(merged)
        _gravar_finance_local(atualizada)
    return _sorted_expenses(merged)


def apagar_expense(expense_id, em=None):
    agora = int(em or int(time.time() * 1000))
    with _FINANCE_LOCK:
        merged = _carregar_finance_disco()
        base = merged.get(expense_id) or {"id": expense_id, "title": "", "parcelas": []}
        patch = {
            "id": expense_id,
            "removido": True,
            "removidoEm": agora,
            "em": agora,
            "field_ts": {"removido": agora},
        }
        lapide = _merge_expense(base, patch, now=agora)
        merged[expense_id] = lapide
        _salvar_cache_finance(merged)
        _gravar_finance_local(lapide)
    return _sorted_expenses(merged)


def atualizar_parcela(expense_id, parcela_index, updates):
    agora = int(time.time() * 1000)
    updates = dict(updates or {})
    with _FINANCE_LOCK:
        merged = _carregar_finance_disco()
        expense = merged.get(expense_id)
        if not expense:
            return _sorted_expenses(merged)
        parcelas = _normaliza_parcelas(expense.get("parcelas") or [], default_ts=int(expense.get("em") or 0))
        if not (0 <= parcela_index < len(parcelas)):
            return _sorted_expenses(merged)
        atual_p = dict(parcelas[parcela_index])
        ts_novo = int(updates.get("updated_at") or agora)
        ts_antigo = int(atual_p.get("updated_at") or 0)
        if ts_novo >= ts_antigo:
            atual_p.update(updates)
            atual_p["updated_at"] = ts_novo
            if "paga" in updates and updates["paga"] and not atual_p.get("paidDate"):
                atual_p["paidDate"] = ts_novo
            elif "paga" in updates and not updates["paga"]:
                atual_p["paidDate"] = None
            parcelas[parcela_index] = atual_p
            expense["parcelas"] = parcelas
            expense["em"] = max(int(expense.get("em") or 0), ts_novo)
            merged[expense_id] = expense
            _salvar_cache_finance(merged)
            _gravar_finance_local(expense)
    return _sorted_expenses(merged)


def listar_parcelas_por_mes(ano, mes):
    expenses = listar_expenses()
    resultado = {}
    for exp in expenses:
        if exp.get("removido"):
            continue
        for i, p in enumerate(exp.get("parcelas", [])):
            if p.get("paga"):
                continue
            due = p.get("dueDate") or p.get("due_date")
            if not due:
                continue
            dt = datetime.fromtimestamp(due / 1000)
            if dt.year == ano and dt.month == mes:
                dia = dt.day
                resultado.setdefault(dia, []).append({
                    "expense_id": exp["id"],
                    "expense_title": exp.get("title") or exp.get("titulo") or "Despesa",
                    "parcela_index": i,
                    "valor": p.get("valor", 0),
                    "due_date": due,
                    "paga": p.get("paga", False),
                })
    return resultado


# ============================ LIVROS (prateleira + posicoes) ============================

def _book_id_ok(book_id):
    b = str(book_id or "").strip().lower()
    if len(b) != 64:
        return None
    if any(c not in "0123456789abcdef" for c in b):
        return None
    return b


def _mime_de(ext):
    return {
        "pdf": "application/pdf",
        "epub": "application/epub+zip",
    }.get((ext or "").lower(), "application/octet-stream")


def _sha256_arquivo(caminho):
    h = hashlib.sha256()
    with open(caminho, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _path_livro(book_id):
    return LIVROS_DIR / f"{book_id}.json"


def _registro_novo(book_id):
    return {
        "schema": 2,
        "bookId": book_id,
        "titulo": "",
        "ext": "",
        "mimeType": "",
        "tamanho": 0,
        "criadoEm": 0,
        "criadoPor": "",
        "atualizadoEm": 0,
        "done": False,
        "doneEm": 0,
        "donePor": "",
        "removido": False,
        "removidoEm": 0,
        "removidoPor": "",
        "arquivo": {"noDrive": False, "nome": None, "tamanho": 0, "enviadoEm": 0},
        "posicoes": {},
        "retomar": {"page": 0, "offsetY": 0.0, "percent": 0.0, "device": "", "em": 0},
    }


def obter_livro(book_id):
    b = _book_id_ok(book_id)
    if not b:
        return None
    try:
        p = _path_livro(b)
        if not p.exists():
            return None
        r = json.loads(p.read_text(encoding="utf-8"))
        base = _registro_novo(b)
        base.update(r or {})
        base["arquivo"] = {**_registro_novo(b)["arquivo"], **(r.get("arquivo") or {})}
        base["retomar"] = {**_registro_novo(b)["retomar"], **(r.get("retomar") or {})}
        base["posicoes"] = r.get("posicoes") or {}
        base["bookId"] = b
        return base
    except Exception:
        return None


def _gravar_livro(rec, forcar_espelho=False):
    b = rec["bookId"]
    p = _path_livro(b)
    with _LIV_WRITE_LOCK:
        _write_json_atomic(p, rec, indent=2)
    return rec


def listar_livros(incluir_removidos=False):
    out = []
    try:
        for p in LIVROS_DIR.glob("*.json"):
            r = obter_livro(p.stem)
            if not r:
                continue
            if not incluir_removidos and r.get("removido"):
                continue
            disp = bool(caminho_arquivo_livro(r["bookId"]))
            r["disponivel"] = disp
            r["noDrive"] = disp or bool((r.get("arquivo") or {}).get("noDrive"))
            out.append(r)
    except Exception:
        return []
    out.sort(key=lambda x: (x.get("retomar") or {}).get("em") or x.get("atualizadoEm") or 0, reverse=True)
    return out


def _posicao_ou_zero(d):
    return {
        "page": int(d.get("page") or 0),
        "offsetY": float(d.get("offsetY") or 0.0),
        "percent": float(d.get("percent") or 0.0),
        "em": int(d.get("em") or 0),
    }


def atualizar_livro(book_id, patch):
    b = _book_id_ok(book_id)
    if not b:
        return None
    d = patch or {}
    with _LIV_WRITE_LOCK:
        rec = obter_livro(b) or _registro_novo(b)
        agora = int(time.time() * 1000)
        device = str(d.get("deviceId") or d.get("dispositivo") or "").strip()[:48]

        for campo in ("titulo", "ext", "mimeType"):
            if d.get(campo) and not rec.get(campo):
                rec[campo] = str(d[campo])[:400]
        if d.get("tamanho") and not rec.get("tamanho"):
            try:
                rec["tamanho"] = int(d["tamanho"])
            except Exception:
                pass
        if not rec.get("mimeType") and rec.get("ext"):
            rec["mimeType"] = _mime_de(rec["ext"])
        if not rec.get("criadoEm"):
            rec["criadoEm"] = agora
            rec["criadoPor"] = device

        if "done" in d:
            done_em = int(d.get("doneEm") or agora)
            if done_em >= int(rec.get("doneEm") or 0):
                rec["done"] = bool(d.get("done"))
                rec["doneEm"] = done_em
                rec["donePor"] = str(d.get("donePor") or device)

        if "removido" in d:
            rem_em = int(d.get("removidoEm") or agora)
            if rem_em >= int(rec.get("removidoEm") or 0):
                rec["removido"] = bool(d.get("removido"))
                rec["removidoEm"] = rem_em
                rec["removidoPor"] = str(d.get("removidoPor") or device)

        arq = d.get("arquivo")
        if isinstance(arq, dict) and arq.get("nome"):
            base_arq = rec.get("arquivo") or {}
            if (not base_arq.get("noDrive")) or arq.get("noDrive"):
                rec["arquivo"] = {**base_arq, **arq}
                if not rec.get("ext"):
                    nome_arq = str(arq.get("nome"))
                    if "." in nome_arq:
                        rec["ext"] = nome_arq.rsplit(".", 1)[-1].lower()
                        rec["mimeType"] = _mime_de(rec["ext"])

        if device and d.get("page") is not None:
            em = int(d.get("em") or agora)
            if em <= 0 or em > agora + 300_000:
                em = agora
            ant = (rec.get("posicoes") or {}).get(device) or {}
            if em >= int(ant.get("em") or 0):
                rec.setdefault("posicoes", {})[device] = _posicao_ou_zero({**d, "em": em})
                origem = str(d.get("origem") or "leitura")
                ret = rec.get("retomar") or {}
                if origem != "restaurado" and em > int(ret.get("em") or 0):
                    rec["retomar"] = {**_posicao_ou_zero({**d, "em": em}), "device": device}

        rec["atualizadoEm"] = agora
        return _gravar_livro(rec, forcar_espelho=True)


def publicar_livro(origem, book_id=None, titulo="", ext="", device="", forcar_upload=True):
    try:
        p = Path(origem)
        if not p.exists() or p.stat().st_size == 0:
            return None
        ext = (ext or p.suffix.lstrip(".")).lower()
        if ext not in ("pdf", "epub"):
            return None
        b = _sha256_arquivo(p)
        dest = LIVROS_ARQ_DIR / f"{b}.{ext}"
        if p.resolve() != dest.resolve():
            shutil.copyfile(p, dest)

        agora = int(time.time() * 1000)
        with _LIV_WRITE_LOCK:
            rec = obter_livro(b) or _registro_novo(b)
            rec["titulo"] = rec.get("titulo") or titulo or p.stem
            rec["ext"] = ext
            rec["mimeType"] = _mime_de(ext)
            rec["tamanho"] = dest.stat().st_size
            rec["arquivo"] = {
                "noDrive": True,
                "nome": f"{b}.{ext}",
                "tamanho": dest.stat().st_size,
                "enviadoEm": agora,
            }
            rec["removido"] = False
            rec["removidoEm"] = agora
            rec["removidoPor"] = device
            if not rec.get("criadoEm"):
                rec["criadoEm"] = agora
                rec["criadoPor"] = device
            rec["atualizadoEm"] = agora
            _gravar_livro(rec, forcar_espelho=True)
        return rec
    except Exception:
        return None


def caminho_arquivo_livro(book_id):
    b = _book_id_ok(book_id)
    if not b:
        return None
    try:
        for f in LIVROS_ARQ_DIR.glob(f"{b}.*"):
            if f.is_file() and f.stat().st_size > 0:
                return f
    except Exception:
        pass
    return None


def baixar_arquivo_livro(book_id):
    b = _book_id_ok(book_id)
    if not b:
        return None
    local = caminho_arquivo_livro(b)
    if local:
        return local
    rec = obter_livro(b) or {}
    ext = (rec.get("ext") or "").lower()
    nome = (rec.get("arquivo") or {}).get("nome") or (f"{b}.{ext}" if ext else "")
    if not nome:
        return None
    for cand in (LIVROS_ARQ_DIR / nome, READING_DIR / nome):
        if cand.exists() and cand.stat().st_size > 0:
            return cand
    return None


def apagar_livro(book_id, device="", apagar_arquivo=False):
    with _LIV_WRITE_LOCK:
        rec = obter_livro(book_id)
        if not rec:
            return None
        agora = int(time.time() * 1000)
        rec["removido"] = True
        rec["removidoEm"] = agora
        rec["removidoPor"] = str(device)
        rec["atualizadoEm"] = agora
        if apagar_arquivo:
            try:
                nome = (rec.get("arquivo") or {}).get("nome")
                local = caminho_arquivo_livro(book_id)
                if local:
                    local.unlink(missing_ok=True)
                rec["arquivo"] = {"noDrive": False, "nome": nome, "tamanho": 0, "enviadoEm": 0}
            except Exception:
                pass
        return _gravar_livro(rec, forcar_espelho=True)


# ---------- compatibilidade com o protocolo antigo (leitura_* / livros_*) ----------

def obter_leitura(book_id):
    rec = obter_livro(book_id)
    if not rec:
        return None
    r = rec.get("retomar") or {}
    return {
        "bookId": rec["bookId"],
        "title": rec.get("titulo", ""),
        "mimeType": rec.get("mimeType", ""),
        "devices": {
            k: {"page": v.get("page"), "offsetY": v.get("offsetY"),
                "percent": v.get("percent"), "updatedAt": v.get("em")}
            for k, v in (rec.get("posicoes") or {}).items()
        },
        "lastPage": r.get("page", 0),
        "lastOffsetY": r.get("offsetY", 0.0),
        "lastPercent": r.get("percent", 0.0),
        "lastDevice": r.get("device", ""),
        "createdAt": rec.get("criadoEm", 0),
        "updatedAt": rec.get("atualizadoEm", 0),
        "done": rec.get("done", False),
        "removido": rec.get("removido", False),
    }


def atualizar_leitura(book_id, dados):
    rec = atualizar_livro(book_id, dados or {})
    return obter_leitura(rec["bookId"]) if rec else None


def obter_todos_livros(excluir_deviceId=None):
    out = []
    for r in listar_livros():
        out.append({
            "bookId": r["bookId"],
            "titulo": r.get("titulo", ""),
            "mimeType": r.get("mimeType", ""),
            "tamanho": r.get("tamanho", 0),
            "ext": r.get("ext", ""),
            "done": r.get("done", False),
            "caminho": None,
            "noDrive": bool(r.get("disponivel") or (r.get("arquivo") or {}).get("noDrive")),
        })
    return out


def salvar_livros(device_id, livros):
    try:
        safe = "".join(c for c in str(device_id) if c.isalnum() or c in "-_")
        snap_dir = LIVROS_LOCAL_DIR
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap = snap_dir / (safe + ".json")
        anteriores = set()
        estado_anterior = {}
        try:
            if snap.exists():
                arr = json.loads(snap.read_text(encoding="utf-8"))
                anteriores = {l.get("bookId") for l in arr if isinstance(l, dict)}
                estado_anterior = {l.get("bookId"): bool(l.get("done")) for l in arr if isinstance(l, dict)}
        except Exception:
            anteriores = set()
            estado_anterior = {}
        agora = int(time.time() * 1000)
        vistos = set()
        for l in (livros or []):
            if not isinstance(l, dict):
                continue
            bid = _book_id_ok(l.get("bookId"))
            if not bid:
                continue
            vistos.add(bid)
            patch = {
                "titulo": l.get("titulo", ""),
                "ext": l.get("ext", ""),
                "tamanho": l.get("tamanho", 0),
                "deviceId": device_id,
            }
            if bid not in estado_anterior or estado_anterior[bid] != bool(l.get("done")):
                patch["done"] = bool(l.get("done"))
                patch["doneEm"] = agora
            atualizar_livro(bid, patch)
        for antigo in anteriores - vistos:
            apagar_livro(antigo, device=device_id)
        _write_json_atomic(snap, livros)
        return True
    except Exception:
        return False


def listar_livros_prateleira():
    out = []
    for r in listar_livros():
        nome = (r.get("arquivo") or {}).get("nome") or f"{r['bookId']}.{r.get('ext', 'pdf')}"
        out.append({
            "bookId": r["bookId"],
            "titulo": r.get("titulo", ""),
            "nome_arquivo": nome,
            "tamanho": r.get("tamanho", 0),
            "ext": r.get("ext", "pdf"),
            "modificado": "",
            "done": r.get("done", False),
            "noDrive": bool(r.get("disponivel") or (r.get("arquivo") or {}).get("noDrive")),
        })
    return out


# ============================ RELATORIOS (armazenamento local) ============================

def _base_relatorio(nome: str) -> str:
    base = Path(str(nome).rsplit("/", 1)[-1]).name
    for ext in (".pdf", ".docx", ".txt", ".log", ".md"):
        if base.lower().endswith(ext):
            return base[:-len(ext)]
    return base


def listar_relatorios() -> list[dict]:
    by_base = {}
    if not _RELATORIOS_DIR.exists():
        return []
    for f in _RELATORIOS_DIR.iterdir():
        if not f.is_file():
            continue
        name = f.name
        base = _base_relatorio(name)
        st = f.stat()
        iso = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        mod_br = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        entry = by_base.setdefault(
            base,
            {"base": base, "nome": base, "bytes": 0, "modificado": "", "iso": "", "documentos": []},
        )
        entry["bytes"] += int(st.st_size)
        if mod_br > entry["modificado"]:
            entry["modificado"] = mod_br
            entry["iso"] = iso
        low = name.lower()
        if low.endswith(".pdf") and "pdf" not in entry["documentos"]:
            entry["documentos"].append("pdf")
        elif low.endswith(".docx") and "docx" not in entry["documentos"]:
            entry["documentos"].append("docx")
        elif (low.endswith(".txt") or low.endswith(".log") or low.endswith(".md")) and "txt" not in entry["documentos"]:
            entry["documentos"].append("txt")
    return sorted(by_base.values(), key=lambda g: g["modificado"], reverse=True)[:200]


def baixar_relatorio(base: str) -> bytes | None:
    try:
        seguro = Path(str(base).rsplit("/", 1)[-1]).name
        if not seguro or ".." in seguro:
            return None
        for ext in ("", ".txt", ".log", ".md", ".pdf", ".docx"):
            cand = _RELATORIOS_DIR / (seguro + ext)
            if cand.exists() and cand.is_file() and cand.stat().st_size > 0:
                return cand.read_bytes()
        return None
    except Exception:
        return None


def apagar_relatorios(bases: list[str]) -> bool:
    try:
        for base in bases or []:
            b = _base_relatorio(base)
            if not b:
                continue
            for ext in ("", ".pdf", ".docx", ".txt", ".log", ".md"):
                try:
                    (_RELATORIOS_DIR / f"{b}{ext}").unlink(missing_ok=True)
                except Exception:
                    pass
        return True
    except Exception:
        return False


# ============================ LOCALIZACAO (armazenamento local) ============================

def obter_localizacao() -> dict:
    with _LOC_LOCK:
        try:
            if _LOCALIZACAO_FILE.exists():
                d = json.loads(_LOCALIZACAO_FILE.read_text(encoding="utf-8"))
                return d if isinstance(d, dict) else {}
        except Exception:
            pass
    return {}


def atualizar_localizacao(patch: dict) -> dict:
    if not isinstance(patch, dict):
        return obter_localizacao()
    with _LOC_LOCK:
        fd = open(_LOCALIZACAO_LOCK_PATH, "a+")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            atual = {}
            try:
                if _LOCALIZACAO_FILE.exists():
                    d = json.loads(_LOCALIZACAO_FILE.read_text(encoding="utf-8"))
                    if isinstance(d, dict):
                        atual = d
            except Exception:
                atual = {}

            for chave in ("arch", "celular"):
                if isinstance(patch.get(chave), dict):
                    val = dict(patch[chave])
                    if not val.get("hora"):
                        val["hora"] = datetime.now().strftime("%d/%m %H:%M")
                    atual[chave] = val

            if "lat" in patch and "lon" in patch:
                src = str(patch.get("source") or patch.get("origem") or "celular").lower()
                chave = "arch" if src == "arch" else "celular"
                item = {k: v for k, v in patch.items() if k not in ("source", "origem")}
                if not item.get("hora"):
                    item["hora"] = datetime.now().strftime("%d/%m %H:%M")
                atual[chave] = item

            _write_json_atomic(_LOCALIZACAO_FILE, atual)
            return atual
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                fd.close()