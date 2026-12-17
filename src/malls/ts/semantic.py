"""
Semantic analysis of MAL files: a model of the assets, steps, fields and variables
known across all loaded files, used to report unknown symbols (with did-you-mean
suggestions) and to offer context-aware completion.
"""

import difflib
import os
import re
from dataclasses import dataclass, field

from tree_sitter import Node

from ..lsp.enums import DiagnosticSeverity
from .utils import tree_sitter_to_lsp_position

MAX_VARIABLE_DEPTH = 10


@dataclass
class AssetInfo:
    name: str
    node: Node
    uri: str
    parent: str | None = None
    steps: dict[str, Node] = field(default_factory=dict)
    variables: dict[str, Node] = field(default_factory=dict)
    # field name -> name of the asset reached through it
    fields: dict[str, str] = field(default_factory=dict)


@dataclass
class Member:
    name: str
    kind: str  # "step" | "field" | "variable"
    owner: str  # asset that declares it
    detail: str = ""


class Model:
    def __init__(self, storage: dict):
        self.assets: dict[str, AssetInfo] = {}
        self.duplicate_assets: list[tuple[Node, str, str]] = []  # (id node, uri, name)
        for uri, document in storage.items():
            self._collect_assets(uri, document.tree.root_node)
        for uri, document in storage.items():
            self._collect_fields(document.tree.root_node)

    def _collect_assets(self, uri: str, root: Node) -> None:
        for declaration in _descendants(root, "asset_declaration"):
            id_node = declaration.child_by_field_name("id")
            if id_node is None:
                continue
            name = id_node.text.decode()
            if name in self.assets:
                self.duplicate_assets.append((id_node, uri, name))
                continue
            info = AssetInfo(name, declaration, uri)
            parents = [
                c for c in declaration.children_by_field_name("extends") if c.type == "identifier"
            ]
            if parents:
                info.parent = parents[0].text.decode()
            body = declaration.child_by_field_name("body")
            for child in body.children if body else []:
                if child.type == "attack_step":
                    step_id = child.child_by_field_name("id")
                    if step_id is not None:
                        info.steps.setdefault(step_id.text.decode(), child)
                elif child.type == "asset_variable":
                    variable_id = child.child_by_field_name("id")
                    if variable_id is not None:
                        info.variables.setdefault(variable_id.text.decode(), child)
            self.assets[name] = info

    def _collect_fields(self, root: Node) -> None:
        for association in _descendants(root, "association"):
            ids = {
                key: association.child_by_field_name(key)
                for key in ("left_id", "left_field_id", "right_id", "right_field_id")
            }
            if any(node is None for node in ids.values()):
                continue
            left, right = ids["left_id"].text.decode(), ids["right_id"].text.decode()
            if left in self.assets:
                self.assets[left].fields.setdefault(ids["right_field_id"].text.decode(), right)
            if right in self.assets:
                self.assets[right].fields.setdefault(ids["left_field_id"].text.decode(), left)

    def lineage(self, name: str) -> list[AssetInfo]:
        """The asset followed by its ancestors."""
        chain, seen = [], set()
        while name in self.assets and name not in seen:
            seen.add(name)
            chain.append(self.assets[name])
            name = self.assets[name].parent
        return chain

    def members(self, assets: set[str]) -> dict[str, Member]:
        found: dict[str, Member] = {}
        for asset in sorted(assets):
            for info in self.lineage(asset):
                for name in info.fields:
                    found.setdefault(
                        name, Member(name, "field", info.name, f"-> {info.fields[name]}")
                    )
                for name in info.steps:
                    found.setdefault(name, Member(name, "step", info.name))
                for name in info.variables:
                    found.setdefault(name, Member(name, "variable", info.name))
        return found

    def find_variable(self, asset: str, name: str) -> tuple[AssetInfo, Node] | None:
        for info in self.lineage(asset):
            if name in info.variables:
                return info, info.variables[name]
        return None

    def step(self, assets: set[str], name: str, type_id: str | None = None) -> set[str] | None:
        """
        Assets reached by following `name` from any of `assets`; None if no asset knows `name`.
        Attack steps and variables of unknown result are reported as an empty set.
        """
        reached: set[str] = set()
        known = False
        for asset in assets:
            for info in self.lineage(asset):
                if name in info.fields:
                    reached.add(info.fields[name])
                    known = True
                    break
                if name in info.steps:
                    known = True
                    break
                if name in info.variables:
                    known = True
                    break
        if type_id and reached:
            return {type_id}
        return reached if known else None


