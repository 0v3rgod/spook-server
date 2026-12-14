#!/usr/bin/env python3
"""Execucao de comandos externos compartilhada pelo overlay e pelo RADAR."""
import subprocess


def executar(cmd):
    """Dispara um comando (lista ou string) sem esperar nem capturar saida."""
    try:
        if isinstance(cmd, list):
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["sh", "-c", cmd], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    except OSError:
        pass
