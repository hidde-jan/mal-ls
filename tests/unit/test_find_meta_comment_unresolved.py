import pytest
from tree_sitter import Parser

from malls.lsp.classes import Document
from malls.lsp.utils import load_including_files
from malls.ts.utils import find_meta_comment_function

# Each source references an asset that cannot be resolved; hovering must not crash.
SOURCES = {
    "unknown_extended_asset": b"""
category Cat {
    asset A extends Missing {
        | step
            -> other.step
    }
    asset B {
        | step
    }
}
associations {
    A [other] * <-- Rel --> * [owner] B
}
""",
    "parenthesized_variable": b"""
category Cat {
    asset A {
        let all = (x \\/ y)
        | s
            -> all().t
    }
    asset B {
        | t
    }
}
""",
    "unknown_attack_step_target": b"""
category Cat {
    asset A {
        | step
            -> missing.step
    }
}
""",
}


@pytest.mark.parametrize("name", SOURCES)
def test_hover_on_unresolved_symbols_does_not_raise(utf8_mal_parser: Parser, name: str):
    source = SOURCES[name]
    tree = utf8_mal_parser.parse(source)
    uri = "/fake/unresolved.mal"
    storage = {uri: Document(tree, source, uri)}

    # check every identifier in the document
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        if node.type == "identifier":
            find_meta_comment_function(node, node.text, uri, storage)


def test_hover_finds_association_in_sibling_included_file(utf8_mal_parser: Parser):
    sources = {
        "/fake/main.mal": b'include "assets.mal"\ninclude "assocs.mal"\n',
        "/fake/assets.mal": b"""
category Cat {
    asset A {
        | step
            -> owner.step
    }
    asset B developer info: "meta B" {
        | step
    }
}
""",
        "/fake/assocs.mal": b"""
associations {
    A [other] * <-- Rel --> * [owner] B
}
""",
    }
    storage = {uri: Document(utf8_mal_parser.parse(src), src, uri) for uri, src in sources.items()}
    storage["/fake/main.mal"].included_files = [
        storage["/fake/assets.mal"],
        storage["/fake/assocs.mal"],
    ]

    # `owner` in assets.mal is only defined by an association in assocs.mal
    doc = storage["/fake/assets.mal"]
    node = doc.tree.root_node.descendant_for_point_range((4, 16), (4, 16))
    assert node.text == b"owner"

    meta = find_meta_comment_function(node, node.text, doc.uri, storage)
    assert [m.child_by_field_name("info").text for m in meta] == [b'"meta B"']


def test_load_including_files_finds_unopened_parent_and_siblings(tmp_path):
    (tmp_path / "main.mal").write_text('include "assets.mal"\ninclude "assocs.mal"\n')
    (tmp_path / "assets.mal").write_text("category Cat { asset A {} }\n")
    (tmp_path / "assocs.mal").write_text("associations { }\n")
    (tmp_path / "unrelated.mal").write_text("category Other { }\n")

    assets = str(tmp_path / "assets.mal")
    storage = {}

    load_including_files(assets, [str(tmp_path)], storage, {})

    assert set(storage) == {
        str(tmp_path / "main.mal"),
        assets,
        str(tmp_path / "assocs.mal"),
    }


def test_hover_variable_defined_as_parenthesized_expression(utf8_mal_parser: Parser):
    source = b"""
category Cat {
    asset A {
        let all = (b \\/ c)
        | s
            -> all().t
    }
    asset B developer info: "meta B" {
        | t
    }
    asset C {
        | t
    }
}
associations {
    A [a] * <-- R1 --> * [b] B
    A [a2] * <-- R2 --> * [c] C
}
"""
    uri = "/fake/paren.mal"
    storage = {uri: Document(utf8_mal_parser.parse(source), source, uri)}
    node = storage[uri].tree.root_node.descendant_for_point_range((5, 15), (5, 15))
    assert node.text == b"all"

    meta = find_meta_comment_function(node, node.text, uri, storage)
    assert [m.child_by_field_name("info").text for m in meta] == [b'"meta B"']


def test_hover_attack_step_inherited_from_extended_asset(utf8_mal_parser: Parser):
    source = b"""
category Cat {
    asset Base {
        | step developer info: "inherited"
    }
    asset Child extends Base {
        | other
            -> step
    }
}
"""
    uri = "/fake/inherit.mal"
    storage = {uri: Document(utf8_mal_parser.parse(source), source, uri)}
    node = storage[uri].tree.root_node.descendant_for_point_range((7, 15), (7, 15))
    assert node.text == b"step"

    meta = find_meta_comment_function(node, node.text, uri, storage)
    assert [m.child_by_field_name("info").text for m in meta] == [b'"inherited"']
