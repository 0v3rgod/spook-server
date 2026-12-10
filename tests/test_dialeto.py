"""Contrato JSON entre o hub_store Python e o app Android (PentestLink).

O app le os campos abaixo em HubStore.deMap (chat) e
NotificacaoPcServico.taskDeJson (tasks). Se um deles mudar de nome ou de
unidade, o app para de mostrar a mensagem/task sem erro nenhum. Estes testes
existem para quebrar aqui, no CI, em vez de no celular.
"""

import json
import os
from pathlib import Path

import hub_store

MS_FIXO = 1_796_865_063_000  # 2026-12-09T22:11:03-03:00


def _epoch_ms(valor) -> bool:
    return isinstance(valor, int) and valor > 1_600_000_000_000


def test_mensagem_usa_from_ts_ms_e_arquivo_no_topo():
    m = hub_store.enviar_texto_id(
        "oi do python",
        origem="arch",
        msg_id="msg-fixture",
        tipo="texto",
        arquivo="media/foto.jpg",
    )
    assert m["id"] == "msg-fixture"
    assert m["from"] == "arch"
    # O relay manda "from"; o app tambem aceita "autor" (hub Kotlin manda os
    # dois). O que nao pode e faltar os dois.
    assert m["from"] or m.get("autor")
    assert m["tipo"] == "texto"
    assert m["texto"] == "oi do python"
    # O app (TelaHub.kt) procura "arquivo" NO TOPO, nunca dentro de extra.
    assert m["arquivo"] == "media/foto.jpg"
    assert _epoch_ms(m["ts"])
    json.dumps(m)  # tem que ser serializavel sem default=


def test_task_tem_criado_por_due_date_e_ts_ms():
    t, _ = hub_store.criar_task(
        "comprar cabo", due_date=MS_FIXO, task_id="task-fixture"
    )
    assert t["id"] == "task-fixture"
    assert t["titulo"] == "comprar cabo"
    assert t["feito"] is False
    assert t["criado_por"] == "arch"
    assert t["due_date"] == MS_FIXO
    assert _epoch_ms(t["ts"])
    json.dumps(t)


def test_task_sem_vencimento_nao_inventa_due_date():
    t, _ = hub_store.criar_task("sem prazo", task_id="task-sem-prazo")
    assert "due_date" not in t


def test_marcar_task_atualiza_ts_em_ms():
    hub_store.criar_task("marcar", task_id="task-marcar")
    antes = next(
        x for x in hub_store.listar_tasks() if x["id"] == "task-marcar"
    )
    lista = hub_store.marcar_task("task-marcar", True)
    depois = next(x for x in lista if x["id"] == "task-marcar")
    assert depois["feito"] is True
    assert _epoch_ms(depois["ts"])
    assert depois["ts"] >= antes["ts"]


def test_task_due_date_zero_remove_o_campo():
    hub_store.criar_task(
        "vence", due_date=MS_FIXO, task_id="task-limpar"
    )
    hub_store.atualizar_task_due_date("task-limpar", 0)
    t = next(
        x for x in hub_store.listar_tasks() if x["id"] == "task-limpar"
    )
    assert "due_date" not in t


def test_relatorio_tem_os_campos_que_o_app_le():
    d = Path(os.environ["SPOOK_RELATORIOS_DIR"])
    d.mkdir(parents=True, exist_ok=True)
    (d / "scan-fixture.pdf").write_bytes(b"%PDF-1.4\n")
    (d / "scan-fixture.docx").write_bytes(b"PK\x03\x04")
    os.utime(d / "scan-fixture.pdf", (1_796_865_063, 1_796_865_063))
    os.utime(d / "scan-fixture.docx", (1_796_865_064, 1_796_865_064))

    lista = hub_store.listar_relatorios()
    r = next(x for x in lista if x["base"] == "scan-fixture")

    # RelatoriosClient.kt: usa nome (ou base), bytes, iso (ou modificado)
    # e o array documentos.
    assert r["nome"] == "scan-fixture"
    assert isinstance(r["bytes"], int) and r["bytes"] > 0
    assert set(r["documentos"]) == {"pdf", "docx"}
    assert r["iso"].endswith("Z")
    assert "modificado" in r
