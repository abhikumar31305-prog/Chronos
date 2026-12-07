import os
from contextlib import contextmanager
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
from git import Repo
import pytest

import app.main as main
import app.services.github_analyzer as github_analyzer
from app.services import repository_dependencies as dependencies
from app.services import repository_intelligence as intelligence


def _git(root: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        check=True,
        text=True,
    )
    return result.stdout.strip()


def _commit(root: Path, files: dict[str, str], message: str = "add source") -> None:
    for path, content in files.items():
        file_path = root / path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
    _git(root, "add", "-A")
    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = "2024-01-02T12:00:00+00:00"
    env["GIT_COMMITTER_DATE"] = "2024-01-02T12:00:00+00:00"
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Chronos Test",
            "-c",
            "user.email=chronos-test@example.com",
            "commit",
            "--quiet",
            "--allow-empty",
            "-m",
            message,
        ],
        capture_output=True,
        check=True,
        env=env,
    )


def _graph_repo(root: Path) -> Repo:
    _git(root, "init", "--quiet")
    _commit(
        root,
        {
            "src/pkg/__init__.py": "",
            "src/pkg/service.py": (
                "from .utils import helper\n"
                "import pkg.api\n"
                "import json\n"
                "from requests import get\n"
                "def run(): return helper()\n"
            ),
            "src/pkg/utils.py": "def helper(): return 1\n",
            "src/pkg/api.py": "from .service import run\n",
            "src/client/entry.ts": 'import { helper } from "@/client/helper";\n',
            "src/client/helper.ts": "export const helper = () => 1;\n",
            "web/main.js": (
                'import { add } from "./lib.js";\n'
                'export { shared } from "./shared";\n'
                'const common = require("./common.cjs");\n'
                'import React from "react";\n'
                'import "./missing.js";\n'
            ),
            "web/lib.js": "export const add = (a, b) => a + b;\n",
            "web/shared.ts": 'export { Thing } from "./types";\n',
            "web/types.ts": "export interface Thing { value: string }\n",
            "web/component.tsx": 'import React from "react"; import { Thing } from "./types"; export function Page() { return <div />; }\n',
            "web/common.cjs": "module.exports = {};\n",
            "web/broken.js": 'import { broken from "./lib.js";\n',
            "broken.py": "def unfinished(:\n",
            "invalid_relative.py": "from .. import api\n",
            "orphan.py": "VALUE = 1\n",
            "native/core.rs": "fn main() {}\n",
            "tsconfig.json": (
                "{\n"
                "  // Alias used by entry.ts\n"
                '  "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["src/*"], }, },\n'
                "}\n"
            ),
        },
    )
    return Repo(root)


def test_extracts_python_javascript_typescript_and_commonjs_edges_with_metrics(tmp_path) -> None:
    repo = _graph_repo(tmp_path)
    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "graph")
    repo.close()

    nodes = {node["path"]: node for node in graph["nodes"]}
    edges = {
        (edge["source_id"].removeprefix("file:"), edge["target_id"].removeprefix("file:")): edge
        for edge in graph["edges"]
    }

    assert ("src/pkg/service.py", "src/pkg/utils.py") in edges
    assert ("src/pkg/service.py", "src/pkg/api.py") in edges
    assert ("src/pkg/api.py", "src/pkg/service.py") in edges
    assert ("invalid_relative.py", "src/pkg/api.py") not in edges
    assert ("web/main.js", "web/lib.js") in edges
    assert ("web/main.js", "web/shared.ts") in edges
    assert ("web/main.js", "web/common.cjs") in edges
    assert ("web/shared.ts", "web/types.ts") in edges
    assert ("web/component.tsx", "web/types.ts") in edges
    assert ("src/client/entry.ts", "src/client/helper.ts") in edges
    assert ("web/main.js", "react") not in edges
    assert ("web/main.js", "web/missing.js") not in edges
    assert nodes["src/pkg/service.py"]["fan_out"] == 2
    assert nodes["src/pkg/service.py"]["in_cycle"] is True
    assert nodes["src/pkg/api.py"]["in_cycle"] is True
    assert nodes["src/pkg/utils.py"]["fan_in"] == 1
    assert nodes["src/pkg/utils.py"]["dependency_impact"] >= 1
    assert nodes["orphan.py"]["fan_in"] == 0
    assert nodes["orphan.py"]["fan_out"] == 0
    assert graph["metrics"]["orphan_file_count"] >= 2
    assert graph["metrics"]["circular_component_count"] == 1
    assert graph["metrics"]["connected_component_count"] > 1
    assert any(item["specifier"] == "./missing.js" for item in graph["unresolved_imports"])
    assert all(item["specifier"] != "react" for item in graph["unresolved_imports"])
    assert {item["language"] for item in graph["coverage"]["languages"]} == {
        "Python",
        "JavaScript",
        "TypeScript",
    }
    coverage = {item["language"]: item for item in graph["coverage"]["languages"]}
    assert coverage["Python"]["syntax_errors"] == 1
    assert coverage["JavaScript"]["syntax_errors"] >= 1
    assert graph["coverage"]["unsupported_languages"] == [
        {"language": "Rust", "files_discovered": 1}
    ]
    assert all(edge["imports"] for edge in graph["edges"])
    assert graph["metrics"]["edge_count"] == len(graph["edges"])


