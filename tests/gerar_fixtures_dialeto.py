#!/usr/bin/env python3
"""Gera as fixtures de dialeto consumidas pelo teste Kotlin (DialetoTest).

As fixtures sao a saida REAL do hub_store.py, nao um JSON escrito a mao.
Quando o dialeto mudar de proposito, rode este script e copie os arquivos
para ../spook-server/core/src/test/resources/dialeto/.

Uso:
    python3 tests/gerar_fixtures_dialeto.py --out /caminho/da/pasta
"""

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
MS_FIXO = 1_796_865_063_000


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="pasta de destino")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="spook-fixtures-"))
    os.environ["SPOOK_DADOS"] = str(tmp)
    os.environ["SPOOK_RELATORIOS_DIR"] = str(tmp / "relatorios")
    os.environ["SPOOK_ORIGEM"] = "arch"
    os.environ["TZ"] = "UTC"
    time.tzset()
    sys.path.insert(0, str(RAIZ))

    import hub_store

    destino = Path(args.out)
    destino.mkdir(parents=True, exist_ok=True)

    def escrever(nome: str, dados: dict) -> None:
        caminho = destino / nome
        caminho.write_text(
            json.dumps(dados, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"ok: {caminho}")

    mensagem = hub_store.enviar_texto_id(
        "oi do python",
        origem="arch",
        msg_id="msg-fixture",
        tipo="texto",
        arquivo="media/foto.jpg",
    )
    mensagem["ts"] = MS_FIXO
    escrever("mensagem_python.json", mensagem)

    task, _ = hub_store.criar_task(
        "comprar cabo", due_date=MS_FIXO, task_id="task-fixture"
    )
    task["ts"] = MS_FIXO
    escrever("task_python.json", task)

    relatorios = Path(os.environ["SPOOK_RELATORIOS_DIR"])
    relatorios.mkdir(parents=True, exist_ok=True)
    pdf = relatorios / "scan-fixture.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    os.utime(pdf, (1_796_865_063, 1_796_865_063))
    docx = relatorios / "scan-fixture.docx"
    docx.write_bytes(b"PK\x03\x04")
    os.utime(docx, (1_796_865_064, 1_796_865_064))

    relatorio = next(
        x for x in hub_store.listar_relatorios() if x["base"] == "scan-fixture"
    )
    escrever("relatorio_python.json", relatorio)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
