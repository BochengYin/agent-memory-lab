from __future__ import annotations

import ast
from pathlib import Path


def test_cli_parser_does_not_import_the_concrete_production_runtime() -> None:
    repository_root = Path(__file__).resolve().parents[2]
    cli_source = repository_root / "src" / "agent_memory_lab" / "cli" / "main.py"
    syntax_tree = ast.parse(cli_source.read_text(encoding="utf-8"))

    imported_modules = {
        node.module
        for node in ast.walk(syntax_tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }
    imported_modules.update(
        alias.name
        for node in ast.walk(syntax_tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    )

    assert "agent_memory_lab.cli.production_runtime" not in imported_modules
