#!/usr/bin/env python3
"""Parser puro do bloco {"tool_call": ...} devolvido pelo modelo de IA.

Separado do relay para poder ser testado sem subir Flask/SocketIO.
"""
import ast
import json


def extrair_tool_call(conteudo):
    """Separa um bloco {"tool_call": {...}} do texto do modelo.

    Usa um parser balanceado de chaves (aceita JSON aninhado nos params) e
    ast.literal_eval como reserva para aspas simples. Retorna
    (texto_sem_bloco, tool_call|None).
    """
    texto = str(conteudo or "")
    idx = texto.find('{"tool_call')
    if idx == -1:
        idx = texto.find("{'tool_call'")
    if idx == -1:
        return texto, None
    alvo = texto[idx:]
    profundidade = 0
    inicio = None
    fim = 0
    dentro_aspas = False
    escape = False
    for i, ch in enumerate(alvo):
        if dentro_aspas:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                dentro_aspas = False
            continue
        if ch == '"':
            dentro_aspas = True
        elif ch == "{":
            if profundidade == 0:
                inicio = i
            profundidade += 1
        elif ch == "}":
            profundidade -= 1
            if profundidade == 0:
                fim = i + 1
                break
    if inicio is None or fim <= inicio:
        return texto, None
    bloco = alvo[inicio:fim]
    try:
        dados = json.loads(bloco)
    except Exception:
        try:
            dados = ast.literal_eval(bloco)
        except Exception:
            return texto, None
    if not isinstance(dados, dict):
        return texto, None
    tool_call = dados.get("tool_call") or dados
    if not isinstance(tool_call, dict):
        return texto, None
    resto = (texto[:idx] + texto[idx + fim:]).strip()
    resto = resto.replace("<system>", "").replace("</system>", "").strip()
    return resto, tool_call
