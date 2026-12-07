"""Bounded, static dependency extraction for tracked Python and JS/TS files."""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
import posixpath
from pathlib import PurePosixPath
import sys
from typing import Iterable

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Parser

from app.services.github_analyzer import RepositoryAnalysisError
from app.services.repository_intelligence import _git_stream, _read_nul_tokens

logger = logging.getLogger(__name__)

MAX_TRACKED_ENTRIES = 100_000
MAX_SOURCE_FILES = 1_500
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_SOURCE_BYTES = 24 * 1024 * 1024
MAX_GRAPH_EDGES = 12_000
MAX_IMPORT_EVIDENCE_PER_EDGE = 100
MAX_UNRESOLVED_IMPORTS = 2_000
MAX_WARNINGS = 50
GIT_TIMEOUT_SECONDS = 180

_EXCLUDED_COMPONENTS = frozenset(
    {
        ".git",
        ".next",
        ".nuxt",
        ".venv",
        "venv",
        "__pycache__",
        "build",
        "coverage",
        "dist",
        "node_modules",
        "out",
        "target",
        "third_party",
        "third-party",
        "vendor",
    }
)
_PYTHON_SUFFIXES = (".py", ".pyi")
_JAVASCRIPT_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs")
_TYPESCRIPT_SUFFIXES = (".ts", ".tsx", ".mts", ".cts")
_JS_RESOLUTION_SUFFIXES = (
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
)
_SOURCE_ROOT_NAMES = frozenset({"src", "lib", "python"})
_PYTHON_STDLIB_MODULES = frozenset(sys.stdlib_module_names).union(
    sys.builtin_module_names
)
_JAVASCRIPT_BUILTIN_MODULES = frozenset(
    {
        "_http_agent", "_http_client", "_http_common", "_http_incoming",
        "_http_outgoing", "_http_server", "_stream_duplex", "_stream_passthrough",
        "_stream_readable", "_stream_transform", "_stream_wrap", "_stream_writable",
        "_tls_common", "_tls_wrap", "assert", "async_hooks", "buffer",
        "child_process", "cluster", "console", "constants", "crypto", "dgram",
        "diagnostics_channel", "dns", "domain", "events", "fs", "http", "http2",
        "https", "inspector", "module", "net", "os", "path", "perf_hooks",
        "process", "punycode", "querystring", "readline", "repl", "sea", "sqlite", "stream",
        "string_decoder", "sys", "timers", "tls", "trace_events", "tty", "url",
        "test", "util", "v8", "vm", "wasi", "worker_threads", "zlib",
    }
)
_UNSUPPORTED_SOURCE_SUFFIXES = {
    ".c": "C/C++",
    ".cc": "C/C++",
    ".cpp": "C/C++",
    ".h": "C/C++",
    ".hpp": "C/C++",
    ".hxx": "C/C++",
    ".cs": "C#",
    ".go": "Go",
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".php": "PHP",
    ".rb": "Ruby",
    ".rs": "Rust",
    ".scala": "Scala",
    ".swift": "Swift",
    ".vue": "Vue",
    ".svelte": "Svelte",
}


@dataclass(frozen=True)
class _TrackedBlob:
    path: str
    object_id: str
    language: str


@dataclass(frozen=True)
class _ImportReference:
    specifier: str
    line: int
    target_path: str | None = None


def _language_for_path(path: str) -> str | None:
    lowered = path.casefold()
    if lowered.endswith(_PYTHON_SUFFIXES):
        return "Python"
    if lowered.endswith(_TYPESCRIPT_SUFFIXES):
        return "TypeScript"
    if lowered.endswith(_JAVASCRIPT_SUFFIXES):
        return "JavaScript"
    return None


def _eligible_source_path(path: str) -> bool:
    components = path.split("/")
    return (
        bool(path)
        and not path.startswith("/")
        and not any(component in {"", ".", ".."} for component in components)
        and not any(component.casefold() in _EXCLUDED_COMPONENTS for component in components)
    )


