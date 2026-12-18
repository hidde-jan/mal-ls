from pathlib import Path

import pytest

from malls.config import CONFIG_NAME, ConfigError, load_config


def test_defaults_without_a_file(tmp_path):
    config = load_config(tmp_path / "x.mal")
    assert not config.format.align_associations
    assert config.lint.levels["naming"] == "hint"
    assert config.lint.levels["unused-variable"] == "warning"


def test_file_is_found_in_parent_directories(tmp_path):
    (tmp_path / CONFIG_NAME).write_text(
        '[format]\nalign-associations = true\n[lint]\nnaming = "error"\nunused-variable = "off"\n'
    )
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    config = load_config(nested / "x.mal")
    assert config.format.align_associations
    assert config.lint.levels["naming"] == "error"
    assert config.lint.levels["unused-variable"] == "off"
    assert config.lint.levels["duplicate-definition"] == "warning"


@pytest.mark.parametrize(
    "content",
    [
        "align-associations = true",
        "[format]\nalign = true",
        "[format]\nalign-associations = 1",
        '[lint]\nno-such-rule = "off"',
        '[lint]\nnaming = "loud"',
        "= =",
    ],
)
def test_invalid_files_are_rejected(tmp_path, content):
    (tmp_path / CONFIG_NAME).write_text(content)
    with pytest.raises(ConfigError):
        load_config(Path(tmp_path) / "x.mal")
