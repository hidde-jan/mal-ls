import logging
import os
from pathlib import Path

import tree_sitter_mal as ts_mal
from pylsp_jsonrpc.endpoint import Endpoint
from tree_sitter import Language, Node, Parser, Point
from uritools import urisplit

from ..ts.semantic import complete_in_context
from ..ts.utils import (
    INCLUDED_FILES_QUERY,
    find_comments_function,
    find_documented_node,
    find_symbols_in_current_scope,
    lsp_to_tree_sitter_position,
    query_for_error_nodes,
    run_query,
    tree_sitter_to_lsp_position,
)
from .builtin_docs import tag_hover, ttc_hover
from .classes import Document
from .models import Position

MAL_LANGUAGE = Language(ts_mal.language())
PARSER = Parser(MAL_LANGUAGE)

log = logging.getLogger(__name__)


def uri_to_path(uri: str) -> Path:
    """
    Auxiliary method to convert file:// URI back to filesystem path
    """

    scheme, authority, path_component, query, fragment = urisplit(uri)

    if os.name == "nt":  # handle Windows
        path_component = path_component[1:]
    return path_component


def recursive_parsing(
    uri_prec: str, captures: list, storage: dict, cur_file: str, diagnostics_storage: list
) -> None:
    """
    Auxiliary method to parse included files recursively
    """

    while captures:
        # build file path
        file_name = os.path.normpath(
            os.path.join(uri_prec, captures.pop(0).text.decode().strip('"'))
        )

        # if the file has already been processed, ignore it
        # (this can happen if file A was opened with a didOpen notification
        # and then file B which extends file A is also opened. By logical order,
        # A was parsed already, so we do not need to do it, since it hasn't changed)

        if file_name in storage:
            continue
        if not Path(file_name).exists():
            continue  # file has not been created yet, so we just ignore it

        # otherwise, parse it
        with open(file_name, "rb") as file:
            source = file.read()

        tree = PARSER.parse(source)

        # save parsed file
        storage[file_name] = Document(tree, source, file_name)

        # find all possible errors
        query_for_error_nodes(tree, source, file_name, diagnostics_storage)

        # save as included file
        storage[cur_file].included_files.append(storage[file_name])

    for included_file_document in storage[cur_file].included_files:
        # check if there are other includes to process
        included_file_uri = included_file_document.uri
        included_file_node = included_file_document.tree.root_node
        new_captures = run_query(included_file_node, INCLUDED_FILES_QUERY)
        if new_captures:
            # includes are relative to the file that contains them
            recursive_parsing(
                os.path.dirname(included_file_uri),
                new_captures["file_name"],
                storage,
                included_file_uri,
                diagnostics_storage,
            )

    return storage


def _included_paths(source: bytes, directory: str) -> list[str]:
    captures = run_query(PARSER.parse(source).root_node, INCLUDED_FILES_QUERY)
    if not captures:
        return []
    return [
        os.path.normpath(os.path.join(directory, node.text.decode().strip('"')))
        for node in captures["file_name"]
    ]


def load_including_files(
    doc_path: str, workspace_roots: list[str], storage: dict, diagnostics_storage: dict
) -> None:
    """
    Files are only known to the server if they were opened or included by an opened file.
    A file such as `assets.mal` is usually included by a main file that is never opened, so
    the other files that main file includes (e.g. the associations) would be invisible.
    This finds the `.mal` files in the workspace that (transitively) include `doc_path`
    and parses them, together with everything they include.
    """

    roots = workspace_roots or [os.path.dirname(doc_path)]

    included_by: dict[str, set[str]] = {}
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "node_modules"]
            for filename in filenames:
                if not filename.endswith(".mal"):
                    continue
                path = os.path.normpath(os.path.join(dirpath, filename))
                try:
                    with open(path, "rb") as file:
                        source = file.read()
                except OSError:
                    continue
                for included in _included_paths(source, dirpath):
                    included_by.setdefault(included, set()).add(path)

    # walk up the include graph from the opened file
    ancestors: set[str] = set()
    pending = [doc_path]
    while pending:
        for includer in included_by.get(pending.pop(), ()):
            if includer not in ancestors:
                ancestors.add(includer)
                pending.append(includer)

    for ancestor in sorted(ancestors):
        if ancestor in storage:
            continue
        with open(ancestor, "rb") as file:
            source = file.read()
        tree = PARSER.parse(source)
        storage[ancestor] = Document(tree, source, ancestor)
        recursive_parsing(
            os.path.dirname(ancestor),
            [*(run_query(tree.root_node, INCLUDED_FILES_QUERY) or {}).get("file_name", [])],
            storage,
            ancestor,
            diagnostics_storage,
        )


def path_to_uri(filepath: str) -> str:
    """
    Converts a native filesystem path to a file:// URI.
    """
    path_obj = Path(filepath)

    absolute_path_obj = path_obj.resolve()

    return absolute_path_obj.as_uri()


def send_diagnostics(diagnostics: list, file_uri: str, endpoint: Endpoint) -> None:
    """
    Helper function to gather all diagnostics for the current file and notify the client
    """
    publish_diagnostics_dict = {
        "uri": path_to_uri(file_uri),
        "diagnostics": diagnostics,
    }

    endpoint.notify("textDocument/publishDiagnostics", publish_diagnostics_dict)

    return


