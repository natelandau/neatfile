# neatfile

CLI that normalizes filenames and files them into project folders. Code: `src/neatfile/`. Tests: `tests/`.

## Checks

Run every check through duty, not the tool directly (`pytest`, `typos`, `prek`, `ruff`, `ty`). gate-cache wraps the test, typos, and prek duties, and a direct run neither reads nor writes its shared pass markers.

| Check | Command |
| --- | --- |
| Tests with coverage | `uv run duty test` |
| All linters, including the format check | `uv run duty lint` |

- In a Claude Code sandbox, `uv` and `prek` use their global caches in `~/.cache`. If either fails with `Could not acquire lock`, ask the user to add `~/.cache` to `sandbox.filesystem.allowWrite` in their user settings; do not set `UV_CACHE_DIR` or `PREK_HOME`.
- If `uv` fails in the sandbox with `invalid peer certificate`, rerun it with `UV_SYSTEM_CERTS=false UV_NATIVE_TLS=false`.
- In a Claude Code sandbox, create a worktree from the main checkout with `git worktree add .worktrees/NAME -b NAME`, alone in its own Bash call. Enter it with the `EnterWorktree` tool, passing its absolute path as `path`, not with `cd`: the sandbox allows `git add` and `git commit` only in a worktree entered this way.
- If git fails in a worktree with `index.lock': Operation not permitted`, `cd` to the main checkout, then call `EnterWorktree` with the worktree's path.
- Extra pytest arguments (`uv run duty test -k name`) bypass the cache and always run.
- A gate that prints `already passed on` passed on this content. Treat it as passed; do not rerun the tool to confirm.
- Before adding, changing, or scoping a gate in `duties.py`, run `uv run gate-cache --skill` and follow it.
- If the tests start reading a tracked path outside `TEST_GATE_PATHS` in `duties.py`, add the path there in the same change.

## Tests

- Tests run in random order. To reproduce an order-dependent failure, rerun with the printed seed: `uv run duty test --randomly-seed=N`.
- Build settings for a test with `dataclasses.replace` on the `default_config` fixture.
- The first test run downloads the similarity model to `.cache/models` and needs network access.

## Code

- To add a setting: add it to `src/neatfile/default_config.toml`. In `src/neatfile/config.py`, add the field to `Config` and its converter to `_SCALAR_CONVERTERS` (or its key to `_MERGED_LIST_SETTINGS` for a list that combines global and project values). Document it in the README sample configuration.
- Import cappa's functions as `from cappa.base import command, invoke`, not as `cappa.command` or `cappa.invoke`. ty resolves those names to cappa's submodules.

## Manual runs

- Run the CLI only through `uv run duty sandbox args="ARGS"`, for example `uv run duty sandbox args="clean -n files"`. Never run `neatfile` directly, and never pass real files. `-n` (dry run) previews changes.
- Quote all neatfile arguments in the one `args` value. duty reads a separate word such as `clean` as its own task.
- The working folder is `.development/`. If it does not exist, run `uv run duty dev-setup` first. Undo journal: `.development/state/neatfile/`.
- Put scratch files and scripts in the folder that `mktemp -d` returns, by absolute path. Never write to `~` or `$HOME`.
- Run a script that starts neatfile or imports its code with `uv run python scripts/run_protected.py COMMAND`.