def test_dependency_analysis_handles_empty_repository(tmp_path) -> None:
    _git(tmp_path, "init", "--quiet")
    repo = Repo(tmp_path)
    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "empty")
    repo.close()

    assert graph["nodes"] == []
    assert graph["edges"] == []
    assert graph["metrics"]["node_count"] == 0
    assert graph["analysis"]["is_truncated"] is False
    assert any("no commits" in warning for warning in graph["warnings"])


def test_source_and_edge_limits_are_reported(monkeypatch, tmp_path) -> None:
    _git(tmp_path, "init", "--quiet")
    _commit(
        tmp_path,
        {
            "a.py": "import b\n",
            "b.py": "VALUE = 1\n",
            "c.js": 'import "./b.js";\n',
        },
    )
    repo = Repo(tmp_path)
    monkeypatch.setattr(dependencies, "MAX_SOURCE_FILES", 2)

    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "bounded")
    repo.close()

    assert len(graph["nodes"]) <= 2
    assert graph["analysis"]["is_truncated"] is True
    assert "tracked-tree" in graph["analysis"]["truncation_reasons"]


def test_oversized_source_is_retained_as_unparsed_node(monkeypatch, tmp_path) -> None:
    _git(tmp_path, "init", "--quiet")
    _commit(
        tmp_path,
        {
            "main.py": "import helper\n",
            "helper.py": "VALUE = 'too large for this test'\n",
            "large_orphan.py": "VALUE = 'not parsed, so not provably orphaned'\n",
        },
    )
    repo = Repo(tmp_path)
    monkeypatch.setattr(dependencies, "MAX_FILE_BYTES", 20)

    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "oversized")
    repo.close()

    nodes = {node["path"]: node for node in graph["nodes"]}
    assert set(nodes) == {"main.py", "helper.py", "large_orphan.py"}
    assert nodes["main.py"]["fan_out"] == 1
    assert graph["coverage"]["languages"][0]["files_parsed"] == 1
    assert graph["metrics"]["orphan_file_count"] == 0
    assert graph["analysis"]["is_truncated"] is True
    assert "source-size" in graph["analysis"]["truncation_reasons"]


def test_js_config_alias_resolution_and_unresolved_relative_imports_are_explained(tmp_path) -> None:
    _git(tmp_path, "init", "--quiet")
    _commit(
        tmp_path,
        {
            "jsconfig.json": '{ "compilerOptions": { "baseUrl": ".", "paths": { "@core/*": ["src/core/*"] } } }',
            "src/core/main.js": 'import "./not-there.js"; import { value } from "@core/value";',
            "src/core/value.js": "export const value = true;",
            "src/core/ignored.js": 'import React from "react";',
        },
    )
    repo = Repo(tmp_path)
    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "aliases")
    repo.close()

    edge_paths = {
        (edge["source_id"], edge["target_id"]) for edge in graph["edges"]
    }
    assert ("file:src/core/main.js", "file:src/core/value.js") in edge_paths
    assert any(item["specifier"] == "./not-there.js" for item in graph["unresolved_imports"])
    assert all(item["specifier"] != "react" for item in graph["unresolved_imports"])


