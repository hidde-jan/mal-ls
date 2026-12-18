"""
Formatter for MAL files.

The formatter walks the tree-sitter tree and prints it again with a fixed layout.
Before returning, it checks that the output has the same tokens and comments as the
input, so formatting can never change the meaning of a file.
"""

import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

from tree_sitter import Node

from .lsp.utils import PARSER

CONFIG_NAME = ".mal-format.toml"
INDENT = "  "
SET_OPERATORS = {"\\/", "/\\", "-"}
TTC_OPERATORS = {"+", "-", "*", "/", "^"}
UNIT_TYPES = {
    "define_declaration",
    "include_declaration",
    "category_declaration",
    "associations_declaration",
    "asset_declaration",
    "asset_variable",
    "attack_step",
    "association",
}


class FormatError(Exception):
    """The file cannot be formatted, for instance because it has syntax errors."""


@dataclass(frozen=True)
class FormatConfig:
    # Pads the columns of an `associations` block so they line up
    align_associations: bool = False


def load_config(file: Path) -> FormatConfig:
    """Reads the `.mal-format.toml` closest to `file`, searching upwards from its directory."""
    for directory in file.resolve().parents:
        path = directory / CONFIG_NAME
        if not path.is_file():
            continue
        try:
            values = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
            raise FormatError(f"cannot read {path}: {error}") from error
        known = {"align-associations": bool}
        for key, value in values.items():
            if key not in known:
                raise FormatError(f"{path}: unknown option '{key}'")
            if not isinstance(value, known[key]):
                raise FormatError(f"{path}: '{key}' must be {known[key].__name__}")
        return FormatConfig(align_associations=values.get("align-associations", False))
    return FormatConfig()


def format_source(source: bytes, config: FormatConfig = FormatConfig()) -> str:
    """Returns the formatted source, or raises `FormatError` if it cannot be formatted safely."""
    tree = PARSER.parse(source)
    if tree.root_node.has_error:
        raise FormatError("the file has syntax errors")

    printer = Printer(source, config)
    formatted = printer.format(tree.root_node)

    reparsed = PARSER.parse(formatted.encode())
    if reparsed.root_node.has_error or tokens(tree.root_node) != tokens(reparsed.root_node):
        raise FormatError("formatting would change the contents of the file")
    return formatted


def tokens(root: Node) -> list[tuple[str, str]]:
    """The leaves of a tree, with whitespace in comments ignored."""
    result = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "comment" or not node.children:
            text = node.text.decode()
            result.append((node.type, " ".join(text.split()) if node.type == "comment" else text))
        else:
            stack.extend(reversed(node.children))
    return result


def join_tokens(node: Node, spaced: set[str]) -> str:
    """Joins the leaves of an expression: `spaced` operators get spaces, commas a space after."""
    out = ""
    stack = [node]
    leaves = []
    while stack:
        current = stack.pop()
        if current.children:
            stack.extend(reversed(current.children))
        else:
            leaves.append(current.text.decode())
    for leaf in leaves:
        if leaf in spaced:
            out += f" {leaf} "
        elif leaf == ",":
            out += ", "
        else:
            out += leaf
    return out