def _tracked_source_blobs(repo) -> tuple[list[_TrackedBlob], bool, int, dict[str, int]]:
    blobs: list[_TrackedBlob] = []
    scanned_entries = 0
    source_count = 0
    truncated = False
    unsupported_languages: dict[str, int] = defaultdict(int)

    with _git_stream(repo, ["ls-tree", "-r", "-z", "--full-tree", "HEAD"]) as git:
        for token in _read_nul_tokens(git.stdout):
            if not token:
                continue
            scanned_entries += 1
            if scanned_entries > MAX_TRACKED_ENTRIES:
                truncated = True
                git.stop()
                break

            try:
                metadata, path_bytes = token.split(b"\t", 1)
                mode, object_type, object_id = metadata.decode("ascii").split()
                path = path_bytes.decode("utf-8")
            except (UnicodeDecodeError, ValueError):
                logger.warning("Skipped a tracked path that could not be decoded.")
                continue

            if object_type != "blob" or mode not in {"100644", "100755"}:
                continue
            language = _language_for_path(path)
            is_config = path in {"tsconfig.json", "jsconfig.json"}
            if not _eligible_source_path(path):
                continue
            if language is None and not is_config:
                unsupported = _UNSUPPORTED_SOURCE_SUFFIXES.get(
                    PurePosixPath(path).suffix.casefold()
                )
                if unsupported:
                    unsupported_languages[unsupported] += 1
                continue
            if language is not None and source_count >= MAX_SOURCE_FILES:
                truncated = True
                git.stop()
                break
            blobs.append(_TrackedBlob(path, object_id, language or "Config"))
            if language is not None:
                source_count += 1

    return blobs, truncated, scanned_entries, dict(unsupported_languages)


