#!/usr/bin/env python3
"""Testes da logica pura da agenda do RADAR (sem GTK)."""
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import radar_agenda


class AgendaTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="spook-agenda-")
        self._home_antigo = os.environ.get("HOME")
        os.environ["HOME"] = self.home

    def tearDown(self):
        if self._home_antigo is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._home_antigo
        shutil.rmtree(self.home, ignore_errors=True)

    def _itens(self):
        return radar_agenda.ler_agendados()["itens"]

    def test_adicionar_cancelar(self):
        it = radar_agenda.adicionar("COMMON PORTS", "127.0.0.1", 5)
        self.assertEqual(len(self._itens()), 1)
        self.assertEqual(self._itens()[0]["id"], it["id"])
        self.assertEqual(radar_agenda.cancelar(it["id"]), 1)
        self.assertEqual(self._itens(), [])

    def test_cancelar_tudo(self):
        radar_agenda.adicionar("COMMON PORTS", "127.0.0.1", 5)
        radar_agenda.adicionar("SERVICE SCAN", "127.0.0.1", 6)
        self.assertEqual(radar_agenda.cancelar(), 2)
        self.assertEqual(self._itens(), [])

    def test_reivindicar_so_vencidos(self):
        futuro = radar_agenda.adicionar("COMMON PORTS", "127.0.0.1", 30)
        vencido = radar_agenda.adicionar("COMMON PORTS", "127.0.0.1", 1)
        dados = radar_agenda.ler_agendados()
        for i in dados["itens"]:
            if i["id"] == vencido["id"]:
                i["dispara_em"] = time.time() - 5
        radar_agenda.gravar_agendados(dados)
        prontos = radar_agenda.reivindicar_vencidos()
        self.assertEqual([i["id"] for i in prontos], [vencido["id"]])
        self.assertEqual([i["id"] for i in self._itens()], [futuro["id"]])

    def test_reivindicar_nao_duplica(self):
        radar_agenda.adicionar("COMMON PORTS", "127.0.0.1", 1, dispara_em=time.time() - 1)
        self.assertEqual(len(radar_agenda.reivindicar_vencidos()), 1)
        self.assertEqual(radar_agenda.reivindicar_vencidos(), [])

    def test_recorrente_proximo_disparo(self):
        it = radar_agenda.adicionar("COMMON PORTS", "127.0.0.1", 5, recorrencia="daily")
        p = radar_agenda.proximo_disparo(it, agora=it["dispara_em"] + 10)
        self.assertAlmostEqual(p, it["dispara_em"] + 86400, delta=1)
        agora = it["dispara_em"] + 3 * 86400 + 5
        p2 = radar_agenda.proximo_disparo(it, agora=agora)
        self.assertGreater(p2, agora)
        self.assertLessEqual(p2 - agora, 86400)
        novo = radar_agenda.readicionar(dict(it, dispara_em=p2))
        self.assertNotEqual(novo["id"], it["id"])
        self.assertEqual(len(self._itens()), 2)

    def test_escopo(self):
        self.assertTrue(radar_agenda.alvo_permitido("127.0.0.1"))
        self.assertFalse(radar_agenda.alvo_permitido("10.9.9.9"))
        self.assertFalse(radar_agenda.alvo_permitido(""))

    def test_json_corrompido(self):
        arq = radar_agenda.caminho_agendados()
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text("{lixo")
        self.assertEqual(radar_agenda.ler_agendados(), {"itens": []})


if __name__ == "__main__":
    unittest.main(verbosity=2)
