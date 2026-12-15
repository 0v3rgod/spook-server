#!/usr/bin/env python3
"""Executa os scans agendados do RADAR mesmo com o overlay fechado.

Le a mesma agenda do overlay (~/.config/spook/radar_agendados.json), roda o
preset nmap do item vencido (com guarda de escopo), grava o relatorio em
~/.local/state/spook/agendador/ e tenta envia-lo ao relay.
"""
import os
import shlex
import shutil
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path

import radar_agenda
from spook_hosts import ip as _host_ip

INTERVALO = int(os.environ.get("SPOOK_AGENDADOR_INTERVALO", "15"))
TIMEOUT = int(os.environ.get("SPOOK_AGENDADOR_TIMEOUT", "900"))
ESTADO = Path.home() / ".local" / "state" / "spook" / "agendador"
PREF_TOKEN = Path.home() / ".pentestlink" / "token_sessao.txt"


def _notificar(texto, urgente=False):
    if shutil.which("notify-send"):
        cmd = ["notify-send", "-a", "SPOOK AGENDADOR", "SPOOK AGENDADOR", texto]
        if urgente:
            cmd[1:1] = ["-u", "critical"]
        try:
            subprocess.run(cmd, timeout=10)
            return
        except Exception:
            pass
    print("[agendador]", texto, flush=True)


def _token():
    try:
        return PREF_TOKEN.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _cabecalho(nome, alvo, cmd, sid):
    when = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    return "\n".join([
        "=" * 68,
        "  SPOOK  //  SCAN REPORT",
        "=" * 68,
        "  PROFILE  : %s" % nome,
        "  TARGET   : %s" % alvo,
        "  HOST     : %s" % os.uname().nodename,
        "  DATE     : %s" % when,
        "  ID       : %s" % sid,
        "  SOURCE   : scheduled (Arch)",
        "-" * 68,
        "",
        "  $ %s" % cmd,
        "",
    ])


def _enviar(arq, texto):
    tok = _token()
    if not tok or not shutil.which("curl"):
        return False
    url = "http://%s:5000/upload" % _host_ip("umbrel")
    cmd = ["curl", "-s", "-m", "120", "--max-time", "150", "-X", "POST", url,
           "-H", "Authorization: Bearer " + tok,
           "-F", "file=@" + str(arq),
           "-F", "texto=" + texto,
           "-F", "tipo=arquivo",
           "-F", "pasta=relatorios",
           "-w", "\\n%{http_code}"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=180).stdout
    except Exception:
        return False
    linhas = [l for l in out.strip().splitlines() if l.strip()]
    return bool(linhas) and linhas[-1].strip() == "200"


def _executar(item):
    nome = str(item.get("nome") or "")
    alvo = str(item.get("alvo") or "")
    preset = radar_agenda.SCAN_PRESETS.get(nome)
    if not preset:
        _notificar("Agendado ignorado (perfil desconhecido): %s" % nome, urgente=True)
        return
    if not radar_agenda.alvo_permitido(alvo):
        _notificar("Agendado bloqueado (fora de escopo): %s %s" % (nome, alvo), urgente=True)
        return
    cmd = preset[0].replace("{alvo}", alvo)
    sid = uuid.uuid4().hex[:10]
    ESTADO.mkdir(parents=True, exist_ok=True)
    arq = ESTADO / ("%s_%s_%s.log" % (datetime.now().strftime("%Y%m%d-%H%M%S"),
                                     nome.replace(" ", "_"), alvo))
    _notificar("Rodando agendado: %s %s" % (nome, alvo))
    try:
        r = subprocess.run(shlex.split(cmd), capture_output=True, text=True, timeout=TIMEOUT)
        corpo = (r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")
        rc = r.returncode
    except Exception as e:
        corpo, rc = "erro: %s" % e, -1
    arq.write_text(_cabecalho(nome, alvo, cmd, sid) + corpo + "\n\n  [rc=%s]\n" % rc,
                   encoding="utf-8")
    enviado = _enviar(arq, "scheduled scan %s on %s" % (nome, alvo))
    if item.get("recorrencia") in ("daily", "weekly"):
        novo = radar_agenda.readicionar(dict(item, dispara_em=radar_agenda.proximo_disparo(item)))
        _notificar("Agendado concluido: %s %s%s (next %s)" % (
            nome, alvo, "" if enviado else " (relatorio so local)",
            datetime.fromtimestamp(novo["dispara_em"]).strftime("%d/%m %H:%M")))
    else:
        _notificar("Agendado concluido: %s %s%s" % (nome, alvo,
                                                    "" if enviado else " (relatorio so local)"))


def main():
    _notificar("Agendador ativo")
    while True:
        try:
            for item in radar_agenda.reivindicar_vencidos():
                _executar(item)
        except Exception as e:
            print("[agendador] erro:", e, flush=True)
        time.sleep(INTERVALO)


if __name__ == "__main__":
    main()