def _run_git(repo, arguments: list[str], input_data: bytes = b"") -> bytes:
    import subprocess

    try:
        result = subprocess.run(
            ["git", "-C", repo.working_dir, *arguments],
            input=input_data,
            capture_output=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        logger.warning("A dependency metadata command timed out.")
        raise RepositoryAnalysisError(
            f"Dependency analysis exceeded the {GIT_TIMEOUT_SECONDS}-second limit.",
            status_code=504,
        ) from exc
    except OSError as exc:
        logger.exception("Unable to start a dependency metadata command.")
        raise RepositoryAnalysisError(
            "Dependency metadata analysis could not start.", status_code=503
        ) from exc
    if result.returncode != 0:
        logger.error("A dependency metadata command failed with exit code %s.", result.returncode)
        raise RuntimeError("Dependency metadata could not be read.")
    return result.stdout


def _load_source_contents(repo, blobs: list[_TrackedBlob]) -> tuple[dict[str, bytes], int]:
    if not blobs:
        return {}, 0

    object_ids = [blob.object_id for blob in blobs]
    sizes_output = _run_git(
        repo,
        ["cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)"],
        ("\n".join(object_ids) + "\n").encode("ascii"),
    )
    sizes_by_id: dict[str, int] = {}
    for row in sizes_output.splitlines():
        fields = row.decode("ascii", errors="replace").split()
        if len(fields) == 3 and fields[1] == "blob":
            try:
                sizes_by_id[fields[0]] = int(fields[2])
            except ValueError:
                continue

    selected: list[_TrackedBlob] = []
    total_bytes = 0
    skipped_size_count = 0
    for blob in blobs:
        size = sizes_by_id.get(blob.object_id)
        if size is None or size > MAX_FILE_BYTES:
            skipped_size_count += 1
            continue
        if total_bytes + size > MAX_TOTAL_SOURCE_BYTES:
            skipped_size_count += 1
            continue
        total_bytes += size
        selected.append(blob)

    if not selected:
        return {}, skipped_size_count

    batch = _run_git(
        repo,
        ["cat-file", "--batch"],
        ("\n".join(blob.object_id for blob in selected) + "\n").encode("ascii"),
    )
    contents: dict[str, bytes] = {}
    offset = 0
    for blob in selected:
        header_end = batch.find(b"\n", offset)
        if header_end < 0:
            raise RuntimeError("Dependency source data was incomplete.")
        header = batch[offset:header_end].decode("ascii", errors="replace").split()
        if len(header) != 3 or header[1] != "blob":
            offset = header_end + 1
            continue
        try:
            size = int(header[2])
        except ValueError as exc:
            raise RuntimeError("Dependency source metadata was invalid.") from exc
        content_start = header_end + 1
        content_end = content_start + size
        if content_end >= len(batch) or batch[content_end:content_end + 1] != b"\n":
            raise RuntimeError("Dependency source data was incomplete.")
        contents[blob.path] = batch[content_start:content_end]
        offset = content_end + 1
    return contents, skipped_size_count


def _tree_string(node) -> str | None:
    if node is None or node.type not in {"string", "string_fragment"}:
        return None
    raw = node.text.decode("utf-8", errors="replace")
    if node.type == "string_fragment":
        return raw
    if len(raw) < 2:
        return None
    literal = raw[1:-1]
    if raw.startswith('"'):
        try:
            value = json.loads(raw)
            return value if isinstance(value, str) else None
        except json.JSONDecodeError:
            return None
    try:
        value = ast.literal_eval(raw)
        return value if isinstance(value, str) else None
    except (SyntaxError, ValueError):
        return literal


def _javascript_imports(
    content: bytes, path: str
) -> tuple[list[_ImportReference], bool, bool]:
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix == ".tsx":
        language = Language(tree_sitter_typescript.language_tsx())
    elif suffix in {".ts", ".mts", ".cts"}:
        language = Language(tree_sitter_typescript.language_typescript())
    else:
        language = Language(tree_sitter_javascript.language())
    root = Parser(language).parse(content).root_node
    nodes = []
    stack = [root]
    while stack:
        node = stack.pop()
        nodes.append(node)
        stack.extend(reversed(node.children))

    def is_direct_require_call(node) -> bool:
        parent = node.parent
        if parent is None or parent.type != "call_expression":
            return False
        function = parent.child_by_field_name("function")
        return (
            function is not None
            and function.start_byte == node.start_byte
            and function.end_byte == node.end_byte
        )

    has_other_require_reference = any(
        node.child_count == 0
        and node.text == b"require"
        and not is_direct_require_call(node)
        for node in nodes
    )
    imports: list[_ImportReference] = []
    skipped_shadowed_require = False
    for node in nodes:
        source_node = None
        if node.type in {"import_statement", "export_statement"}:
            source_node = node.child_by_field_name("source")
        elif node.type == "call_expression":
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if function is not None and function.type == "identifier" and function.text == b"require":
                if has_other_require_reference:
                    skipped_shadowed_require = True
                elif arguments is not None and arguments.named_children:
                    source_node = arguments.named_children[0]
        specifier = _tree_string(source_node)
        if specifier:
            imports.append(_ImportReference(specifier, node.start_point.row + 1))
    return imports, root.has_error, skipped_shadowed_require


def _python_module_keys(path: str) -> set[str]:
    without_suffix = path[:-4] if path.endswith(".pyi") else path[:-3]
    if without_suffix.endswith("/__init__"):
        without_suffix = without_suffix[:-9]
    parts = [part for part in without_suffix.split("/") if part]
    keys = {".".join(parts)} if parts else set()
    for index, part in enumerate(parts):
        if part.casefold() in _SOURCE_ROOT_NAMES and index + 1 < len(parts):
            keys.add(".".join(parts[index + 1:]))
    return keys


def _python_targets(
    path: str,
    content: bytes,
    module_index: dict[str, list[str]],
) -> tuple[list[_ImportReference], list[tuple[_ImportReference, str]]]:
    tree = ast.parse(content, filename=path)
    references: list[_ImportReference] = []
    unresolved: list[tuple[_ImportReference, str]] = []

    def lookup(module: str) -> str | None:
        candidates = module_index.get(module, [])
        return candidates[0] if len(candidates) == 1 else None

    def is_project_module(module: str) -> bool:
        return bool(module) and (
            module in module_index
            or any(candidate.startswith(f"{module}.") for candidate in module_index)
            or any(module.startswith(f"{candidate}.") for candidate in module_index)
        )

    def unresolved_reason(module: str) -> str:
        return (
            "ambiguous-internal-import"
            if module in module_index
            else "unresolved-internal-import"
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".", 1)[0] in _PYTHON_STDLIB_MODULES:
                    continue
                target = lookup(alias.name)
                if target:
                    references.append(
                        _ImportReference(alias.name, node.lineno, target)
                    )
                elif is_project_module(alias.name):
                    unresolved.append(
                        (_ImportReference(alias.name, node.lineno), unresolved_reason(alias.name))
                    )
        elif isinstance(node, ast.ImportFrom):
            invalid_relative = False
            if node.level:
                directory = path.rpartition("/")[0]
                package_parts = [part for part in directory.split("/") if part]
                ascend = node.level - 1
                if not package_parts or ascend > len(package_parts):
                    base_parts = []
                    invalid_relative = True
                else:
                    base_parts = package_parts[: len(package_parts) - ascend]
                if node.module:
                    base_parts.extend(node.module.split("."))
                base_module = ".".join(base_parts)
                is_relative = True
            else:
                base_module = node.module or ""
                is_relative = False

            if (
                not is_relative
                and base_module.split(".", 1)[0] in _PYTHON_STDLIB_MODULES
            ):
                continue

            base_target = (
                lookup(base_module)
                if base_module and not invalid_relative
                else None
            )
            found_submodule = False
            for alias in node.names:
                if alias.name == "*":
                    continue
                candidate = ".".join(part for part in (base_module, alias.name) if part)
                submodule_target = (
                    lookup(candidate)
                    if candidate and not invalid_relative
                    else None
                )
                if submodule_target:
                    references.append(
                        _ImportReference(
                            "." * node.level + candidate if node.level else candidate,
                            node.lineno,
                            submodule_target,
                        )
                    )
                    found_submodule = True
                elif not node.module and is_relative and base_target:
                    references.append(
                        _ImportReference("." * node.level + alias.name, node.lineno, base_target)
                    )
                elif not node.module and not is_relative and base_target:
                    references.append(_ImportReference(alias.name, node.lineno, base_target))
            if node.module and base_target:
                module_specifier = "." * node.level + node.module
                references.append(
                    _ImportReference(module_specifier, node.lineno, base_target)
                )
            elif (
                node.module
                and not is_relative
                and is_project_module(base_module)
            ):
                unresolved.append(
                    (
                        _ImportReference(base_module, node.lineno),
                        unresolved_reason(base_module),
                    )
                )
            elif is_relative and not found_submodule and base_target:
                references.append(
                    _ImportReference("." * node.level + (node.module or ""), node.lineno, base_target)
                )
            elif is_relative and (not found_submodule or invalid_relative):
                unresolved.append(
                    (
                        _ImportReference("." * node.level + (node.module or ""), node.lineno),
                        "unresolved-relative",
                    )
                )
    unique = list(dict.fromkeys(references))
    return unique, unresolved


def _strip_jsonc_comments(text: str) -> str:
    output: list[str] = []
    index = 0
    in_string = False
    escaped = False
    while index < len(text):
        current = text[index]
        following = text[index + 1] if index + 1 < len(text) else ""
        if in_string:
            output.append(current)
            if escaped:
                escaped = False
            elif current == "\\":
                escaped = True
            elif current == '"':
                in_string = False
            index += 1
            continue
        if current == '"':
            in_string = True
            output.append(current)
            index += 1
        elif current == "/" and following == "/":
            index += 2
            while index < len(text) and text[index] not in "\r\n":
                index += 1
        elif current == "/" and following == "*":
            index += 2
            while index + 1 < len(text) and text[index:index + 2] != "*/":
                index += 1
            index = min(index + 2, len(text))
        else:
            output.append(current)
            index += 1

    clean = "".join(output)
    output.clear()
    index = 0
    in_string = False
    escaped = False
    while index < len(clean):
        current = clean[index]
        if in_string:
            output.append(current)
            if escaped:
                escaped = False
            elif current == "\\":
                escaped = True
            elif current == '"':
                in_string = False
            index += 1
        elif current == '"':
            in_string = True
            output.append(current)
            index += 1
        elif current == ",":
            lookahead = index + 1
            while lookahead < len(clean) and clean[lookahead].isspace():
                lookahead += 1
            if lookahead >= len(clean) or clean[lookahead] not in "}]":
                output.append(current)
            index += 1
        else:
            output.append(current)
            index += 1
    return "".join(output)


def _javascript_configurations(
    content_by_path: dict[str, bytes],
) -> tuple[str | None, list[tuple[str, list[str]]], list[str]]:
    base_url: str | None = None
    aliases: list[tuple[str, list[str]]] = []
    warnings: list[str] = []
    path = next(
        (
            candidate
            for candidate in ("tsconfig.json", "jsconfig.json")
            if candidate in content_by_path
        ),
        None,
    )
    if path is None:
        return base_url, aliases, warnings

    try:
        config = json.loads(
            _strip_jsonc_comments(content_by_path[path].decode("utf-8"))
        )
        options = config.get("compilerOptions", {})
        configured_base = options.get("baseUrl")
        if isinstance(configured_base, str):
            normalized_base = posixpath.normpath(
                posixpath.join(posixpath.dirname(path), configured_base)
            )
            if (
                normalized_base == ".."
                or normalized_base.startswith("../")
                or normalized_base.startswith("/")
            ):
                warnings.append(f"Ignored unsafe baseUrl in {path}.")
            elif normalized_base != ".":
                base_url = normalized_base
        paths = options.get("paths", {})
        if isinstance(paths, dict):
            for pattern, targets in paths.items():
                if not isinstance(pattern, str) or not isinstance(targets, list):
                    continue
                normalized_targets = [
                    str(PurePosixPath(base_url or ".") / target)
                    for target in targets
                    if isinstance(target, str)
                ]
                if normalized_targets:
                    aliases.append((pattern, normalized_targets))
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError, TypeError):
        warnings.append(
            f"Ignored malformed {path}; project path aliases may be incomplete."
        )
    return base_url, aliases, warnings