def test_python_resolution_metrics_cycles_orphans_and_unresolved_imports(tmp_path) -> None:
    _git(tmp_path, "init", "--quiet")
    _commit(
        tmp_path,
        {
            "pkg/__init__.py": "from . import child\n",
            "pkg/child.py": "VALUE = 1\n",
            "pkg/client.py": (
                "from . import child\n"
                "from pkg.child import VALUE\n"
                "from ..shared import value\n"
                "from pkg import missing_attr\n"
                "import pkg.cycle_a\n"
                "import pkg.missing\n"
                "from pkg.unknown import Thing\n"
                "import duplicate\n"
                "import json\n"
                "import os\n"
                "from requests import get\n"
            ),
            "pkg/cycle_a.py": "import pkg.cycle_b\n",
            "pkg/cycle_b.py": "import pkg.cycle_a\n",
            "pkg/self_cycle.py": "import pkg.self_cycle\n",
            "pkg/solo.py": "VALUE = 2\n",
            "root.py": "from . import child\n",
            "shared.py": "value = 1\n",
            "json.py": "VALUE = 'not the standard library'\n",
            "os.py": "VALUE = 'not the standard library'\n",
            "duplicate.py": "VALUE = 'root'\n",
            "src/duplicate.py": "VALUE = 'src'\n",
        },
    )
    repo = Repo(tmp_path)
    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "python-graph")
    repo.close()

    nodes = {node["path"]: node for node in graph["nodes"]}
    edges = {
        (
            edge["source_id"].removeprefix("file:"),
            edge["target_id"].removeprefix("file:"),
        )
        for edge in graph["edges"]
    }

    assert edges == {
        ("pkg/__init__.py", "pkg/child.py"),
        ("pkg/client.py", "pkg/child.py"),
        ("pkg/client.py", "shared.py"),
        ("pkg/client.py", "pkg/__init__.py"),
        ("pkg/client.py", "pkg/cycle_a.py"),
        ("pkg/cycle_a.py", "pkg/cycle_b.py"),
        ("pkg/cycle_b.py", "pkg/cycle_a.py"),
        ("pkg/self_cycle.py", "pkg/self_cycle.py"),
    }
    assert nodes["pkg/client.py"]["fan_out"] == 4
    assert nodes["pkg/child.py"]["fan_in"] == 2
    assert nodes["pkg/cycle_a.py"]["fan_in"] == 2
    assert nodes["pkg/cycle_a.py"]["fan_out"] == 1
    assert nodes["pkg/self_cycle.py"]["in_cycle"] is True
    assert nodes["pkg/solo.py"]["fan_in"] == nodes["pkg/solo.py"]["fan_out"] == 0
    assert nodes["root.py"]["fan_in"] == nodes["root.py"]["fan_out"] == 0
    assert graph["metrics"]["edge_count"] == 8
    assert graph["metrics"]["import_count"] == 9
    assert next(
        edge
        for edge in graph["edges"]
        if edge["source_id"] == "file:pkg/client.py"
        and edge["target_id"] == "file:pkg/child.py"
    )["import_count"] == 2
    assert graph["metrics"]["orphan_file_count"] == 6
    assert graph["metrics"]["circular_component_count"] == 2
    assert graph["metrics"]["circular_file_count"] == 3

    unresolved = graph["unresolved_imports"]
    assert {(item["source_id"], item["specifier"], item["reason"]) for item in unresolved} == {
        ("file:pkg/client.py", "pkg.missing", "unresolved-internal-import"),
        ("file:pkg/client.py", "pkg.unknown", "unresolved-internal-import"),
        ("file:pkg/client.py", "duplicate", "ambiguous-internal-import"),
        ("file:root.py", ".", "unresolved-relative"),
    }
    assert not any(item["specifier"] in {"json", "os", "requests"} for item in unresolved)
    assert all(
        not (
            edge["source_id"] == "file:pkg/client.py"
            and edge["target_id"] in {"file:json.py", "file:os.py"}
        )
        for edge in graph["edges"]
    )


