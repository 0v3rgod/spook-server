#!/usr/bin/env python3
"""Testes do parser de tool_call da IA (logica pura, sem relay)."""
import unittest

from ia_tool_call import extrair_tool_call


class ToolCallTest(unittest.TestCase):
    def test_simples(self):
        texto, tc = extrair_tool_call('{"tool_call": {"acao": "obter_tasks", "params": {}}}')
        self.assertEqual(tc, {"acao": "obter_tasks", "params": {}})
        self.assertEqual(texto, "")

    def test_params_aninhados(self):
        # o bug classico: regex nao-gulosa corta o JSON aninhado
        bruto = ('Vou rodar. <system>{"tool_call": {"acao": "executar_scan", '
                 '"params": {"scan": "LIVE HOST", "alvo": "10.0.0.5"}}}</system> fim')
        texto, tc = extrair_tool_call(bruto)
        self.assertEqual(tc["acao"], "executar_scan")
        self.assertEqual(tc["params"], {"scan": "LIVE HOST", "alvo": "10.0.0.5"})
        self.assertEqual(texto, "Vou rodar.  fim")

    def test_texto_em_volta(self):
        texto, tc = extrair_tool_call(
            'Explico antes. {"tool_call": {"acao": "obter_notas", "params": {}}} e depois testo.')
        self.assertIsNotNone(tc)
        self.assertIn("Explico antes.", texto)
        self.assertIn("e depois testo.", texto)

    def test_aspas_simples(self):
        texto, tc = extrair_tool_call("{'tool_call': {'acao': 'obter_tasks', 'params': {}}}")
        self.assertEqual(tc, {"acao": "obter_tasks", "params": {}})

    def test_json_invalido_nao_quebra(self):
        bruto = '{"tool_call": {"acao": "x", "params": {'
        texto, tc = extrair_tool_call(bruto)
        self.assertIsNone(tc)
        self.assertEqual(texto, bruto)

    def test_sem_tool_call(self):
        texto, tc = extrair_tool_call("apenas uma resposta normal")
        self.assertIsNone(tc)
        self.assertEqual(texto, "apenas uma resposta normal")

    def test_tool_call_direto_sem_embrulho(self):
        _, tc = extrair_tool_call('{"acao": "obter_financas", "params": {}}')
        # nao comeca com {"tool_call -> nao e bloco de ferramenta
        self.assertIsNone(tc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
