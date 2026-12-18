"""
Project configuration, read from the `.mal.toml` closest to a file.

```toml
[format]
align-associations = true

[lint]
naming = "warning"
unused-variable = "off"
```
"""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_NAME = ".mal.toml"

# The default severity of each lint rule
LINT_RULES = {
    "unused-variable": "warning",
    "duplicate-definition": "warning",
    "exist-without-precondition": "warning",
    "defense-reaches-nothing": "warning",
    "naming": "hint",
}
LINT_LEVELS = ("off", "hint", "info", "warning", "error")


class ConfigError(Exception):
    """The configuration file cannot be read or has invalid contents."""


@dataclass(frozen=True)
class FormatConfig:
    # Pads the columns of an `associations` block so they line up
    align_associations: bool = False


@dataclass(frozen=True)
class LintConfig:
    levels: dict[str, str] = field(default_factory=lambda: dict(LINT_RULES))


@dataclass(frozen=True)
class MalConfig:
    format: FormatConfig = field(default_factory=FormatConfig)
    lint: LintConfig = field(default_factory=LintConfig)


def find_config(file: Path) -> Path | None:
    """The `.mal.toml` closest to `file`, searching upwards from its directory."""
    for directory in Path(file).resolve().parents:
        path = directory / CONFIG_NAME
        if path.is_file():
            return path
    return None


def load_config(file: Path) -> MalConfig:
    path = find_config(file)
    return _read(path) if path else MalConfig()


def _read(path: Path) -> MalConfig:
    try:
        values = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from error

    unknown = set(values) - {"format", "lint"}
    if unknown:
        raise ConfigError(f"{path}: unknown table '{sorted(unknown)[0]}'")
    return MalConfig(
        _read_format(path, values.get("format", {})), _read_lint(path, values.get("lint", {}))
    )


def _read_format(path: Path, values: dict) -> FormatConfig:
    for key, value in values.items():
        if key != "align-associations":
            raise ConfigError(f"{path}: unknown option '{key}' in [format]")
        if not isinstance(value, bool):
            raise ConfigError(f"{path}: '{key}' must be true or false")
    return FormatConfig(align_associations=values.get("align-associations", False))


def _read_lint(path: Path, values: dict) -> LintConfig:
    levels = dict(LINT_RULES)
    for rule, level in values.items():
        if rule not in LINT_RULES:
            raise ConfigError(f"{path}: unknown rule '{rule}' in [lint]")
        if level not in LINT_LEVELS:
            raise ConfigError(f"{path}: '{rule}' must be one of {', '.join(LINT_LEVELS)}")
        levels[rule] = level
    return LintConfig(levels)
