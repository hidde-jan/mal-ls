# MAL Language Server
`mal-language-server` is a language server for [MAL](https://github.com/mal-lang).

Requires python version 3.11 or higher.

## PyPi

[mal-language-server](https://pypi.org/project/mal-language-server/) is available on PyPI and can be installed with `pip install mal-language-server`.


## General
The project uses [`uv`](https://docs.astral.sh/uv/) as the main project manager and [`ruff`](https://docs.astral.sh/ruff/) for linting/formatting. `ruff` can be installed via uv as native via `uv tool install ruff` or use it as the dev-dependency its specified as via `uv run ruff <command>`.

Before running the project or editing files, `uv` must download the required packages. For
that, use `uv sync`.

## Running

To run the server, use the command `uv run malls -- <options>`. 

There are two main ways of interacting with the server, via files or TCP. This can be configured
via the start-up options. Obviously, they are mutually exclusive, meaning only one can be used per
server instance.

1. *Files*: for this option, run `uv run malls --stdio`, which defaults to standard input and output.
To configure what files are used to read from/write to, run `uv run malls --stdio -o OUT_FILE_PATH -i IN_FILE_PATH`.

2. *TCP*: for this option, run `uv run malls --tcp`, which starts the server on `localhost` with port
`8080`. To use another host or port, add those options with `uv run malls --tcp --host HOST -p PORT`.

Other start-up arguments, namely related to logging, can be found using `uv run malls -h`

## Formatting

`malls format FILE...` rewrites MAL files, and `malls format --check FILE...` only reports files
that would change (exit code 1), for use in CI. The server also formats documents through
`textDocument/formatting`. Files with syntax errors are never touched.

The style uses two spaces per level, `asset A extends B {` on one line (the brace moves to its own
line when the asset has `user info` and the like), `->  ` arrows with aligned continuation lines,
and one blank line between steps and assets.

Options go in the `[format]` table of a `.mal.toml` file, found by searching upwards from the
formatted file, so the CLI, CI and every editor agree:

```toml
[format]
# Pad the columns of an associations block so they line up (default: false)
align-associations = true
```

## Linting

`malls lint FILE...` prints syntax errors, unknown references and these lint rules, and exits with
1 if there are warnings or errors. The language server reports the same problems as diagnostics,
with the rule name as the diagnostic code.

| Rule | Default | Reports |
|---|---|---|
| `unused-variable` | warning | a `let` that no loaded file calls |
| `duplicate-definition` | warning | a variable defined twice in an asset, or an `extends` cycle |
| `exist-without-precondition` | warning | an `E` or `!E` step without `<-` |
| `defense-reaches-nothing` | warning | a `#` step without `->` or `+>` |
| `naming` | hint | assets and categories not in PascalCase; steps, variables and fields not in camelCase |

Set the level of each rule (`off`, `hint`, `info`, `warning` or `error`) in `.mal.toml`:

```toml
[lint]
naming = "warning"
unused-variable = "off"
```

A comment silences a finding on the next line, or on its own line when it follows the code:

```mal
// mal-lint-ignore defense-reaches-nothing
# notPresent
```

Without rule names, `// mal-lint-ignore` silences every rule. Duplicate steps and assets are
errors reported by the language server itself, and cannot be silenced.

## Installation
### NeoVim
1. Install the server via pip, for example locally:
    ```sh
    pip install /folder/path/of/pyproject
    ```
    > [!NOTE]
    > Use `-e` to install it in editable/development mode, which updates the installation live.
2. Configure your NeoVim LSP client, for example :
    `init.lua`
    ```lua
    vim.lsp.config['malls'] = {
        cmd = { "malls", "--stdio" },
        filetypes = { 'mal' },
    }
    vim.lsp.enable('malls')
    ```
    > [!NOTE]
    > Tested for NeoVim v0.11.1

## CI/CD

Packages are published via UV on ubuntu to PyPI on tags pushed to the repository.

Tests are ran with pytest and pytest-xdist on ubuntu and macos. Additionally formatting and linting checks are ran with ruff.