def test_javascript_resolution_normalizes_relative_paths_and_respects_language(
    tmp_path,
) -> None:
    _git(tmp_path, "init", "--quiet")
    _commit(
        tmp_path,
        {
            "tsconfig.json": (
                '{"compilerOptions":{"baseUrl":"web/src","paths":{"@/*":["*"]}}}'
            ),
            "jsconfig.json": (
                '{"compilerOptions":{"baseUrl":"other","paths":{"@/*":["*"]}}}'
            ),
            "web/src/main.js": (
                'import "../shared";\n'
                'import "./choose";\n'
                'import "@/alias";\n'
                'import "./typed.js";\n'
                'import "./foreign.py";\n'
                'import "react";\n'
                'import "fs";\n'
                'import "node:fs";\n'
            ),
            "web/src/main.ts": (
                'import "../shared";\n'
                'import "./choose";\n'
                'import "@/alias";\n'
                'import "core";\n'
                'import "./typed.js";\n'
                'import "@/missing";\n'
            ),
            "web/shared.js": "export const shared = true;\n",
            "web/shared.ts": "export const shared: boolean = true;\n",
            "web/src/choose.js": "export const chosen = 'js';\n",
            "web/src/choose.ts": "export const chosen: string = 'ts';\n",
            "web/src/alias.js": "export const alias = 'js';\n",
            "web/src/alias.ts": "export const alias: string = 'ts';\n",
            "web/src/core.js": "export const core = 'js';\n",
            "web/src/core.ts": "export const core: string = 'ts';\n",
            "web/src/fs.js": "export const localFile = true;\n",
            "web/src/typed.ts": "export const typed: string = 'ts';\n",
            "web/src/foreign.py": "VALUE = 1\n",
            "other/core.ts": "export const core: string = 'other';\n",
            "react.js": "export const localFile = true;\n",
        },
    )
    repo = Repo(tmp_path)
    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "js-graph")
    repo.close()

    edges = {
        (
            edge["source_id"].removeprefix("file:"),
            edge["target_id"].removeprefix("file:"),
        )
        for edge in graph["edges"]
    }
    assert edges == {
        ("web/src/main.js", "web/shared.js"),
        ("web/src/main.js", "web/src/choose.js"),
        ("web/src/main.js", "web/src/alias.js"),
        ("web/src/main.ts", "web/shared.ts"),
        ("web/src/main.ts", "web/src/choose.ts"),
        ("web/src/main.ts", "web/src/alias.ts"),
        ("web/src/main.ts", "web/src/core.ts"),
        ("web/src/main.ts", "web/src/typed.ts"),
    }
    unresolved = graph["unresolved_imports"]
    assert {(item["source_id"], item["specifier"]) for item in unresolved} == {
        ("file:web/src/main.js", "./foreign.py"),
        ("file:web/src/main.js", "./typed.js"),
        ("file:web/src/main.ts", "@/missing"),
    }
    assert not any(item["specifier"] == "react" for item in unresolved)


def test_shadowed_commonjs_require_does_not_create_a_dependency_edge(tmp_path) -> None:
    _git(tmp_path, "init", "--quiet")
    _commit(
        tmp_path,
        {
            "main.js": (
                "function require(value) { return value; }\n"
                'require("./target.js");\n'
            ),
            "target.js": "export const value = true;\n",
        },
    )
    repo = Repo(tmp_path)
    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "shadowed")
    repo.close()

    assert graph["edges"] == []
    assert any("require identifier may be shadowed" in warning for warning in graph["warnings"])


def test_dependency_edge_and_evidence_limits_are_reported(monkeypatch, tmp_path) -> None:
    _git(tmp_path, "init", "--quiet")
    _commit(
        tmp_path,
        {
            "main.py": (
                "import first\n"
                "import first\n"
                "import first\n"
                "import second\n"
            ),
            "first.py": "VALUE = 1\n",
            "second.py": "VALUE = 2\n",
        },
    )
    monkeypatch.setattr(dependencies, "MAX_GRAPH_EDGES", 1)
    monkeypatch.setattr(dependencies, "MAX_IMPORT_EVIDENCE_PER_EDGE", 2)
    repo = Repo(tmp_path)
    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "limited")
    repo.close()

    assert graph["metrics"]["edge_count"] == 1
    assert graph["metrics"]["import_count"] == 3
    assert graph["edges"][0]["import_count"] == 3
    assert len(graph["edges"][0]["imports"]) == 2
    assert graph["analysis"]["is_truncated"] is True
    assert graph["analysis"]["truncation_reasons"] == ["edges", "import-evidence"]
    assert any("edges were capped" in warning for warning in graph["warnings"])
    assert any("evidence was capped" in warning for warning in graph["warnings"])


