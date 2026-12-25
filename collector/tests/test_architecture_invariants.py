from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKER_BOUNDARY = (
    ROOT / "src" / "scraper_orchestration" / "parsers",
    ROOT / "src" / "scraper_orchestration" / "worker",
    ROOT / "src" / "scraper_orchestration" / "tool_wrappers",
)
FORBIDDEN_IMPORT_PARTS = frozenset(
    {
        "entities",
        "entity_extraction",
        "entity_resolution",
        "normalization",
        "ontology",
        "ontologies",
    }
)
TOOL_REVISION_RE = re.compile(r"^ARG TOOL_REVISION=([0-9a-f]{40})$", re.MULTILINE)
QUARANTINED_TOOLS = frozenset({"axiom", "gitdorker", "reconftw"})


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_workers_do_not_import_downstream_entity_or_ontology_packages() -> None:
    violations: list[str] = []
    for boundary in WORKER_BOUNDARY:
        for path in sorted(boundary.rglob("*.py")):
            for module in _imported_modules(path):
                parts = set(module.lower().split("."))
                if parts & FORBIDDEN_IMPORT_PARTS:
                    violations.append(f"{path.relative_to(ROOT)} -> {module}")

    assert violations == [], (
        "worker-слой не должен импортировать нормализацию/ontology: "
        + ", ".join(violations)
    )


def test_tool_lock_matches_docker_revisions_and_local_git_when_available() -> None:
    lock = json.loads((ROOT / "tools" / "tools.lock.json").read_text(encoding="utf-8"))
    tools = lock["tools"]

    assert lock["schema_version"] == 1

    for dockerfile in sorted((ROOT / "docker" / "tools").glob("*.Dockerfile")):
        tool = dockerfile.stem
        match = TOOL_REVISION_RE.search(dockerfile.read_text(encoding="utf-8"))
        assert match is not None, f"{dockerfile.name}: нет pinned TOOL_REVISION"
        assert tools[tool]["commit"] == match.group(1)
        assert tool not in QUARANTINED_TOOLS

    for tool, entry in tools.items():
        upstream = ROOT / "tools" / tool
        assert upstream.is_dir(), f"нет upstream tree tools/{tool}"
        assert entry["path"] == f"tools/{tool}"
        git_marker = upstream / ".git"
        if git_marker.exists():
            head = subprocess.run(
                ["git", "-C", str(upstream), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            assert head == entry["commit"], f"tools/{tool} ушёл от lock revision"


def test_compose_mounts_every_executable_upstream_read_only() -> None:
    lock = json.loads((ROOT / "tools" / "tools.lock.json").read_text(encoding="utf-8"))
    compose = (ROOT / "docker-compose.tools.yml").read_text(encoding="utf-8")

    assert "x-tool-worker: &tool-worker" in compose
    assert re.search(r"(?m)^  read_only: true$", compose)
    for tool in lock["tools"]:
        if tool in QUARANTINED_TOOLS:
            assert f"./tools/{tool}:/opt/upstream/{tool}" not in compose
            continue
        expected = f"./tools/{tool}:/opt/upstream/{tool}:ro"
        assert expected in compose, f"tools/{tool} не смонтирован read-only"
