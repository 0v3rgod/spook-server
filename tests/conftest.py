"""Prepara o ambiente antes de importar hub_store.

hub_store le SPOOK_DADOS no import e cria os diretorios na hora. Os testes
usam um diretorio temporario para nunca tocar em data/ de producao.
"""

import os
import sys
import tempfile
from pathlib import Path

_RAIZ = Path(__file__).resolve().parents[1]
_TMP = Path(tempfile.mkdtemp(prefix="spook-tests-"))

os.environ["SPOOK_DADOS"] = str(_TMP)
os.environ["SPOOK_RELATORIOS_DIR"] = str(_TMP / "relatorios")
os.environ["SPOOK_ORIGEM"] = "arch"

# Permite `import hub_store` sem instalar o pacote.
sys.path.insert(0, str(_RAIZ))