def _descendants(node: Node, type_name: str):
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == type_name:
            yield current
        stack.extend(reversed(current.children))


def suggestions(name: str, candidates) -> list[str]:
    return difflib.get_close_matches(name, list(candidates), n=3, cutoff=0.6)


def _diagnostic(node: Node, text: bytes, message: str, candidates=(), name: str = "") -> dict:
    start = tree_sitter_to_lsp_position(text, node.start_point)
    end = tree_sitter_to_lsp_position(text, node.end_point)
    close = suggestions(name, candidates) if name else []
    if close:
        message += f". Did you mean {' or '.join(repr(c) for c in close)}?"
    return {
        "range": {
            "start": {"line": start.line, "character": start.character},
            "end": {"line": end.line, "character": end.character},
        },
        "severity": DiagnosticSeverity.Error,
        "source": "mal-ls",
        "message": message,
        "data": {"suggestions": close},
    }


class _Checker:
    def __init__(self, model: Model, document, storage: dict):
        self.model = model
        self.text = document.text
        self.uri = document.uri
        self.storage = storage
        self.diagnostics: list[dict] = []

    def report(self, node: Node, message: str, candidates=(), name: str = "") -> None:
        self.diagnostics.append(_diagnostic(node, self.text, message, candidates, name))

    def asset_name(self, node: Node | None) -> None:
        if node is None:
            return
        name = node.text.decode()
        if name not in self.model.assets:
            self.report(node, f"Unknown asset '{name}'", self.model.assets, name)

    def evaluate(self, node: Node, context: set[str], depth: int = 0) -> set[str] | None:
        """
        Follows an expression from `context`, reporting unknown names.
        Returns the reached assets, or None when that cannot be determined.
        """
        if node is None or depth > MAX_VARIABLE_DEPTH:
            return None
        match node.type:
            case "asset_expr":
                inner = [c for c in node.children if c.is_named]
                return self.evaluate(inner[0], context, depth) if inner else None
            case "identifier":
                return self.lookup(node, context)
            case "asset_variable_substitution":
                return self.lookup(
                    node.child_by_field_name("id"), context, variable=True, depth=depth
                )
            case "asset_expr_type":
                reached = self.evaluate(node.child_by_field_name("expression"), context, depth)
                type_node = node.child_by_field_name("type_id")
                self.asset_name(type_node)
                if type_node is not None and type_node.text.decode() in self.model.assets:
                    return {type_node.text.decode()}
                return reached
            case "asset_expr_binop":
                return self.evaluate_binop(node, context, depth)
        return None

    def evaluate_binop(self, node: Node, context: set[str], depth: int) -> set[str] | None:
        operator = node.child_by_field_name("operator").text.decode()
        left = self.evaluate(node.child_by_field_name("left"), context, depth)
        if operator == ".":
            # the right side is followed from what the left side reached
            return (
                None
                if left is None
                else self.evaluate(node.child_by_field_name("right"), left, depth)
            )
        right = self.evaluate(node.child_by_field_name("right"), context, depth)
        if left is None or right is None:
            return None
        match operator:
            case "\\/":
                return left | right
            case "/\\":
                return left & right
        return left

    def lookup(
        self, id_node: Node | None, context: set[str], variable: bool = False, depth: int = 0
    ):
        if id_node is None:
            return None
        name = id_node.text.decode()
        if not context:
            return None
        reached = self.model.step(context, name)
        if reached is None:
            members = self.model.members(context)
            kinds = ("variable",) if variable else ("field", "step", "variable")
            candidates = [n for n, m in members.items() if m.kind in kinds]
            self.report(
                id_node,
                f"Unknown {'variable' if variable else 'field or attack step'} "
                f"'{name}' on {_names(context)}",
                candidates,
                name,
            )
            return None
        # variables evaluate to their expression
        for asset in context:
            found = self.model.find_variable(asset, name)
            if found:
                value = found[1].child_by_field_name("value")
                return self.evaluate_variable(value, asset, depth + 1)
        return reached

    def evaluate_variable(self, value: Node, asset: str, depth: int):
        # errors inside the variable are reported where the variable is defined
        saved = self.diagnostics
        self.diagnostics = []
        try:
            return self.evaluate(value, {asset}, depth)
        finally:
            self.diagnostics = saved