class Printer:
    def __init__(self, source: bytes, config: FormatConfig):
        self.source = source
        self.config = config
        self.lines: list[str] = []
        # row of the last source node that was printed, to keep a blank line between nodes
        self.last_row = -1
        self.comment_count = 0
        self.aligned: dict[int, list[str]] = {}
        self.widths: list[int] = []

    def format(self, root: Node) -> str:
        total = sum(1 for kind, _ in tokens(root) if kind == "comment")
        children = [
            inner
            for child in root.children
            for inner in (child.children if child.type == "declaration" else [child])
        ]
        self.sequence(children, 0, self.top_level_blank)
        if self.comment_count != total:
            raise FormatError("a comment is in a place the formatter does not support")
        return "\n".join(self.lines) + "\n" if self.lines else ""

    # ----- layout helpers -----

    def emit(self, depth: int, text: str) -> None:
        self.lines.append(f"{INDENT * depth}{text}" if text else "")

    def source_blank(self, node: Node) -> bool:
        return node.start_point.row - self.last_row > 1

    def is_trailing(self, comment: Node) -> bool:
        line_start = self.source.rfind(b"\n", 0, comment.start_byte) + 1
        return bool(self.source[line_start : comment.start_byte].strip()) and bool(self.lines)

    def emit_comment(self, comment: Node, depth: int) -> None:
        self.comment_count += 1
        text = comment.text.decode()
        if "\n" not in text:
            self.emit(depth, text)
            return
        # re-indent the continuation lines of a block comment
        line_start = self.source.rfind(b"\n", 0, comment.start_byte) + 1
        old_column = comment.start_byte - line_start
        first, *rest = text.split("\n")
        self.emit(depth, first)
        for line in rest:
            removable = len(line) - len(line.lstrip(" "))
            stripped = line[min(old_column, removable) :]
            if stripped.startswith("*") or old_column == 0:
                stripped = stripped if depth == 0 else " " + stripped.lstrip(" ")
            self.lines.append(f"{INDENT * depth}{stripped}" if stripped.strip() else "")

    def attach_trailing(self, comment: Node) -> None:
        self.comment_count += 1
        self.lines[-1] += f"  {comment.text.decode()}"
        self.last_row = comment.end_point.row

    def flush_comments(
        self, pending: list[Node], unit: Node | None, wanted: bool | None, depth: int
    ):
        """Prints the comments before `unit` (or the end of the block), after the blank line."""
        first = pending[0] if pending else unit
        if self.lines and first is not None:
            if wanted is None:
                wanted = self.source_blank(first)
            if wanted and self.lines[-1] != "":
                self.lines.append("")
        for index, comment in enumerate(pending):
            if index > 0 and self.source_blank(comment):
                self.lines.append("")
            self.emit_comment(comment, depth)
            self.last_row = comment.end_point.row
        if pending and unit is not None and self.source_blank(unit):
            self.lines.append("")
        pending.clear()

    def sequence(self, children, depth: int, blank_between):
        """
        Prints the units among `children` (and the comments around them).
        `blank_between(previous, unit)` returns True, False, or None to keep the source's choice.
        """
        previous = None
        pending: list[Node] = []
        for child in children:
            if child.type == "comment":
                if self.is_trailing(child):
                    self.attach_trailing(child)
                else:
                    pending.append(child)
            elif child.type in UNIT_TYPES:
                wanted = blank_between(previous, child)
                self.flush_comments(pending, child, wanted if previous else False, depth)
                self.unit(child, depth)
                previous = child
                self.last_row = child.end_point.row
        if pending:
            self.flush_comments(pending, None, None if previous else False, depth)

    # ----- blank line rules -----

    @staticmethod
    def top_level_blank(previous, unit):
        kinds = {"category_declaration", "associations_declaration"}
        if previous is None:
            return False
        if unit.type in kinds or previous.type in kinds:
            return True
        return None

    @staticmethod
    def category_blank(previous, unit):
        return previous is not None

    @staticmethod
    def asset_blank(previous, unit):
        if previous is None:
            return False
        if unit.type == "attack_step" or previous.type == "attack_step":
            return True
        return None

    @staticmethod
    def association_blank(previous, unit):
        return False if previous is None else None

    # ----- units -----

    def unit(self, node: Node, depth: int) -> None:
        match node.type:
            case "define_declaration":
                value = node.child_by_field_name("value").text.decode()
                self.emit(depth, f"#{node.child_by_field_name('id').text.decode()}: {value}")
            case "include_declaration":
                self.emit(depth, f"include {node.child_by_field_name('file').text.decode()}")
            case "category_declaration" | "asset_declaration":
                self.block_declaration(node, depth)
            case "associations_declaration":
                self.associations(node, depth)
            case "asset_variable":
                name = node.child_by_field_name("id").text.decode()
                value = join_tokens(node.child_by_field_name("value"), SET_OPERATORS)
                self.emit(depth, f"let {name} = {value}")
            case "attack_step":
                self.attack_step(node, depth)
            case "association":
                self.association(node, depth)

    def meta_lines(self, node: Node, depth: int) -> None:
        for meta in node.children_by_field_name("meta"):
            name = meta.child_by_field_name("id").text.decode()
            info = meta.child_by_field_name("info").text.decode()
            self.emit(depth, f"{name} info: {info}")

    def block_declaration(self, node: Node, depth: int) -> None:
        if node.type == "category_declaration":
            header = ["category", node.child_by_field_name("id").text.decode()]
        else:
            header = []
            for child in node.children:
                if child.type in ("meta", "{", "asset_definition"):
                    break
                header.append(child.text.decode())

        if node.children_by_field_name("meta"):
            self.emit(depth, " ".join(header))
            self.meta_lines(node, depth + 1)
            self.emit(depth, "{")
        else:
            self.emit(depth, " ".join(header) + " {")
        self.last_row = node.child_by_field_name("id").end_point.row

        if node.type == "category_declaration":
            children = [c for c in node.children if c.type in ("comment", "asset_declaration")]
            self.sequence(children, depth + 1, self.category_blank)
        else:
            body = node.child_by_field_name("body")
            # comments next to the body are children of the asset instead
            brace = next(c for c in node.children if c.type == "{")
            members = [
                c for c in node.children if c.type == "comment" and c.start_byte > brace.end_byte
            ]
            members += body.children if body is not None else []
            members.sort(key=lambda member: member.start_byte)
            self.sequence(members, depth + 1, self.asset_blank)
        self.emit(depth, "}")

    def attack_step(self, node: Node, depth: int) -> None:
        name = node.child_by_field_name("id")
        header = []
        for child in node.children:
            match child.type:
                case "step_type":
                    header.append(child.text.decode())
                case "identifier":
                    header.append(
                        child.text.decode() if child.id == name.id else f"@{child.text.decode()}"
                    )
                case "cias":
                    header.append("{" + child.text.decode().replace(" ", "") + "}")
                case "ttc":
                    header.append(f"[{join_tokens(child, TTC_OPERATORS)[1:-1]}]")
        self.emit(depth, " ".join(header))

        inner = depth + 1
        for child in node.children:
            match child.type:
                case "meta":
                    self.emit(
                        inner,
                        f"{child.child_by_field_name('id').text.decode()} info: "
                        f"{child.child_by_field_name('info').text.decode()}",
                    )
                case "preconditions" | "reaching":
                    self.arrow_list(child, inner)
                case "comment":
                    self.comment_in_step(child, inner)

    def comment_in_step(self, comment: Node, depth: int) -> None:
        if self.is_trailing(comment):
            self.comment_count += 1
            self.lines[-1] += f"  {comment.text.decode()}"
        else:
            self.emit_comment(comment, depth)

    def arrow_list(self, node: Node, depth: int) -> None:
        operator = node.children[0].text.decode()
        children = [c for c in node.children if c.type in ("asset_expr", "identifier", "comment")]
        expressions = [c for c in children if c.type != "comment"]
        last = len(expressions) - 1
        index = 0
        pending: list[Node] = []
        for child in children:
            if child.type == "comment":
                if self.is_trailing(child):
                    self.comment_count += 1
                    self.lines[-1] += f"  {child.text.decode()}"
                else:
                    pending.append(child)
                continue
            for comment in pending:
                self.emit_comment(comment, depth + 2)
            pending.clear()
            prefix = f"{operator}  " if index == 0 else "    "
            comma = "," if index < last else ""
            self.emit(depth, f"{prefix}{join_tokens(child, SET_OPERATORS)}{comma}")
            index += 1
        for comment in pending:
            self.emit_comment(comment, depth + 2)

    def associations(self, node: Node, depth: int) -> None:
        self.emit(depth, "associations {")
        associations = [c for c in node.children if c.type == "association"]
        rows = [self.association_columns(a) for a in associations]
        widths = [
            max((len(row[i]) for row in rows), default=0) if self.config.align_associations else 0
            for i in range(8)
        ]
        self.aligned = dict(zip((a.id for a in associations), rows, strict=True))
        self.widths = widths
        children = [c for c in node.children if c.type in ("comment", "association")]
        self.sequence(children, depth + 1, self.association_blank)
        self.emit(depth, "}")

    @staticmethod
    def association_columns(node: Node) -> list[str]:
        def text(field: str) -> str:
            return node.child_by_field_name(field).text.decode()

        def mult(field: str) -> str:
            return "".join(
                leaf.text.decode() for leaf in iterate_leaves(node.child_by_field_name(field))
            )

        return [
            text("left_id"),
            f"[{text('left_field_id')}]",
            mult("left_mult"),
            "<--",
            text("id"),
            "-->",
            mult("right_mult"),
            f"[{text('right_field_id')}]",
            text("right_id"),
        ]

    def association(self, node: Node, depth: int) -> None:
        row = self.aligned[node.id]
        padded = [cell.ljust(width) for cell, width in zip(row[:8], self.widths, strict=True)]
        self.emit(depth, " ".join([*padded, row[8]]))
        self.meta_lines(node, depth + 1)


def iterate_leaves(node: Node):
    if not node.children:
        yield node
    for child in node.children:
        yield from iterate_leaves(child)


def main(argv: list[str]) -> int:
    """`malls format [--check] FILE...`: rewrites the files, or only reports with `--check`."""
    check = "--check" in argv
    paths = [Path(arg) for arg in argv if arg != "--check"]
    failed = False
    for path in paths:
        try:
            original = path.read_bytes()
            formatted = format_source(original, load_config(path))
        except FormatError as error:
            print(f"{path}: not formatted, {error}", file=sys.stderr)
            failed = True
            continue
        if formatted.encode() == original:
            continue
        if check:
            print(f"{path}: would be reformatted", file=sys.stderr)
            failed = True
        else:
            path.write_text(formatted)
            print(f"{path}: reformatted")
    return 1 if failed else 0
