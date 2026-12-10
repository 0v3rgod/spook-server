#!/usr/bin/env python3
"""
Gera .pdf/.docx dos relatorios .txt que ainda nao tem documento e salva na pasta de relatorios local.
Resumivel: pula quem ja tem .pdf. Uso: backfill_documentos.py [limite]
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import relatorio_doc  # noqa: E402

PASTA = Path.home() / "pentestlink-servidor" / "relatorios"


def main():
    limite = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    pendentes = sorted(p for p in PASTA.glob("*.txt") if not p.with_suffix(".pdf").exists())
    if limite:
        pendentes = pendentes[:limite]
    print("pendentes: %d" % len(pendentes), flush=True)
    ok = falha = 0
    for i, txt in enumerate(pendentes, 1):
        try:
            texto = txt.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            print("[%d] leu mal %s: %s" % (i, txt.name, e), flush=True)
            falha += 1
            continue
        r = relatorio_doc.gerar_documentos(str(PASTA), txt.stem, texto)
        if r.get("pdf") or r.get("docx"):
            ok += 1
        else:
            falha += 1
            print("[%d] SEM DOCUMENTO %s (erros: %s)" % (i, txt.name, r.get("erros")), flush=True)
        if i % 5 == 0 or i == len(pendentes):
            print("  progresso %d/%d  ok=%d falha=%d" % (i, len(pendentes), ok, falha), flush=True)
    print("FIM ok=%d falha=%d" % (ok, falha), flush=True)


if __name__ == "__main__":
    main()