def _names(assets: set[str]) -> str:
    return " / ".join(sorted(assets))


def check_document(document, storage: dict) -> list[dict]:
    """All semantic diagnostics for a document, checked against every loaded file."""
    if document.tree.root_node.has_error:
        return []

    model = Model(storage)
    checker = _Checker(model, document, storage)
    root = document.tree.root_node

    _check_includes(checker, root, document.uri)

    for node, uri, name in model.duplicate_assets:
        if uri == document.uri:
            other = os.path.basename(model.assets[name].uri)
            checker.report(node, f"Asset '{name}' is already defined in {other}")

    for declaration in _descendants(root, "asset_declaration"):
        _check_asset(checker, declaration)

    for association in _descendants(root, "association"):
        checker.asset_name(association.child_by_field_name("left_id"))
        checker.asset_name(association.child_by_field_name("right_id"))

    return checker.diagnostics


def _check_includes(checker: _Checker, root: Node, uri: str) -> None:
    for include in _descendants(root, "include_declaration"):
        file_node = include.child_by_field_name("file")
        if file_node is None:
            continue
        file_name = file_node.text.decode().strip('"')
        if not os.path.exists(os.path.normpath(os.path.join(os.path.dirname(uri), file_name))):
            checker.report(file_node, f"Cannot find included file '{file_name}'")


def _check_asset(checker: _Checker, declaration: Node) -> None:
    id_node = declaration.child_by_field_name("id")
    name = id_node.text.decode() if id_node else ""
    for parent in declaration.children_by_field_name("extends"):
        if parent.type == "identifier":
            checker.asset_name(parent)

    body = declaration.child_by_field_name("body")
    context = {name} if name in checker.model.assets else set()
    seen: set[str] = set()
    for child in body.children if body else []:
        if child.type == "attack_step":
            step_id = child.child_by_field_name("id")
            if step_id is not None:
                step_name = step_id.text.decode()
                if step_name in seen:
                    checker.report(
                        step_id, f"Attack step '{step_name}' is already defined in '{name}'"
                    )
                seen.add(step_name)
            for expression in _step_expressions(child):
                checker.evaluate(expression, context)
        elif child.type == "asset_variable":
            checker.evaluate(child.child_by_field_name("value"), context)


def _step_expressions(step: Node):
    for preconditions in step.children_by_field_name("preconditions"):
        yield from preconditions.children_by_field_name("condition")
    for reaching in step.children_by_field_name("reaches"):
        yield from reaching.children_by_field_name("reaches")


# LSP CompletionItemKind values
KIND_FIELD, KIND_FUNCTION, KIND_VARIABLE, KIND_CLASS = 5, 3, 6, 7

