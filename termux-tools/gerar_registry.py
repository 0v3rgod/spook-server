#!/usr/bin/env python3
"""Regenera o Tool Registry do agente Termux a partir de scans_catalogo_gen.PERFIS.

Escreve:
  - termux-tools/spook_tools.json         (deploy: scp para ~/bin/spook_tools.json no Poco)
  - bloco REGISTRY embutido em termux-tools/spook-agente.py (fallback)

Workflows (WORKFLOW *) sao cadeias do job manager do agente e ficam fora do
registry de tools simples. Uso: python3 termux-tools/gerar_registry.py
"""
import importlib.util, json, re, sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.argv = ["gen"]
spec = importlib.util.spec_from_file_location("gen", RAIZ / "scans_catalogo_gen.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

TIMEOUTS = {"FULL PORTS": 300, "VULN SCAN": 240, "VULN TARGETED": 240,
            "COMPLETE SCAN": 240, "NIKTO": 240, "SUBDOMAINS": 240,
            "GOBUSTER DIRS": 240, "AUTO PENTEST": 300, "AGGRESSIVE SCAN": 300,
            "SERVICE SCAN": 240, "TLS AUDIT": 240, "OS DETECTION": 180,
            "JOHN": 180, "JOHN SHOW": 30, "HASHCAT MD5": 180}

def slug(nome):
    return re.sub(r"[^a-z0-9]+", "_", nome.lower()).strip("_")

reg = {}
for nome, sec, _pt, _en, tpl, params, _ia, _arch in m.PERFIS:
    if nome.startswith("WORKFLOW"):
        continue
    reg[slug(nome)] = {"nome": nome, "template": tpl,
                       "timeout": TIMEOUTS.get(nome, 180),
                       "precisa_portas": "precisaPortas = true" in params,
                       "precisa_alvo": "precisaAlvo = false" not in params}

destino = Path(__file__).resolve().parent / "spook_tools.json"
destino.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")

linhas = ["# Tool Registry gerado de scans_catalogo_gen.py (PERFIS) — nao editar a mao",
          "REGISTRY = {"]
for k, v in reg.items():
    linhas.append(f"    {k!r}: {v!r},")
linhas.append("}")
snippet = "\n".join(linhas)

agente = Path(__file__).resolve().parent / "spook-agente.py"
s = agente.read_text(encoding="utf-8")
s2, c = re.subn(r"# Tool Registry gerado.*?^REGISTRY = \{.*?\n\}",
                lambda mm: snippet, s, count=1, flags=re.S | re.M)
assert c == 1, c
agente.write_text(s2, encoding="utf-8")
print("spook_tools.json + REGISTRY embutido:", len(reg), "tools")