def _js_candidate_paths(base: str, source_language: str) -> Iterable[str]:
    normalized = posixpath.normpath(base)
    suffix = PurePosixPath(normalized).suffix.casefold()
    if suffix:
        yield normalized
        if source_language == "TypeScript":
            substitutions = {
                ".js": (".ts", ".tsx"),
                ".jsx": (".tsx",),
                ".mjs": (".mts",),
                ".cjs": (".cts",),
            }
            stem = normalized[: -len(suffix)]
            for replacement in substitutions.get(suffix, ()):
                yield stem + replacement
        return
    if source_language == "JavaScript":
        extensions = (
            ".js", ".jsx", ".mjs", ".cjs",
            ".ts", ".tsx", ".mts", ".cts",
        )
    else:
        extensions = _JS_RESOLUTION_SUFFIXES
    for extension in extensions:
        yield normalized + extension
    for extension in extensions:
        yield str(PurePosixPath(normalized) / f"index{extension}")


def _resolve_javascript_import(
    source_path: str,
    specifier: str,
    source_paths: set[str],
    base_url: str | None,
    aliases: list[tuple[str, list[str]]],
) -> tuple[str | None, bool]:
    candidates: list[str] = []
    is_project_import = specifier.startswith(".")
    source_language = _language_for_path(source_path) or "JavaScript"
    if specifier.startswith("."):
        candidates.append(
            posixpath.normpath(posixpath.join(posixpath.dirname(source_path), specifier))
        )
    else:
        if specifier.startswith("node:") or specifier.split("/", 1)[0] in _JAVASCRIPT_BUILTIN_MODULES:
            return None, False

        ordered_aliases = sorted(
            aliases,
            key=lambda item: (
                "*" not in item[0],
                len(item[0].partition("*")[0]),
                len(item[0].partition("*")[2]),
            ),
            reverse=True,
        )
        for pattern, targets in ordered_aliases:
            if "*" in pattern:
                prefix, _, suffix = pattern.partition("*")
                if specifier.startswith(prefix) and specifier.endswith(suffix):
                    middle = specifier[len(prefix):len(specifier) - len(suffix) if suffix else None]
                    is_project_import = True
                    candidates.extend(
                        posixpath.normpath(target.replace("*", middle, 1))
                        for target in targets
                    )
            elif specifier == pattern:
                is_project_import = True
                candidates.extend(posixpath.normpath(target) for target in targets)
        if base_url:
            candidates.append(posixpath.normpath(posixpath.join(base_url, specifier)))

    for candidate in candidates:
        for resolved in _js_candidate_paths(candidate, source_language):
            normalized = posixpath.normpath(resolved)
            if _eligible_source_path(normalized) and normalized in source_paths:
                return normalized, is_project_import
    return None, is_project_import