_SEGMENT = r"[A-Za-z_]\w*(?:\(\))?(?:\[[A-Za-z_]\w*\])?"
_CHAIN_AT_END = re.compile(rf"((?:{_SEGMENT}\s*\.\s*)*)([A-Za-z_]\w*)?$")
_SEGMENT_PARTS = re.compile(r"([A-Za-z_]\w*)(\(\))?(?:\[([A-Za-z_]\w*)\])?")
_EXPRESSION_START = re.compile(r"(->|\+>|<-|,|\(|\\/|/\\|-)\s*$")
_EXTENDS = re.compile(r"\bextends\s+\w*$")
_ASSOCIATION_RIGHT_ASSET = re.compile(
    r"^\s*\w+\s+\[\w+\]\s+\S+\s+<--\s+\w+\s+-->\s+\S+\s+\[\w+\]\s+\w*$"
)
_ASSOCIATION_LEFT_ASSET = re.compile(r"^\s*\w*$")


def _member_items(model: Model, members: dict[str, Member], current: str) -> list[dict]:
    items = []
    for member in members.values():
        label = member.name + ("()" if member.kind == "variable" else "")
        kind = {"field": KIND_FIELD, "step": KIND_FUNCTION, "variable": KIND_VARIABLE}[member.kind]
        items.append(
            {
                "label": label,
                "kind": kind,
                "detail": f"{member.kind} of {member.owner}"
                + (f" {member.detail}" if member.detail else ""),
                # members of the current asset first, then inherited ones
                "sortText": ("0" if member.owner == current else "1") + member.name,
            }
        )
    return items


def _asset_items(model: Model) -> list[dict]:
    return [
        {"label": name, "kind": KIND_CLASS, "detail": f"asset in {os.path.basename(info.uri)}"}
        for name, info in sorted(model.assets.items())
    ]


def _enclosing(node: Node | None, *types: str) -> Node | None:
    while node is not None and node.type not in types:
        node = node.parent
    return node


def complete_in_context(document, point, line_prefix: str, storage: dict) -> list[dict] | None:
    """
    Context-aware completion items, or None when the context is not recognised
    (the caller then falls back to the generic symbol list).
    """
    model = Model(storage)

    if _EXTENDS.search(line_prefix) or _ASSOCIATION_RIGHT_ASSET.match(line_prefix):
        return _asset_items(model)

    node = document.tree.root_node.descendant_for_point_range(point, point)
    if _enclosing(
        node, "associations_declaration", "association"
    ) and _ASSOCIATION_LEFT_ASSET.match(line_prefix):
        return _asset_items(model)

    asset = _enclosing(node, "asset_declaration")
    if asset is None:
        return None
    id_node = asset.child_by_field_name("id")
    current = id_node.text.decode() if id_node else ""
    if current not in model.assets:
        return None

    chain_match = _CHAIN_AT_END.search(line_prefix)
    before, chain = line_prefix[: chain_match.start()], chain_match.group(1)
    if not (
        _EXPRESSION_START.search(before)
        or (not before.strip() and _continues_expression(document.text, point))
    ):
        return None

    context = {current}
    for segment in re.findall(_SEGMENT, chain):
        name, call, type_id = _SEGMENT_PARTS.match(segment).groups()
        reached = model.step(context, name, type_id)
        if not reached:
            variable = next(
                (model.find_variable(a, name) for a in context if model.find_variable(a, name)),
                None,
            )
            reached = _variable_assets(model, variable, context) if variable else None
        if not reached:
            return []
        context = reached
    return _member_items(model, model.members(context), current)


def _variable_assets(model: Model, variable, context: set[str]) -> set[str] | None:
    info, node = variable
    dummy = _Checker(model, _NoDocument, {})
    return dummy.evaluate(node.child_by_field_name("value"), set(context))


class _NoDocument:
    text = b""
    uri = ""


def _continues_expression(text: bytes, point) -> bool:
    """A line with only an expression continues a previous line ending in `,` or an arrow."""
    lines = text.decode(errors="replace").split("\n")
    for line in reversed(lines[: point.row]):
        stripped = line.split("//")[0].rstrip()
        if stripped.strip():
            return stripped.endswith((",", "->", "+>", "<-"))
    return False
