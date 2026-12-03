"""O `app.main` tem que importar num processo limpo — a suíte não via isso.

A suíte inteira passou (372 testes) com `ai_call_repository.py` sem
`from sqlalchemy.orm import Session`: os testes rodam com o módulo já
carregado no `sys.modules` (ou por caminhos que não reexecutam o import),
então o `NameError` só aparecia quando o container do backend subia.

Este teste importa o pacote num interpretador NOVO, sem `sys.modules` e sem
conftest — qualquer erro de import (NameError, ImportError, ciclo) derruba
o teste, e ele falha antes do container subir.
"""
import os
import subprocess
import sys
import typing
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_app_main_imports_in_clean_interpreter():
    """`python -c "import app.main"` deve terminar com exit 0."""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(BACKEND_DIR)
    result = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr


def test_repository_annotations_resolve():
    """`typing.get_type_hints` força a avaliação preguiçosa das annotations.

    O Python local é 3.14 (PEP 649): o `import app.main` NÃO avalia as
    annotations, então um `from sqlalchemy.orm import Session` faltando passa
    despercebido aqui — mas o container roda 3.12 e quebra no import.
    `get_type_hints` avalia agora e reproduz o `NameError` da imagem.
    """
    from app.repositories import ai_call_repository

    hints = typing.get_type_hints(ai_call_repository.AiCallRepository.__init__)
    assert "db" in hints