def test_unresolved_import_limit_is_reported(monkeypatch, tmp_path) -> None:
    _git(tmp_path, "init", "--quiet")
    _commit(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/main.py": "import pkg.missing_one\nimport pkg.missing_two\n",
        },
    )
    monkeypatch.setattr(dependencies, "MAX_UNRESOLVED_IMPORTS", 1)
    repo = Repo(tmp_path)
    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "unresolved-limit")
    repo.close()

    assert len(graph["unresolved_imports"]) == 1
    assert graph["analysis"]["is_truncated"] is True
    assert graph["analysis"]["truncation_reasons"] == ["unresolved-imports"]
    assert any("Unresolved import details were capped" in warning for warning in graph["warnings"])


def test_python_parser_recursion_error_does_not_abort_repository_analysis(
    monkeypatch, tmp_path
) -> None:
    _git(tmp_path, "init", "--quiet")
    _commit(tmp_path, {"nested.py": "VALUE = 1\n", "valid.js": 'import "./helper.js";\n'})
    repo = Repo(tmp_path)

    def reject_python_parse(*_args, **_kwargs):
        raise RecursionError("parser nesting limit")

    monkeypatch.setattr(dependencies.ast, "parse", reject_python_parse)
    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "deep-source")
    repo.close()

    coverage = {item["language"]: item for item in graph["coverage"]["languages"]}
    assert coverage["Python"]["syntax_errors"] == 1
    assert coverage["JavaScript"]["files_parsed"] == 1
    assert any("nested.py" in warning for warning in graph["warnings"])


def test_dependency_endpoint_validates_and_serializes_graph(monkeypatch, tmp_path) -> None:
    repo = _graph_repo(tmp_path)
    graph = dependencies.analyze_repository_dependencies(repo, "octocat", "graph")
    repository_intelligence = intelligence.analyze_repository_intelligence(
        repo, "octocat", "graph"
    )
    repo.close()
    graph["intelligence"] = repository_intelligence
    monkeypatch.setattr(
        main, "analyze_github_repository_dependencies", lambda *_args: graph
    )
    client = TestClient(main.app)

    invalid = client.get(
        "/api/v1/repositories/invalid%20owner/repository/dependencies"
    )
    response = client.get("/api/v1/repositories/octocat/graph/dependencies")

    assert invalid.status_code == 422
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["metrics"]["edge_count"] > 0
    assert payload["intelligence"]["timeline"]["total_commits"] == 1
    assert payload["edges"][0]["imports"]


def test_dependency_endpoint_computes_both_analyses_from_one_clone(
    monkeypatch, tmp_path
) -> None:
    repo = _graph_repo(tmp_path)
    clone_count = 0

    @contextmanager
    def existing_clone(*_args, **_kwargs):
        nonlocal clone_count
        clone_count += 1
        yield repo

    monkeypatch.setattr(github_analyzer, "_cloned_repository", existing_clone)
    result = github_analyzer.analyze_github_repository_dependencies(
        "octocat", "graph"
    )
    repo.close()

    assert clone_count == 1
    assert result["intelligence"]["timeline"]["total_commits"] == 1
    assert result["metrics"]["node_count"] > 0


def test_async_analysis_rejects_a_clone_at_a_different_revision(
    monkeypatch, tmp_path
) -> None:
    repo = _graph_repo(tmp_path)
    cloned_revision = repo.git.rev_parse("HEAD").strip()
    callback_called = False

    @contextmanager
    def existing_clone(*_args, **_kwargs):
        yield repo

    def mark_analyzing():
        nonlocal callback_called
        callback_called = True

    monkeypatch.setattr(github_analyzer, "_cloned_repository", existing_clone)
    with pytest.raises(
        github_analyzer.RepositoryAnalysisError,
        match="repository changed during analysis",
    ):
        github_analyzer.analyze_github_repository_dependencies(
            "octocat",
            "graph",
            on_cloned=mark_analyzing,
            expected_revision="0" * len(cloned_revision),
        )

    assert not callback_called
    repo.close()