def get_completion_list(doc: Document, pos: Position, storage: dict | None = None) -> list:
    # convert LSP position to TS point
    point = lsp_to_tree_sitter_position(doc.text, pos)

    # prefer suggestions that fit the context (fields after a `.`, assets in `extends`, ...)
    if storage is not None:
        line = doc.text.split(b"\n")[pos.line].decode(errors="replace")
        contextual = complete_in_context(doc, point, line[: pos.character], storage)
        if contextual is not None:
            return contextual

    # get completion items
    user_symbols, keywords = find_symbols_in_current_scope(doc.tree.walk(), point)

    # TODO include more relevant information
    # https://microsoft.github.io/language-server-protocol/specifications/lsp/3.17/specification/#completionItem

    completion_list = [{"label": symbol} for symbol in user_symbols.keys()] + [
        {"label": keyword} for keyword in keywords
    ]

    return completion_list


def build_markdown_meta_comments(meta_comments: list[Node]) -> str:
    entries = []
    for meta_comment in meta_comments:
        meta_id = meta_comment.child_by_field_name("id").text.decode()
        meta_info = meta_comment.child_by_field_name("info").text.decode()
        meta_info = meta_info.removeprefix('"').removesuffix('"').replace('\\"', '"')
        entries.append(f"**{meta_id}**: {meta_info}")
    return "\n\n".join(entries)


def sanitize_comment(comment: str) -> list[str]:
    """Strips the comment delimiters and returns the text lines."""
    lines = []
    for line in comment.strip().removeprefix("/*").removesuffix("*/").splitlines():
        line = line.strip().removeprefix("//").removeprefix("*").strip()
        if line:
            lines.append(line)
    return lines


def build_markdown_comments(comments: list[Node]) -> str:
    lines = []
    for comment in comments:
        lines.extend(sanitize_comment(comment.text.decode()))
    # two trailing spaces make markdown keep the line breaks
    return "  \n".join(lines)


def build_markdown_signature(node: Node) -> str:
    """Code blocks with where the declaration lives and its declaration line."""
    text = node.text.decode()
    if node.type == "association":
        # leave out the meta information that can follow the association
        right_id = node.child_by_field_name("right_id")
        declaration = " ".join(text[: right_id.end_byte - node.start_byte].split())
    elif node.type in ("asset_declaration", "category_declaration"):
        # the header up to the meta information or body, on a single line
        meta_ids = {meta.id for meta in node.children_by_field_name("meta")}
        header = []
        for child in node.children:
            if child.id in meta_ids or child.type == "{":
                break
            if child.type != "comment":
                header.append(child.text.decode())
        declaration = " ".join(header)
    else:
        declaration = text.splitlines()[0].strip().removesuffix("{").strip()

    parents = []
    parent = node.parent
    while parent is not None:
        if parent.type in ("asset_declaration", "category_declaration"):
            parents.append(parent.child_by_field_name("id").text.decode())
        parent = parent.parent

    blocks = []
    if parents:
        blocks.append(f"```mal\n{'.'.join(reversed(parents))}\n```")
    blocks.append(f"```mal\n{declaration}\n```")
    return "\n".join(blocks)


def builtin_hover(node: Node) -> str | None:
    """Hover for `@tags` and TTC names, which are not declared anywhere."""
    parent = node.parent
    if parent is None:
        return None
    name = node.text.decode()
    is_tag = parent.type == "attack_step" and any(
        tag.id == node.id for tag in parent.children_by_field_name("tag")
    )
    if is_tag:
        return tag_hover(name)
    if parent.type == "ttc" or (
        parent.type == "ttc_distribution" and parent.child_by_field_name("id") == node
    ):
        return ttc_hover(name)
    return None


def get_document_links(doc: Document) -> list[dict]:
    """Links for the file names in `include` declarations that point to existing files."""
    captures = run_query(doc.tree.root_node, INCLUDED_FILES_QUERY)
    links = []
    for string in captures.get("file_name", []):
        target = os.path.normpath(
            os.path.join(os.path.dirname(doc.uri), string.text.decode().strip('"'))
        )
        if not Path(target).is_file():
            continue
        # leave out the quotes so only the file name is underlined
        start = Point(string.start_point.row, string.start_point.column + 1)
        end = Point(string.end_point.row, string.end_point.column - 1)
        links.append(
            {
                "range": {
                    "start": tree_sitter_to_lsp_position(doc.text, start).model_dump(),
                    "end": tree_sitter_to_lsp_position(doc.text, end).model_dump(),
                },
                "target": path_to_uri(target),
            }
        )
    return links


def get_hover_info(doc: Document, pos: Position, storage: dict) -> str:
    # convert LSP position to TS point
    point = lsp_to_tree_sitter_position(doc.text, pos)

    # get the symbol in that position
    cursor = doc.tree.walk()
    while cursor.goto_first_child_for_point(point) is not None:
        continue

    node = cursor.node
    if node.type != "identifier":
        return ""  # we can only find comments for identifiers

    if (builtin := builtin_hover(node)) is not None:
        return builtin

    documented_node, documented_uri = find_documented_node(node, node.text, doc.uri, storage)
    if documented_node is None:
        return ""

    # comments are attached to the line of the name, which is not always the first line
    anchor = documented_node.child_by_field_name("id") or documented_node
    comments = find_comments_function(anchor, anchor.text, documented_uri, storage)
    meta_comments = documented_node.children_by_field_name("meta")

    # the description first, then the meta entries
    documentation = "\n\n".join(
        section
        for section in (
            build_markdown_comments(comments),
            build_markdown_meta_comments(meta_comments),
        )
        if section
    )

    signature = build_markdown_signature(documented_node)
    return f"{signature}\n\n---\n\n{documentation}" if documentation else signature
