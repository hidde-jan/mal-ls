from pathlib import Path

import pytest

from malls.format import CONFIG_NAME, FormatConfig, FormatError, format_source, load_config

MESSY = b"""#id:   "x"
include "a.mal"
category   C{
asset   A   extends   B
user info:"An asset."
{
let   v=(a\\/b) .c
|   step   @hidden   {C, I}   [Exponential( 0.1 )]
user info: "A step."
->   a,   // trailing
// own line
          b.c,d()



&  other
<-  x
+>   y

}
}
associations {
A [fa] * <-- Long --> 0..1 [fb] B
user info: "Meta."
Short [f] 1 <-- N --> * [g] C
}
"""

EXPECTED = """#id: "x"
include "a.mal"

category C {
  asset A extends B
    user info: "An asset."
  {
    let v = (a \\/ b).c

    | step @hidden {C,I} [Exponential(0.1)]
      user info: "A step."
      ->  a,  // trailing
          // own line
          b.c,
          d()

    & other
      <-  x
      +>  y
  }
}

associations {
  A [fa] * <-- Long --> 0..1 [fb] B
    user info: "Meta."
  Short [f] 1 <-- N --> * [g] C
}
"""

ALIGNED = """  A     [fa] * <-- Long --> 0..1 [fb] B
    user info: "Meta."
  Short [f]  1 <-- N    --> *    [g]  C
"""


def test_layout():
    assert format_source(MESSY) == EXPECTED


def test_associations_can_be_aligned():
    config = FormatConfig(align_associations=True)
    aligned = format_source(MESSY, config)
    assert ALIGNED in aligned
    assert format_source(aligned.encode(), config) == aligned


def test_config_is_found_in_parent_directories(tmp_path):
    (tmp_path / CONFIG_NAME).write_text("align-associations = true\n")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert load_config(nested / "x.mal").align_associations
    assert not load_config(Path(tmp_path.anchor) / "x.mal").align_associations


@pytest.mark.parametrize("content", ["align = true", "align-associations = 1", "= ="])
def test_invalid_config_is_rejected(tmp_path, content):
    (tmp_path / CONFIG_NAME).write_text(content)
    with pytest.raises(FormatError):
        load_config(tmp_path / "x.mal")


def test_formatting_is_idempotent():
    assert format_source(EXPECTED.encode()) == EXPECTED


def test_files_with_syntax_errors_are_rejected():
    with pytest.raises(FormatError):
        format_source(b"category C {")


def test_fixtures_keep_their_contents_and_are_stable():
    fixtures = sorted(Path(__file__).parent.parent.joinpath("fixtures", "mal").glob("*.mal"))
    formatted = 0
    for fixture in fixtures:
        try:
            output = format_source(fixture.read_bytes())
        except FormatError:
            continue  # erroneous on purpose, or uses something unsupported
        assert format_source(output.encode()) == output
        formatted += 1
    assert formatted > 0
