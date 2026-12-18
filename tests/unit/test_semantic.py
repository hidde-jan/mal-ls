from tree_sitter import Parser

from malls.lsp.classes import Document
from malls.lsp.models import Position
from malls.lsp.utils import get_completion_list, get_document_links, get_hover_info
from malls.ts.semantic import check_document
from malls.ts.utils import find_symbol_definition, position_to_node

SOURCE = b"""
category Cat {
    abstract asset Base {
        | compromise
    }
    asset Server extends Base {
        let apps = hosted
        | connect
            -> hosted.compromise,
               apps().compromise,
               hosted[Container].compromise
    }
    asset Container extends Base {
        | escape
    }
}
associations {
    Server [owner] * <-- Hosting --> * [hosted] Container
}
"""


def make_storage(parser: Parser, source: bytes, uri: str = "/fake/model.mal") -> dict:
    return {uri: Document(parser.parse(source), source, uri)}


def messages(parser: Parser, source: bytes) -> list[str]:
    storage = make_storage(parser, source)
    return [d["message"] for d in check_document(storage["/fake/model.mal"], storage)]


def test_valid_model_has_no_diagnostics(utf8_mal_parser: Parser):
    assert messages(utf8_mal_parser, SOURCE) == []


def test_unknown_step_suggests_close_match(utf8_mal_parser: Parser):
    result = messages(utf8_mal_parser, SOURCE.replace(b"hosted.compromise", b"hosted.compromize"))
    assert len(result) == 1
    assert "Unknown field or attack step 'compromize'" in result[0]
    assert "Did you mean 'compromise'?" in result[0]


def test_unknown_assets(utf8_mal_parser: Parser):
    source = SOURCE.replace(b"extends Base", b"extends Bas").replace(
        b"* [hosted] Container", b"* [hosted] Contaner"
    )
    result = messages(utf8_mal_parser, source)
    assert any("Unknown asset 'Bas'" in m and "'Base'" in m for m in result)
    assert any("Unknown asset 'Contaner'" in m and "'Container'" in m for m in result)


def test_unknown_include_and_duplicates(utf8_mal_parser: Parser):
    source = b'include "nope.mal"\n' + SOURCE.replace(
        b"| connect", b"| connect\n        | connect"
    ).replace(b"asset Container", b"asset Server {}\n    asset Container")
    result = messages(utf8_mal_parser, source)
    assert any("Cannot find included file 'nope.mal'" in m for m in result)
    assert any("Attack step 'connect' is already defined" in m for m in result)
    assert any("Asset 'Server' is already defined" in m for m in result)


def test_diagnostics_are_skipped_for_documents_with_syntax_errors(utf8_mal_parser: Parser):
    assert messages(utf8_mal_parser, SOURCE.replace(b"-> hosted", b"-> -> hosted")) == []


def complete(parser: Parser, source: bytes, line: int, character: int) -> list[str]:
    storage = make_storage(parser, source)
    document = storage["/fake/model.mal"]
    items = get_completion_list(document, Position(line=line, character=character), storage)
    return [item["label"] for item in items]


def test_completion_after_period_lists_members_of_reached_asset(utf8_mal_parser: Parser):
    source = SOURCE.replace(b"-> hosted.compromise,", b"-> hosted.,")
    line = source.decode().split("\n").index("            -> hosted.,")
    labels = complete(utf8_mal_parser, source, line, len("            -> hosted."))
    assert set(labels) == {"escape", "compromise", "owner"}


def test_completion_of_first_segment_lists_fields_steps_and_variables(utf8_mal_parser: Parser):
    source = SOURCE.replace(b"-> hosted.compromise,", b"-> ,")
    line = source.decode().split("\n").index("            -> ,")
    labels = complete(utf8_mal_parser, source, line, len("            -> "))
    assert {"hosted", "connect", "compromise", "apps()"} <= set(labels)


