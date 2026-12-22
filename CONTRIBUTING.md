# Contributing to neatfile

Thank you for your interest in contributing to neatfile! This document provides guidelines and instructions to make the contribution process smooth and effective.

## Types of Contributions Welcome

-   Bug fixes
-   Feature enhancements
-   Documentation improvements
-   Test additions

## Development Setup

### Prerequisites

This project uses [uv](https://docs.astral.sh/uv/) for dependency management. To start developing:

1. Install uv using the [recommended method](https://docs.astral.sh/uv/installation/) for your operating system
2. Clone this repository: `git clone https://github.com/natelandau/neatfile`
3. Navigate to the repository: `cd neatfile`
4. Install dependencies with uv: `uv sync`
5. Activate your virtual environment: `source .venv/bin/activate`
6. Install the git hooks with [prek](https://prek.j178.dev/): `prek install --prepare-hooks`

To make sure that the setup works, run `which neatfile`. The output must show a path in your virtual environment, for example `/Users/USERNAME/neatfile/.venv/bin/neatfile`.

### Running Tasks

We use [Duty](https://pawamoy.github.io/duty/) as our task runner. Common tasks:

-   `duty --list` - List all available tasks
-   `duty lint` - Run all linters, including the format check
-   `duty test` - Run all tests

Run checks with `duty`, not with `pytest`, `ruff`, `ty`, `typos`, or `prek` directly. The `duty` tasks skip a check that already passed on the same files and print `already passed on`. That message means that the check passed. If you add pytest arguments, for example `duty test -k NAME`, the tests always run.

## Manual Testing Environment

Use `duty sandbox` to try the CLI without changes to your real files. First, run `duty dev-setup` to create a `.development/` directory in the repository root. If the directory exists, the command replaces it. Git ignores this directory. It contains:

-   `dev-config.toml` - Test configuration file. The CLI loads it automatically when you run neatfile from this repository.
-   `projects/` - Example project directories, `project1` and `project2`
-   `files/` - Example files for testing
-   `state/` - The undo journal of your sandbox runs, which neatfile creates on the first run that changes a file

Then put the neatfile arguments in one quoted `args` value. The command runs in `.development/`, so paths start there:

```bash
# Show the planned changes and change nothing
duty sandbox args="clean --dry-run --case=upper files"

# Open the review screen
duty sandbox args="process --project=project1 files"

# Put the files back
duty sandbox args="undo"
```

`process` and `undo` open a screen that lists each file. No file changes until you press Enter, and `q` closes the screen without changes. The screen needs an interactive terminal.

> **CAUTION:** Do not write `duty sandbox -- clean files`. Duty reads `clean` as the name of its own task, and prints an error.

To delete the sandbox, run `duty dev-clean`.

### What is protected

`duty test` and `duty sandbox` give the command an empty temporary home folder. They also remove the `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, and `XDG_STATE_HOME` variables. The command cannot find your settings or your undo journal through them.

-   **macOS:** The system also blocks each write outside the repository, the temporary folders, and `/dev`. A command that tries to change another file gets an error.
-   **Linux:** The temporary home folder is the only protection. A command that gets the full path of a real file can change that file.

On macOS, the command does not run in these cases, and the error names the file or folder:

-   macOS cannot start this protection, for example in another sandbox, and one of these is writable: your home folder, `Desktop`, `Documents`, `Downloads`, a folder where neatfile keeps your own files, or your neatfile settings file. A link counts as the file or folder that it points to. A folder that the protection cannot examine also counts as writable.
-   A temporary folder is or contains one of these folders. Change `TMPDIR` or the XDG variable so that they select different folders.

The folders where neatfile keeps your files include the ones that `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, and `XDG_STATE_HOME` select. A folder inside the repository does not count.

When the protections are off, each `pytest` run in the repository stops before the first test.

## Development Guidelines

Obey these guidelines when you write code for neatfile:

-   Write full docstrings
-   Add type hints to all code
-   Write unit tests for all new functions
-   Write integration tests for all new features
-   Follow the existing code style

## Commit Process

1. Create a branch for your feature or fix
2. Make your changes
3. Make sure that `duty lint` passes
4. Make sure that `duty test` passes
5. Commit using [Commitizen](https://github.com/commitizen-tools/commitizen): `cz c`
6. Push your branch and create a pull request

We use [Semantic Versioning](https://semver.org/) for version management.