def _component_id(paths: Iterable[str]) -> str:
    digest = hashlib.sha1("\0".join(sorted(paths)).encode("utf-8")).hexdigest()[:12]
    return f"component:{digest}"


def _graph_components(
    node_ids: list[str],
    adjacency: dict[str, set[str]],
    reverse: dict[str, set[str]],
) -> list[list[str]]:
    visited: set[str] = set()
    order: list[str] = []
    for start in node_ids:
        if start in visited:
            continue
        stack = [(start, False)]
        while stack:
            node, expanded = stack.pop()
            if expanded:
                order.append(node)
                continue
            if node in visited:
                continue
            visited.add(node)
            stack.append((node, True))
            for neighbor in sorted(adjacency[node], reverse=True):
                if neighbor not in visited:
                    stack.append((neighbor, False))

    visited.clear()
    components: list[list[str]] = []
    for start in reversed(order):
        if start in visited:
            continue
        component: list[str] = []
        stack = [start]
        visited.add(start)
        while stack:
            node = stack.pop()
            component.append(node)
            for neighbor in sorted(reverse[node], reverse=True):
                if neighbor not in visited:
                    visited.add(neighbor)
                    stack.append(neighbor)
        components.append(sorted(component))
    return components


def _weak_components(node_ids: list[str], adjacency: dict[str, set[str]], reverse: dict[str, set[str]]) -> list[list[str]]:
    visited: set[str] = set()
    components: list[list[str]] = []
    for start in node_ids:
        if start in visited:
            continue
        component: list[str] = []
        pending = [start]
        visited.add(start)
        while pending:
            node = pending.pop()
            component.append(node)
            for neighbor in adjacency[node] | reverse[node]:
                if neighbor not in visited:
                    visited.add(neighbor)
                    pending.append(neighbor)
        components.append(sorted(component))
    return sorted(components, key=lambda group: group[0])


