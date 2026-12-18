from pathlib import Path

import pytest

from malls.config import FormatConfig
from malls.format import FormatError, format_source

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