def test_completion_in_extends_lists_assets(utf8_mal_parser: Parser):
    source = SOURCE.replace(b"asset Server extends Base {", b"asset Server extends \n{")
    line = source.decode().split("\n").index("    asset Server extends ")
    labels = complete(utf8_mal_parser, source, line, len("    asset Server extends "))
    assert set(labels) == {"Base", "Server", "Container"}


def hover_at(parser: Parser, source: bytes, line: int, character: int) -> str:
    storage = make_storage(parser, source)
    document = storage["/fake/model.mal"]
    return get_hover_info(document, Position(line=line, character=character), storage)


def test_hover_on_tags_and_ttc_names(utf8_mal_parser: Parser):
    source = b"""category C {
    asset A {
        | s @hidden @custom [VeryHardAndUncertain]
        | t [Exponential(0.1)]
    }
}
"""
    line = source.decode().split("\n")[2]
    assert "Attack step modifier" in hover_at(utf8_mal_parser, source, 2, line.index("hidden"))
    assert "no built-in meaning" in hover_at(utf8_mal_parser, source, 2, line.index("custom"))
    assert "Exponential(0.01) * Bernoulli(0.5)" in hover_at(
        utf8_mal_parser, source, 2, line.index("VeryHard")
    )
    line = source.decode().split("\n")[3]
    assert "Exponential(lambda)" in hover_at(utf8_mal_parser, source, 3, line.index("Exponential"))


def test_hover_on_field_with_type_selection(utf8_mal_parser: Parser):
    lines = SOURCE.decode().split("\n")
    line = next(i for i, text in enumerate(lines) if "hosted[Container]" in text)
    text = lines[line]
    for symbol in ("hosted", "Container"):
        hover = hover_at(utf8_mal_parser, SOURCE, line, text.index(symbol) + 2)
        assert "asset Container" in hover


def test_include_links_point_to_existing_files(tmp_path, utf8_mal_parser: Parser):
    (tmp_path / "other.mal").write_text("")
    source = b'include "other.mal"\ninclude "missing.mal"\n'
    uri = str(tmp_path / "main.mal")
    document = Document(utf8_mal_parser.parse(source), source, uri)

    links = get_document_links(document)

    assert len(links) == 1
    assert links[0]["target"].endswith("/other.mal")
    assert links[0]["range"]["start"] == {"line": 0, "character": 9}
    assert links[0]["range"]["end"] == {"line": 0, "character": 18}


def test_hover_and_definition_on_right_side_of_set_operation(utf8_mal_parser: Parser):
    source = b"""category C {
    asset A {
        | x
    }
    asset B {
        let both = (first \\/ second)
        | go
            -> both().x
    }
}
associations {
    B [b1] * <-- L1 --> * [first] A
    B [b2] * <-- L2 --> * [second] A
}
"""
    storage = make_storage(utf8_mal_parser, source)
    document = storage["/fake/model.mal"]
    line = source.decode().split("\n")[5]
    for field in ("first", "second"):
        position = Position(line=5, character=line.index(field) + 1)
        assert "asset A" in get_hover_info(document, position, storage)
        node, _, symbol = position_to_node(document.tree, document.text, position)
        definition, _ = find_symbol_definition(node, symbol, "/fake/model.mal", storage)
        assert definition.child_by_field_name("id").text == b"A"


def test_association_signature_collapses_whitespace(utf8_mal_parser: Parser):
    source = b"""category C {
    asset A {
        | x
    }
    asset B {
        | y
            -> owner.x
    }
}
associations {
    B     [owner]      *   <--   Owning   -->   *    [owned]     A
        user info: "B owns A."
}
"""
    storage = make_storage(utf8_mal_parser, source)
    line = source.decode().split("\n")[10]
    position = Position(line=10, character=line.index("owner") + 1)
    hover = get_hover_info(storage["/fake/model.mal"], position, storage)
    assert "B [owner] * <-- Owning --> * [owned] A" in hover
