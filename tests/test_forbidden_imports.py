from __future__ import annotations

import ast
from pathlib import Path

FORBIDDEN = {
    "langchain",
    "langgraph",
    "crewai",
    "autogen",
    "llama_index",
    "celery",
    "redis",
    "sqlalchemy",
    "chromadb",
    "pinecone",
    "faiss",
}


def test_forbidden_imports_absent():
    root = Path(__file__).resolve().parents[1] / "desk"
    violations: list[str] = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in FORBIDDEN:
                        violations.append(f"{path}:{alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                if top in FORBIDDEN:
                    violations.append(f"{path}:{node.module}")
    assert violations == []
