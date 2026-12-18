import pytest

from malls.config import LintConfig
from malls.lint import lint_document
from malls.lsp.classes import Document
from malls.lsp.utils import PARSER


def lint(source: str, config: LintConfig | None = None, extra: str = "") -> list[tuple[str, int]]:
    """The (rule, line) of every finding."""
    documents = {}
    for name, text in (("main.mal", source), ("extra.mal", extra)):
        encoded = text.encode()
        documents[name] = Document(PARSER.parse(encoded), encoded, name)
    diagnostics = lint_document(documents["main.mal"], documents, config)
    return [(d["code"], d["range"]["start"]["line"] + 1) for d in diagnostics]


def asset(body: str, header: str = "asset A") -> str:
    return f"category C {{\n  {header}\n  {{\n{body}\n  }}\n}}\n"


def test_clean_file_has_no_findings():
    source = asset("    | step\n    # defense\n      -> step\n    E exists\n      <- step")
    assert lint(source) == []


def test_naming():
    source = (
        "category bad_category {\n"
        "  asset bad_asset {\n"
        "    let Bad = x\n"
        "    | bad_step\n"
        "  }\n"
        "}\n"
        "associations {\n"
        "  A [Bad_Left] * <-- N --> * [bad_right] B\n"
        "}\n"
    )
    findings = lint(source, LintConfig({"naming": "hint"}))
    assert [line for rule, line in findings if rule == "naming"] == [1, 2, 3, 4, 8, 8]


def test_unused_variable_looks_in_other_files():
    source = asset("    let v = x\n    let w = x")
    other = "category D { asset B { | s -> v().y } }"
    assert lint(source, extra=other) == [("unused-variable", 5)]


def test_duplicate_variable_and_extends_cycle():
    source = (
        "category C {\n"
        "  asset A extends B {\n    let v = x\n    let v = x\n    | s -> v().y\n  }\n"
        "  asset B extends A {\n  }\n"
        "  asset D {\n  }\n"
        "}\n"
    )
    assert lint(source) == [
        ("duplicate-definition", 4),
        ("duplicate-definition", 2),
        ("duplicate-definition", 7),
    ]


def test_step_rules():
    source = asset("    # unused\n    E exists\n    !E absent\n    & other\n      <- a")
    assert lint(source) == [
        ("defense-reaches-nothing", 4),
        ("exist-without-precondition", 5),
        ("exist-without-precondition", 6),
    ]


def test_rules_can_be_switched_off_or_made_stricter():
    source = asset("    # unused")
    assert lint(source, LintConfig({"defense-reaches-nothing": "off"})) == []
    diagnostics = lint_document(
        Document(PARSER.parse(source.encode()), source.encode(), "main.mal"),
        {},
        LintConfig({"defense-reaches-nothing": "error"}),
    )
    assert diagnostics[0]["severity"] == 1


@pytest.mark.parametrize(
    ("comment", "silenced"),
    [
        ("// mal-lint-ignore defense-reaches-nothing", True),
        ("// mal-lint-ignore naming, defense-reaches-nothing", True),
        ("// mal-lint-ignore", True),
        ("// mal-lint-ignore naming", False),
        ("// unrelated", False),
    ],
)
def test_ignore_comments(comment, silenced):
    source = asset(f"    {comment}\n    # unused")
    assert (lint(source) == []) is silenced


def test_trailing_ignore_comment():
    source = asset("    # unused // mal-lint-ignore defense-reaches-nothing")
    assert lint(source) == []
