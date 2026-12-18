"""
Linter for MAL files.

The rules look for things that are legal MAL but probably not intended, or that go against the
usual naming conventions. Errors, such as unknown assets or steps, are the job of
`ts.semantic`. Rules can be configured in `.mal.toml` (see `config`), and a diagnostic can be
silenced with a `// mal-lint-ignore rule-name` comment on the line above (or at the end of the
same line). Without rule names, the comment silences every rule.
"""

import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from tree_sitter import Node

from .config import LINT_RULES, ConfigError, LintConfig, find_config, load_config
from .lsp.classes import Document
from .lsp.utils import PARSER, load_including_files, recursive_parsing
from .ts.semantic import check_document
from .ts.utils import INCLUDED_FILES_QUERY, query_for_error_nodes, run_query
from .ts.utils import tree_sitter_to_lsp_position as to_lsp_position

# LSP DiagnosticSeverity values
SEVERITIES = {"error": 1, "warning": 2, "info": 3, "hint": 4}
UNNECESSARY = 1  # LSP DiagnosticTag

PASCAL_CASE = re.compile(r"[A-Z][A-Za-z0-9]*")
CAMEL_CASE = re.compile(r"[a-z][A-Za-z0-9]*")
IGNORE_COMMENT = re.compile(r"mal-lint-ignore\b([\w\s,-]*)")


@dataclass(frozen=True)
class Finding:
    rule: str
    node: Node
    message: str
    unnecessary: bool = False


def walk(node: Node) -> Iterator[Node]:
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


def lint_document(
    document: Document, storage: dict, config: LintConfig | None = None
) -> list[dict]:
    """The LSP diagnostics of the lint rules for a document."""
    config = config or LintConfig()
    root = document.tree.root_node
    if root.has_error:
        return []

    findings = [
        *naming(root),
        *unused_variables(root, storage),
        *duplicate_variables(root),
        *extends_cycles(root, storage),
        *step_rules(root),
    ]
    ignored = ignored_lines(root, document.text)

    diagnostics = []
    for finding in findings:
        level = config.levels.get(finding.rule, LINT_RULES[finding.rule])
        if level == "off" or is_ignored(ignored, finding):
            continue
        start = to_lsp_position(document.text, finding.node.start_point)
        end = to_lsp_position(document.text, finding.node.end_point)
        diagnostic = {
            "range": {
                "start": {"line": start.line, "character": start.character},
                "end": {"line": end.line, "character": end.character},
            },
            "severity": SEVERITIES[level],
            "code": finding.rule,
            "source": "mal-ls",
            "message": finding.message,
        }
        if finding.unnecessary:
            diagnostic["tags"] = [UNNECESSARY]
        diagnostics.append(diagnostic)
    return diagnostics


def ignored_lines(root: Node, text: bytes) -> dict[int, set[str]]:
    """Maps the lines silenced by `mal-lint-ignore` comments to their rules (empty means all)."""
    ignored: dict[int, set[str]] = {}
    for comment in (node for node in walk(root) if node.type == "comment"):
        match = IGNORE_COMMENT.search(comment.text.decode())
        if match is None:
            continue
        rules = set(re.split(r"[\s,]+", match.group(1).strip())) - {""}
        line_start = text.rfind(b"\n", 0, comment.start_byte) + 1
        trailing = text[line_start : comment.start_byte].strip() != b""
        row = comment.start_point.row if trailing else comment.end_point.row + 1
        previous = ignored.get(row)
        ignored[row] = set() if previous == set() or not rules else (previous or set()) | rules
    return ignored


def is_ignored(ignored: dict[int, set[str]], finding: Finding) -> bool:
    rules = ignored.get(finding.node.start_point.row)
    return rules is not None and (not rules or finding.rule in rules)


def name_of(node: Node, field: str = "id") -> Node | None:
    return node.child_by_field_name(field)


def naming(root: Node) -> Iterator[Finding]:
    """Types are PascalCase, everything that is referred to from a step is camelCase."""
    checks = [
        ("category_declaration", "id", "category", PASCAL_CASE, "PascalCase"),
        ("asset_declaration", "id", "asset", PASCAL_CASE, "PascalCase"),
        ("attack_step", "id", "attack step", CAMEL_CASE, "camelCase"),
        ("asset_variable", "id", "variable", CAMEL_CASE, "camelCase"),
        ("association", "left_field_id", "field", CAMEL_CASE, "camelCase"),
        ("association", "right_field_id", "field", CAMEL_CASE, "camelCase"),
    ]
    for node in walk(root):
        for node_type, field, kind, pattern, style in checks:
            identifier = name_of(node, field) if node.type == node_type else None
            if identifier is not None and not pattern.fullmatch(identifier.text.decode()):
                yield Finding(
                    "naming",
                    identifier,
                    f"The {kind} name '{identifier.text.decode()}' should be {style}",
                )


