"""
Memória curta (compactação) + longa (vetorial Chroma).
"""
import json
import re
import time
import uuid
from pathlib import Path
from agent.llm import chat

DB_DIR = Path("./agent_memory").resolve()
DB_DIR.mkdir(parents=True, exist_ok=True)
_ARQ_JSONL = DB_DIR / "memory.jsonl"

try:
    import chromadb

    db = chromadb.PersistentClient(str(DB_DIR))
    col = db.get_or_create_collection("memory")
except Exception:  # sem chromadb (VM pequena): memória JSONL por palavras-chave
    col = None


def _tokens(texto: str) -> set:
    return {t for t in re.findall(r"[a-z0-9]+", (texto or "").lower()) if len(t) > 2}


def remember(text: str, kind: str = "fact"):
    """Salva um fato na memória de longo prazo."""
    if col is not None:
        col.add(
            documents=[text],
            ids=[uuid.uuid4().hex],
            metadatas=[{"kind": kind, "t": time.time()}]
        )
        return
    with _ARQ_JSONL.open("a", encoding="utf-8") as f:
        f.write(json.dumps(
            {"id": uuid.uuid4().hex, "text": text, "kind": kind, "t": time.time()},
            ensure_ascii=False) + "\n")


def recall(query: str, k: int = 4) -> list[str]:
    """Busca fatos relevantes."""
    if col is not None:
        if col.count() == 0:
            return []
        k = min(k, col.count())
        return col.query(query_texts=[query], n_results=k)["documents"][0]
    if not _ARQ_JSONL.is_file():
        return []
    alvo = _tokens(query)
    if not alvo:
        return []
    pontuados = []
    for linha in _ARQ_JSONL.read_text(encoding="utf-8").splitlines():
        try:
            fato = json.loads(linha).get("text", "")
        except Exception:  # noqa: BLE001
            continue
        pontos = len(alvo & _tokens(fato))
        if pontos:
            pontuados.append((pontos, fato))
    pontuados.sort(key=lambda x: -x[0])
    return [fato for _, fato in pontuados[:k]]

def approx_tokens(msgs: list) -> int:
    return len(json.dumps(msgs, ensure_ascii=False)) // 4

def compact(messages: list, limit: int = 6000, keep: int = 6) -> list:
    """
    Resume o meio da conversa quando ultrapassa o limite de tokens.
    Cuidado: não corta entre tool_call e tool_result.
    """
    if approx_tokens(messages) < limit or len(messages) <= keep + 2:
        return messages
    cut = len(messages) - keep
    while cut < len(messages) and messages[cut].get("role") == "tool":
        cut -= 1
    old, recent = messages[1:cut], messages[cut:]
    summary = chat([
        {"role": "system", "content": "Resuma preservando fatos, decisões, caminhos de arquivos e pendências."},
        {"role": "user", "content": json.dumps(old, ensure_ascii=False)}
    ]).choices[0].message.content
    return [
        messages[0],
        {"role": "system", "content": f"Resumo do que já aconteceu:\n{summary}"},
        *recent
    ]