def _build_graph(
    repo,
    source_blobs: list[_TrackedBlob],
    contents: dict[str, bytes],
    *,
    tree_truncated: bool,
    skipped_oversize: int,
    tracked_entries: int,
    unsupported_languages: dict[str, int] | None = None,
) -> dict:
    language_stats = {
        language: {"files_discovered": 0, "files_parsed": 0, "syntax_errors": 0}
        for language in ("Python", "JavaScript", "TypeScript")
    }
    for blob in source_blobs:
        if blob.language in language_stats:
            language_stats[blob.language]["files_discovered"] += 1

    source_paths = {
        blob.path for blob in source_blobs if blob.language in language_stats
    }
    javascript_source_paths = {
        path for path in source_paths
        if _language_for_path(path) in {"JavaScript", "TypeScript"}
    }
    module_index_lists: dict[str, list[str]] = defaultdict(list)
    for path in source_paths:
        if _language_for_path(path) == "Python":
            for module in _python_module_keys(path):
                module_index_lists[module].append(path)
    module_index = {
        key: sorted(set(paths))
        for key, paths in module_index_lists.items()
    }
    base_url, aliases, config_warnings = _javascript_configurations(contents)
    warnings = list(config_warnings)
    unsupported_languages = unsupported_languages or {}
    if unsupported_languages:
        summary = ", ".join(
            f"{language} ({count})"
            for language, count in sorted(unsupported_languages.items())
        )
        warnings.append(f"Unsupported tracked source languages were excluded: {summary}.")
    unresolved: list[dict] = []
    edge_evidence: dict[tuple[str, str], list[dict]] = defaultdict(list)
    edge_import_counts: dict[tuple[str, str], int] = defaultdict(int)
    parsed_source_paths: set[str] = set()
    truncated_reasons: set[str] = set()
    if tree_truncated:
        truncated_reasons.add("tracked-tree")
    if skipped_oversize:
        truncated_reasons.add("source-size")
        warnings.append(
            f"Skipped {skipped_oversize} source/config files that exceeded per-file or total byte limits."
        )

    for path, content in contents.items():
        language = _language_for_path(path)
        if language is None:
            continue
        language_stats[language]["files_parsed"] += 1
        references: list[_ImportReference] = []
        relative_unresolved: list[tuple[_ImportReference, str]] = []
        if language == "Python":
            try:
                references, relative_unresolved = _python_targets(path, content, module_index)
                parsed_source_paths.add(path)
            except (SyntaxError, ValueError, UnicodeDecodeError, RecursionError) as exc:
                language_stats[language]["syntax_errors"] += 1
                if len(warnings) < MAX_WARNINGS:
                    warnings.append(
                        f"Could not parse {path} as Python (syntax/encoding/complexity error at line {getattr(exc, 'lineno', None) or 'unknown'})."
                    )
                continue
        elif language in {"JavaScript", "TypeScript"}:
            try:
                references, has_error, skipped_require = _javascript_imports(
                    content, path
                )
                if has_error:
                    language_stats[language]["syntax_errors"] += 1
                    if len(warnings) < MAX_WARNINGS:
                        warnings.append(
                            f"Parser reported syntax errors in {path}; valid static imports were retained."
                        )
                else:
                    parsed_source_paths.add(path)
                if skipped_require and len(warnings) < MAX_WARNINGS:
                    warnings.append(
                        f"Skipped CommonJS require calls in {path}; the require identifier may be shadowed."
                    )
            except (ValueError, UnicodeDecodeError, RuntimeError) as exc:
                language_stats[language]["syntax_errors"] += 1
                logger.warning("Could not parse tracked source %s: %s", path, type(exc).__name__)
                if len(warnings) < MAX_WARNINGS:
                    warnings.append(f"Could not parse {path}; its imports were skipped.")
                continue

        source_id = f"file:{path}"
        for reference in references:
            if language == "Python":
                target_path = reference.target_path
                specifier = reference.specifier
                is_project_import = target_path is not None
            else:
                specifier = reference.specifier
                target_path, is_project_import = _resolve_javascript_import(
                    path, specifier, javascript_source_paths, base_url, aliases
                )
            if target_path is None:
                if (
                    language == "Python"
                    or specifier.startswith(".")
                    or is_project_import
                ):
                    if len(unresolved) < MAX_UNRESOLVED_IMPORTS:
                        unresolved.append(
                            {
                                "source_id": source_id,
                                "specifier": specifier,
                                "line": reference.line,
                                "language": language,
                                "reason": "unresolved-internal-import",
                            }
                        )
                    else:
                        truncated_reasons.add("unresolved-imports")
                continue
            if target_path not in source_paths:
                continue
            target_id = f"file:{target_path}"
            key = (source_id, target_id)
            if key not in edge_evidence and len(edge_evidence) >= MAX_GRAPH_EDGES:
                truncated_reasons.add("edges")
                continue
            edge_import_counts[key] += 1
            if len(edge_evidence[key]) < MAX_IMPORT_EVIDENCE_PER_EDGE:
                edge_evidence[key].append(
                    {"specifier": specifier, "line": reference.line}
                )
            else:
                truncated_reasons.add("import-evidence")

        for reference, reason in relative_unresolved:
            if len(unresolved) < MAX_UNRESOLVED_IMPORTS:
                unresolved.append(
                    {
                        "source_id": source_id,
                        "specifier": reference.specifier,
                        "line": reference.line,
                        "language": language,
                        "reason": reason,
                    }
                )
            else:
                truncated_reasons.add("unresolved-imports")

    node_ids = [f"file:{path}" for path in sorted(source_paths)]
    paths_by_id = {f"file:{path}": path for path in source_paths}
    adjacency: dict[str, set[str]] = {node_id: set() for node_id in node_ids}
    reverse: dict[str, set[str]] = {node_id: set() for node_id in node_ids}
    edges = []
    for (source_id, target_id), evidence in sorted(edge_evidence.items()):
        adjacency[source_id].add(target_id)
        reverse[target_id].add(source_id)
        edges.append(
            {
                "id": f"{source_id}->{target_id}",
                "source_id": source_id,
                "target_id": target_id,
                "import_count": edge_import_counts[(source_id, target_id)],
                "imports": evidence,
            }
        )

    strong_components = _graph_components(node_ids, adjacency, reverse)
    cycle_by_node: dict[str, str] = {}
    for component in strong_components:
        is_cycle = len(component) > 1 or (
            len(component) == 1 and component[0] in adjacency[component[0]]
        )
        if is_cycle:
            cycle_id = _component_id(paths_by_id[node_id] for node_id in component)
            cycle_by_node.update({node_id: cycle_id for node_id in component})

    weak_components = _weak_components(node_ids, adjacency, reverse)
    weak_component_by_node: dict[str, str] = {}
    component_payloads = []
    for component in weak_components:
        component_id = _component_id(paths_by_id[node_id] for node_id in component)
        weak_component_by_node.update({node_id: component_id for node_id in component})
        component_payloads.append(
            {"id": component_id, "file_count": len(component), "node_ids": component}
        )

    dependency_impact: dict[str, int] = {}
    for node_id in node_ids:
        visited = {node_id}
        pending = list(reverse[node_id])
        while pending:
            dependent = pending.pop()
            if dependent in visited:
                continue
            visited.add(dependent)
            pending.extend(reverse[dependent])
        dependency_impact[node_id] = len(visited) - 1

    nodes = []
    for node_id in node_ids:
        path = paths_by_id[node_id]
        folder = path.rpartition("/")[0] or "(root)"
        nodes.append(
            {
                "id": node_id,
                "path": path,
                "name": PurePosixPath(path).name,
                "folder": folder,
                "language": _language_for_path(path),
                "fan_in": len(reverse[node_id]),
                "fan_out": len(adjacency[node_id]),
                "in_cycle": node_id in cycle_by_node,
                "cycle_id": cycle_by_node.get(node_id),
                "component_id": weak_component_by_node[node_id],
                "dependency_impact": dependency_impact[node_id],
            }
        )

    orphan_count = sum(
        paths_by_id[node_id] in parsed_source_paths
        and not adjacency[node_id]
        and not reverse[node_id]
        for node_id in node_ids
    )
    cycle_ids = set(cycle_by_node.values())
    if tree_truncated:
        warnings.append(
            f"Tracked-file discovery stopped after {MAX_TRACKED_ENTRIES:,} entries."
            if tracked_entries > MAX_TRACKED_ENTRIES
            else f"Source-file discovery stopped at {MAX_SOURCE_FILES:,} files."
        )
    if "edges" in truncated_reasons:
        warnings.append(f"Dependency edges were capped at {MAX_GRAPH_EDGES:,}.")
    if "import-evidence" in truncated_reasons:
        warnings.append(
            f"Import evidence was capped at {MAX_IMPORT_EVIDENCE_PER_EDGE} entries per edge."
        )
    if "unresolved-imports" in truncated_reasons:
        warnings.append(f"Unresolved import details were capped at {MAX_UNRESOLVED_IMPORTS:,}.")
    for language, stats in language_stats.items():
        if stats["files_discovered"] == 0:
            warnings.append(f"No {language} source files were found in the tracked tree.")
    if not repo.head.is_valid():
        warnings.append("The repository has no commits or tracked source files.")

    limitations = [
        "Only tracked Python, JavaScript, and TypeScript source files are parsed; source code is never executed.",
        "Python standard-library/external imports and unmatched JavaScript/TypeScript bare package imports are excluded from the graph.",
        "Python absolute imports are resolved against tracked modules at the repository root and conventional src/lib/python roots.",
        "Unmatched Python absolute imports are reported as unresolved only when they fall under a tracked project module; other unmatched names are treated as external.",
        "Python from-package imports with unqualified names can refer to package attributes or submodules, which static analysis cannot always distinguish.",
        "JavaScript/TypeScript path aliases are read from root tsconfig.json or jsconfig.json; unsupported config inheritance is not evaluated.",
        "JavaScript/TypeScript package.json export maps are not evaluated; CommonJS require calls are skipped when the identifier may be locally shadowed.",
        "Dynamic imports, computed require calls, and import patterns outside static AST forms are not included.",
    ]
    if skipped_oversize:
        limitations.append(
            f"Source files are limited to {MAX_FILE_BYTES:,} bytes each and {MAX_TOTAL_SOURCE_BYTES:,} bytes total."
        )
    if truncated_reasons:
        limitations.append("Dependency graph analysis was truncated by one or more configured bounds.")
    if len(warnings) > MAX_WARNINGS:
        warnings = warnings[:MAX_WARNINGS]

    analyzed_imports = sum(edge_import_counts.values())
    return {
        "owner": "",
        "repository": "",
        "analyzed_at": datetime.now(timezone.utc),
        "coverage": {
            "supported_languages": ["Python", "JavaScript", "TypeScript"],
            "unsupported_languages": [
                {"language": language, "files_discovered": count}
                for language, count in sorted(unsupported_languages.items())
            ],
            "languages": [
                {"language": language, **stats}
                for language, stats in language_stats.items()
            ],
        },
        "nodes": nodes,
        "edges": edges,
        "components": component_payloads,
        "unresolved_imports": unresolved,
        "metrics": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "import_count": analyzed_imports,
            "orphan_file_count": orphan_count,
            "connected_component_count": len(weak_components),
            "component_sizes": sorted(
                (len(component) for component in weak_components), reverse=True
            ),
            "circular_component_count": len(cycle_ids),
            "circular_file_count": len(cycle_by_node),
        },
        "analysis": {
            "tracked_entries_scanned": tracked_entries,
            "source_files_scanned": sum(
                blob.language != "Config" for blob in source_blobs
            ),
            "source_files_parsed": sum(
                stats["files_parsed"] for stats in language_stats.values()
            ),
            "is_truncated": bool(truncated_reasons),
            "truncation_reasons": sorted(truncated_reasons),
            "limitations": limitations,
        },
        "warnings": warnings,
    }


def analyze_repository_dependencies(repo, owner: str, repository: str) -> dict:
    """Extract internal static imports and bounded graph metrics from one clone."""
    if not repo.head.is_valid():
        result = _build_graph(
            repo, [], {}, tree_truncated=False, skipped_oversize=0, tracked_entries=0
        )
        result["owner"] = owner
        result["repository"] = repository
        return result

    try:
        blobs, tree_truncated, tracked_entries, unsupported_languages = _tracked_source_blobs(repo)
        contents, skipped_oversize = _load_source_contents(repo, blobs)
    except RepositoryAnalysisError:
        raise
    except (RuntimeError, OSError) as exc:
        logger.exception("Repository dependency analysis failed for %s/%s", owner, repository)
        raise RuntimeError("Repository dependency analysis could not complete.") from exc

    result = _build_graph(
        repo,
        blobs,
        contents,
        tree_truncated=tree_truncated,
        skipped_oversize=skipped_oversize,
        tracked_entries=tracked_entries,
        unsupported_languages=unsupported_languages,
    )
    result["owner"] = owner
    result["repository"] = repository
    return result