def unused_variables(root: Node, storage: dict) -> Iterator[Finding]:
    """A variable counts as used when any loaded file calls a variable with that name."""
    declared = [node for node in walk(root) if node.type == "asset_variable"]
    if not declared:
        return
    used = {
        node.children[0].text.decode()
        for document in storage.values()
        for node in walk(document.tree.root_node)
        if node.type == "asset_variable_substitution" and node.children
    }
    for variable in declared:
        identifier = name_of(variable)
        if identifier is not None and identifier.text.decode() not in used:
            yield Finding(
                "unused-variable",
                identifier,
                f"The variable '{identifier.text.decode()}' is never used",
                unnecessary=True,
            )


def duplicate_variables(root: Node) -> Iterator[Finding]:
    """Duplicate steps and assets are reported as errors by `ts.semantic`."""
    for asset in (node for node in walk(root) if node.type == "asset_declaration"):
        asset_name = name_of(asset)
        seen: set[str] = set()
        for variable in (node for node in walk(asset) if node.type == "asset_variable"):
            identifier = name_of(variable)
            if identifier is None:
                continue
            name = identifier.text.decode()
            if name in seen:
                where = asset_name.text.decode() if asset_name else "this asset"
                yield Finding(
                    "duplicate-definition",
                    identifier,
                    f"The variable '{name}' is already defined in '{where}'",
                )
            seen.add(name)


def extends_cycles(root: Node, storage: dict) -> Iterator[Finding]:
    parents: dict[str, str] = {}
    for document in storage.values():
        for asset in (n for n in walk(document.tree.root_node) if n.type == "asset_declaration"):
            identifier = name_of(asset)
            extends = [c for c in asset.children_by_field_name("extends") if c.type == "identifier"]
            if identifier is not None and extends:
                parents.setdefault(identifier.text.decode(), extends[0].text.decode())

    for asset in (node for node in walk(root) if node.type == "asset_declaration"):
        identifier = name_of(asset)
        if identifier is None:
            continue
        name = identifier.text.decode()
        chain, seen = [name], {name}
        while chain[-1] in parents:
            chain.append(parents[chain[-1]])
            if chain[-1] == name:
                yield Finding(
                    "duplicate-definition",
                    identifier,
                    f"The asset '{name}' extends itself: {' -> '.join(chain)}",
                )
                break
            if chain[-1] in seen:
                break
            seen.add(chain[-1])


def step_rules(root: Node) -> Iterator[Finding]:
    for step in (node for node in walk(root) if node.type == "attack_step"):
        step_type = next((c.text.decode() for c in step.children if c.type == "step_type"), "")
        identifier = name_of(step)
        if identifier is None:
            continue
        name = identifier.text.decode()
        children = {c.type for c in step.children}
        if step_type in ("E", "!E") and "preconditions" not in children:
            yield Finding(
                "exist-without-precondition",
                identifier,
                f"The '{step_type}' step '{name}' has no '<-' to say what must (not) exist",
            )
        if step_type == "#" and "reaching" not in children:
            yield Finding(
                "defense-reaches-nothing",
                identifier,
                f"The defense '{name}' has no '->' or '+>', so it protects nothing",
            )


def load_with_includes(path: Path) -> tuple[Document, dict, dict]:
    """
    Parses a file, everything it includes, and the files that include it, like the language server
    does. Those are searched for in the directory of the `.mal.toml`, or else next to the file.
    Returns the document, the storage and the syntax errors.
    """
    source = path.read_bytes()
    uri = str(path.resolve())
    document = Document(PARSER.parse(source), source, uri)
    storage = {uri: document}
    syntax_errors: dict[str, list] = {}
    query_for_error_nodes(document.tree, source, uri, syntax_errors)
    captures = run_query(document.tree.root_node, INCLUDED_FILES_QUERY)
    if captures:
        recursive_parsing(
            str(path.resolve().parent), captures["file_name"], storage, uri, syntax_errors
        )
    config = find_config(path)
    roots = [str(config.parent)] if config else [str(path.resolve().parent)]
    load_including_files(uri, roots, storage, syntax_errors)
    return document, storage, syntax_errors


def main(argv: list[str]) -> int:
    """`malls lint FILE...`: prints every problem, exits 1 if there are warnings or errors."""
    failed = False
    for arg in argv:
        path = Path(arg)
        try:
            document, storage, syntax_errors = load_with_includes(path)
            config = load_config(path).lint
        except (OSError, ConfigError) as error:
            print(f"{path}: {error}", file=sys.stderr)
            failed = True
            continue
        diagnostics = [
            *syntax_errors.get(document.uri, []),
            *check_document(document, storage),
            *lint_document(document, storage, config),
        ]
        names = {number: name for name, number in SEVERITIES.items()}
        for diagnostic in sorted(diagnostics, key=lambda d: tuple(d["range"]["start"].values())):
            start = diagnostic["range"]["start"]
            severity = diagnostic.get("severity", 1)
            code = f" [{diagnostic['code']}]" if "code" in diagnostic else ""
            print(
                f"{path}:{start['line'] + 1}:{start['character'] + 1}: "
                f"{names.get(severity, 'error')}{code} {diagnostic['message']}"
            )
            failed = failed or severity <= SEVERITIES["warning"]
    return 1 if failed else 0
