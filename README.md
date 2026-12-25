[![PyPI version](https://badge.fury.io/py/neatfile.svg)](https://badge.fury.io/py/neatfile) ![PyPI - Python Version](https://img.shields.io/pypi/pyversions/neatfile) [![Tests](https://github.com/natelandau/neatfile/actions/workflows/test.yml/badge.svg)](https://github.com/natelandau/neatfile/actions/workflows/test.yml) [![codecov](https://codecov.io/gh/natelandau/neatfile/graph/badge.svg?token=Y11Z883PMI)](https://codecov.io/gh/natelandau/neatfile)

# neatfile

CLI to normalize and organize your files based on customizable rules.

## Why build this?

I have filesystem OCD. Maybe you share my annoyance at having files with non-normalized filenames sent from coworkers, friends, and family. On any given day, I receive dozens of files via Slack, email, and other messaging apps sent by people who have their own way of naming files. For example:

-   `department 2023 financials and budget 08232002.xlsx`
-   `some contract Jan7 reviewed NOT FINAL (NL comments) v13.docx`
-   `John&Jane-meeting-notes 4 3 25.txt`
-   `Project_mockups(WIP)___sep92022.pdf`
-   `FIRSTNAMElastname Resume (#1) [companyname].PDF`

What's the problem here?

-   No self-evident way to organize them into folders
-   No common patterns to search for
-   Dates all over the place or nonexistent
-   Inconsistent casing and word separators
-   Special characters within text
-   I could go on and on...

`neatfile` corrects these problems. It renames files and moves them into folders based on your preferences, and it shows you every change before it makes one.

## Features

### Filename cleaning and normalization

-   Remove special characters
-   Trim multiple separators (`word----word` becomes `word-word`)
-   Normalize filenames to `lowercase`, `UPPERCASE`, `Sentence case`, `Title Case`, or `camelCase`
-   Normalize all files to a common word separator (`_`, `-`, ` `, `.`, or none)
-   Enforce lowercase file extensions
-   Remove filler words such as "the", "of", and "and"
-   Split `camelCase` words into separate words (`camel Case`)
-   Keep new filenames valid on Windows, macOS, and Linux: shorten long names but keep the date and extension, remove characters that Windows refuses (such as `:` and `?`) and a trailing dot or space, and add `_` to Windows device names such as `CON`
-   Number a name that another file in the run already has, such as `invoice-2.pdf`
-   Keep a backup of an existing file that a renamed or moved file replaces

### Date parsing

-   Identify dates in filenames in many different formats and normalize them into a preferred format
-   Keep a date that names a month, week, quarter, or half year in a short form, such as `2025-03` or `2024-Q3`, instead of adding a day that the filename does not state. A year alone, such as `2024`, does not count as a date.
-   Add the date to the beginning or the end of the filename (or remove it entirely)
-   When the filename has no date, use the date in the file's metadata (photos, PDF, Word, Excel, PowerPoint), then the file's created or modified date

### File organization

-   Define projects with directory trees in the config file
-   Match terms in filenames to folder names and move files into the matching folder
-   Use vector matching to find similar terms
-   Respect the [Johnny Decimal](https://johnnydecimal.com) system, if you use it
-   Optionally, add `.neatfile` files to directories containing a list of words that will match files
-   Add a `.neatfileignore` file to directories to exclude that directory from being matched to a project. This will not exclude children of the directory.

## Installation

neatfile requires Python 3.12 or later.

```bash
# With uv
uv tool install neatfile

# With pip
python -m pip install --user neatfile
```

> [!NOTE]\
> The first time you sort files with `sort` or `process`, neatfile downloads a word-matching model of about 30 MB (`potion-base-8M`). `clean` needs it only if you choose a project on the review screen. The model is stored outside the installed package, in `$XDG_DATA_HOME/neatfile/models` (default `~/.local/share/neatfile/models`). Set `NEATFILE_MODEL_DIR` to store it elsewhere.

## Quickstart

neatfile has seven subcommands:

-   `clean` - Clean and normalize filenames
-   `sort` - Move files into the folders of a project and keep their names
-   `process` - Clean AND sort files
-   `undo` - Put the files of the last run back
-   `history` - List the runs that `undo` can put back
-   `tree` - Show the folders of a project
-   `config` - Show your settings, or create a settings file

### Example usage

Create a configuration file:

```console
$ neatfile config --create
✓ Created ~/.config/neatfile/config.toml
```

In that file, change these settings and add a project at the end. A project is a folder that neatfile sorts files into.

```toml
date_format    = "%Y-%m-%d"
separator      = "dash"
transform_case = "lower"

[projects.work]
    path = "~/work"
```

Clean the names of all files in a folder and sort the files into the project:

```bash
neatfile process --project=work ~/Downloads
```

If the files belong to different projects, leave out `--project`. Then you [choose a project for each file](#choose-a-project-for-each-file) on the review screen.

neatfile opens the [review screen](#the-review-screen) with every planned change. No file changes until you press `a`. Then neatfile reports what it did:

```console
✓ 4 files filed in work
├── finance/budgets/
│   └── 2025-11-20-invoice-budget.pdf       ← invoice budget.pdf
├── finance/invoices/
│   ├── 2025-03-03-invoice-acme.pdf         ← Invoice ACME (2025-03-03).pdf
│   └── 2025-03-03-invoice-acme-2.pdf       ← Invoice for ACME March 3 2025.PDF
│       └── numbered, because 2025-03-03-invoice-acme.pdf was taken
└── marketing/campaigns/
    └── 2025-11-20-new-campaign-assets.zip  ← new campaign assets.zip

! 1 left where it was
└── IMG_4431.jpg  no folder matched

Change your mind? neatfile undo
```

Other common commands:

```bash
# Clean names and leave the files in their folder
neatfile clean *.txt

# Choose a project for each file, then clean and sort the files
neatfile process ~/Downloads

# Sort one file and keep its name
neatfile sort --project=work contract.pdf

# Look two folder levels deep. By default, neatfile looks only in the folder itself.
neatfile clean --depth=2 ~/Downloads

# Show the planned changes and change nothing
neatfile process --dry-run --project=work ~/Downloads

# Apply the changes without a review
neatfile process --yes --project=work ~/Downloads
```

These options change what a run does:

-   `--date=DATE` removes the date that the filename has, and adds this date to each file. DATE can be text such as `2025-03-31`, `'March 31 2025'`, or `yesterday`. If neatfile cannot read a date in the text, it changes nothing and exits with code 2. This option needs a date format, from `date_format` or `--date-format`. Without `--date`, neatfile uses the date in the filename, then the date in the file's metadata, then the file date that `date_fallback` selects.
-   `--date-only` adds the date and leaves the rest of the name alone. It also needs a date format.
-   `--overwrite` replaces existing files without a backup.
-   `--term=WORD` matches files to folders by this word, for `sort` and `process`. Repeat it for more words.
-   `-v` explains each change.

For all options, run `neatfile <subcommand> --help`.

neatfile skips symbolic links and shows a warning for each one. If you name a link to a folder on the command line, neatfile searches that folder. It always ignores `__pycache__` folders and names that end in `.DS_Store`, `.neatfile`, or `.stignore`, also when you name such a file on the command line.

With `--yes`, or when the output goes to a file or a pipe, a file that matches two or more folders equally stays where it is, and so does a file that matches no folder. An ambiguous date does not stop a file: neatfile reads the date in the order that `date_first` sets. If the date is digits only and has the form of `date_format`, such as `050624` from `%d%m%y`, neatfile uses the order of `date_format`. To see what `--yes` does before you use it, run the command with `--dry-run --yes`.

## The review screen

`clean`, `sort`, and `process` show their planned changes on one screen. On this screen, you can clean, date, and file each file on its own. The command and your settings only decide what each file starts with.

```text
╭─ work · 5 files ─────────────────────────────────────────────────────────────╮
│      Original                   New name                   Where             │
│ Worth a look 1                                                               │
│   ●! Invoice ACME 3-3-25.pdf    2025-03-03-in…acme-2.pdf   finance/invoices  │
│                                                                              │
│ Ready 3                                                                      │
│ › ●  invoice budget.pdf         2025-11-20-in…-budget.pdf  finance/budgets   │
│   ●  Invoice ACME…3 2025.pdf    2025-03-03-in…e-acme.pdf   finance/invoices  │
│   ●  New campaign assets.zip    2025-11-20-ne…-assets.zip  marketing/c…aigns │
│                                                                              │
│ No folder found, will stay put 1                                             │
│   ○  IMG_4431.jpg               2025-11-20-img-4431.jpg                      │
│                                                                              │
│                                                                              │
╰───────────────────────────────────────────────────────────────────── 2 of 5 ─╯
╭─ Details ────────────────────────────────────────────────────────────────────╮
│ Now      invoice budget.pdf                                                  │
│ After    2025-11-20-invoice-budget.pdf                                       │
│ Date     2025-11-20, from the file's creation time                           │
│                                                                              │
│ › finance/budgets   ━━━━━━━━━─  budgets                                      │
│   finance/invoices  ━━━━━━━━━─  invoices                                     │
│   finance           ━━━━──────  finance                                      │
│   stay here                                                                  │
╰──────────────────────────────────────────────────────────────────────────────╯
  a apply 4  q quit  │  c keep name  d date  p project  o options  ←→ folder
```

Each row shows the original name and the new name of a file. `Where` shows its folder in the project. If a name is dim, the file does not get that name now. `sort` keeps every name, so it has no `New name` column until you change a name. `clean` has a `Status` column in place of `Where` until you choose a project for a file.

The list has these groups:

-   `Worth a look`: neatfile made a choice that can be wrong. A date can be read in two ways, or the name is already taken. If you press `a`, these files change too.
-   `Ready`: the change is clear. If more than one folder matches, the file goes to the first one in the details. Press Left or Right to choose a different one.
-   `No folder found, will stay put`: no folder matches the name. The file stays as it is. Press `f` to choose a folder, or `c` to clean its name in its own folder.
-   `No change needed`: the file already has the right name and folder. You can still change it.
-   `Not found`: a path in your command does not exist.

A filled circle (`●`) marks a file that changes, and an empty circle (`○`) marks a file that does not. In these groups, an `!` means that the name was taken, so the file gets a number or replaces an existing file. After you move a file to a different project, an `!` marks each file to look at, and the details show the reason. If the name has no date, neatfile uses the created or modified date of the file. The details show where the date comes from.

| Key | Action |
| --- | --- |
| Up, Down, or `k`, `j` | Select a file. Page Up and Page Down move one page |
| `a` | Apply every included change, also for files that a filter hides |
| `q` | Close the screen and change nothing. If you changed something on the screen, neatfile asks first. Press `y` to quit |
| `c` | Clean the name of the file, or keep its name |
| `d` | [Choose the date](#choose-the-date-of-a-file) in the name |
| `p` | [Choose the project](#choose-a-project-for-each-file) of the file, if your settings have projects |
| `o` | [Change the options](#change-the-options-of-a-file) of the file, such as the case or the separator |
| Left, Right | Choose a different folder for the file |
| Space | Skip the file, or include it again |
| `e` | Edit the new name |
| `f` | Search for a folder in the project. Type words from its path, select it with Up, Down, Page Up, or Page Down, and press Enter |
| `/` | Show only the files whose old or new name contains the text that you type |
| Esc | Clear the filter, if one is on |

Enter and Esc never close the screen. When you choose or type something, such as a project, a date, or a name, Enter keeps your choice and Esc drops it. Both keys then go back to the list.

The last line of the screen names the keys that you can use for the selected file. In a narrow terminal, it leaves some of them out.

If you press `c` or change the case, separator, or date format after you type a name with `e`, neatfile replaces your name. To get your name back, press `e` and Enter.

The last folder choice is `stay here`. The file gets its new name but stays in its folder. To leave the name alone too, press Space.

`undo` has a [screen of its own](#undo). Both screens need a terminal of at least 60 columns by 16 rows. In a smaller terminal, or one that cannot redraw its screen (`TERM=dumb`), neatfile prints the planned changes and asks one question: `Apply these changes? [y/N]`.

If the output goes to a terminal but neatfile cannot read keys, it changes nothing and exits with code 1. Add `--yes` to apply the changes without a question.

### Choose a project for each file

If you run `sort` or `process` in a terminal without `--project`, the screen opens with `no project` beside every file. Press `p` to choose a project for the selected file. The new name and the folder show immediately. You can also press `p` in `clean`, or to move one file to a different project than the one from `--project`.

A file does not need a project. In `process`, the `New name` column shows the name that your global settings give it, in dim text. To use that name and leave the file in its folder, press `c`.

```text
╭─ Downloads · 5 files · 1 with no project ────────────────────────────────────╮
│      Original                   New name                   Where             │
│   ○  IMG_4431.jpg               img-4431.jpg               no project        │
│   ●  Invoice ACME…h 3 2025.pdf  2025-03-03-i…ice-acme.pdf  work › finan…ices │
│   ●  scan 4 3 25.pdf            2025-04-03-scan.pdf        no project        │
│ › ●  school form …l 4 2025.pdf  2025-04-04-s…ool-form.pdf  home › kids/…hool │
│   ●  tax  notes!.pdf            tax-notes.pdf              no project        │
╰───────────────────────────────────────────────────────────────────── 4 of 5 ─╯
╭─ Details ────────────────────────────────────────────────────────────────────╮
│ Now      school form april 4 2025.pdf                                        │
│ Project                                                                      │
│ › home  ~/Documents/home                                                     │
│   work  ~/work                                                               │
│   no project                                                                 │
╰──────────────────────────────────────────────────────────────────────────────╯
  ⏎ choose  ↑↓ select  type to narrow  esc cancel
```

Type a part of a project's name to make the list shorter, then press Enter. The list starts on the project of the file, or on the project that you chose last. To give the next file without a project the same one, press Down, `p`, and Enter.

-   Each file gets the name and date settings of its own project. `sort` keeps the name, unless you press `c`.
-   To remove a project from a file, choose `no project`. The file then keeps its name and folder, except for changes that you made yourself. In `clean`, it gets its clean name.
-   If no folder in the project matches, the file stays where it is. Press `f` to choose a folder.
-   A name, a date, an option, or a choice that you make with `c` stays with the file when you choose a different project. A folder that you choose does not.
-   If a file has no project when the screen opens, all files are in one list. An `!` marks each file to look at before you press `a`. The details show the reason, such as a date that can be read in two ways, or a name that is taken.
-   If a project has an invalid setting or its folder is missing, the list shows the problem when you choose it. You can still use the other projects.
-   In `clean`, the first project that you choose can start the download of the word-matching model. To stop the download, press Ctrl-C.

### Choose the date of a file

Press `d` to add, change, or remove the date in one name. The list shows the dates that neatfile finds in the name, in the file, and in your `--date` option.

```text
╭─ Details ────────────────────────────────────────────────────────────────────╮
│ Now      scan 4 3 25.pdf                                                     │
│ Date                                                                         │
│ › 2025-04-03  from the name                                                  │
│   2025-03-04  from the name, with day and month swapped                      │
│   2025-12-21  from the file's creation time                                  │
│   no date                                                                    │
│   default  follow the settings                                               │
╰──────────────────────────────────────────────────────────────────────────────╯
  ⏎ choose  ↑↓ select  type a date  esc cancel
```

Select a date and press Enter. To use a different date, type it, such as `April 3` or `4/3/25`. The list then shows how neatfile reads your text.

-   The date is the only part of the name that changes. To clean the other words too, press `c`.
-   The date has the format and the position from the settings of the file. If the settings have no date format, it is written as `2025-04-03`.
-   `no date` removes the date from the name.
-   `default` gives the file the date that the settings say.

### Change the options of a file

Press `o` to change the options of one file. The other files keep their options, and your configuration file does not change.

```text
╭─ Options ────────────────────────────────────────────────────────────────────╮
│   Case            lower           from project work                          │
│ › Separator       ‹ underscore ›  changed                                    │
│   Date format     %Y-%m-%d        from your settings                         │
│   Match words     none            default                                    │
╰──────────────────────────────────────────────────────────────────────────────╯
  ⏎ keep  ↑↓ select  ←→ change  r default  esc cancel
```

The list has only the options that can change the selected file. For example, match words need a project, and `Existing target` shows only if there is such a file.

Each line shows the value of an option and its source: the default of neatfile, your settings, a project, an environment variable, or the command. `changed` marks a value that you changed for this file.

| Option | Same as | How to change it |
| --- | --- | --- |
| Case | `--case` | Left, Right |
| Separator | `--separator` | Left, Right |
| Date format | `--date-format` | Press Right, type the format, and press Enter. If you leave it empty, the file gets only a date that you choose with `d` |
| Match words | `--term` | Press Right, type words with spaces between them, and press Enter |
| Existing target | `--overwrite` | Left, Right. The existing target is a different file that already has the new name in the new folder. `back up, then replace` keeps a copy of that file, and `replace, no backup` does not |

-   The list shows each change immediately. Press Enter to keep the changes, or Esc to drop them. Both keys close the options.
-   To use the value from the settings again, select the option and press `r`.
-   If a file has no change yet, an option changes only the name in dim text. To use that name, press `c`.
-   Match words replace the words from `--term` and from your settings. neatfile then looks for matching folders again. If folders match equally, a folder that only your words match comes first.
-   The case, separator, and date format do not change the matching folders of a file.

## Use neatfile in scripts

If the output of `clean`, `sort`, `process`, or `undo` goes to a file or a pipe, neatfile prints one line for each changed file: the old path, a tab, and the new path.

> [!CAUTION]\
> Add `--dry-run` to test a script. When the output is not a terminal, `clean`, `sort`, and `process` do not ask before they change files, also without `--yes`.

-   Paths are absolute. In a path, a tab prints as `\t`, a line break as `\n` or `\r`, and a backslash as `\\`. On Windows, paths print unchanged.
-   Messages and errors go to standard error.
-   With `--dry-run`, the lines show the planned changes.
-   `sort` and `process` need `--project` if the review screen cannot open: with `--yes` or `--dry-run`, when the output is not a terminal, and in a terminal that is too small, cannot redraw its screen, or cannot read keys. Without it, they stop with exit code 1.
-   `undo` needs `--yes`, or it stops with exit code 1. Its lines have the path before the undo first.
-   `history` prints one line for each run: the time, the command, the number of files, and each folder that the files came from. Tabs separate the fields, and folders have the same escapes.

This Bash script saves the lines and the exit code, then reads each path back exactly, also when a name contains a tab, a line break, or a backslash:

```bash
neatfile clean ~/Downloads >changes.tsv
exit_code=$?

while IFS=$'\t' read -r old_field new_field; do
    # %b changes the escapes back to the original characters
    printf -v old_path '%b' "$old_field"
    printf -v new_path '%b' "$new_field"
    printf 'Renamed %s to %s\n' "$old_path" "$new_path"
done <changes.tsv

exit "$exit_code"
```

| Exit code | Meaning |
| --- | --- |
| 0 | Every file changed, needed no change, was skipped by you, or was left by you without a project. Also when you close the screen or answer no. |
| 1 | At least one file failed, was not found, or stayed because no single folder matched. Also when no files were found, `undo` could not put a file back, the settings or the undo journal have an error, or neatfile could not read keys to ask you. Also when Ctrl-C, `SIGTERM`, or `SIGHUP` stopped the run. While files move, neatfile first finishes the current file. |
| 2 | The command line is wrong, such as an unknown option or a missing value. |

Exit code 1 does not mean that nothing changed. The lines on standard output show the files that did. A dry run uses the same codes.

## Configuration

Define personalized defaults in a configuration file and apply them consistently across all runs.

To create a configuration file, run `neatfile config --create`. The file is `~/.config/neatfile/config.toml`, or `$XDG_CONFIG_HOME/neatfile/config.toml` if that variable is set. The command never replaces an existing file.

The value of `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, or `XDG_STATE_HOME` must be an absolute path or start with `~/`. If it is empty or a relative path, neatfile uses the default folder.

To see every setting, its value, and where you changed it, run `neatfile config`. Add `--project=NAME` to include the settings of a project.

You can also set preferences for a single project in the configuration file. If you run neatfile without `--project` and choose projects on the review screen, it finds the files before it knows their projects. Then only the top-level values of `ignore_dotfiles`, `ignore_file_regex`, and `ignored_files` have an effect. In `sort` and `process`, a file without a project uses only the top-level settings.

Values are set in the following order of precedence, highest first:

1. CLI flags
2. Environment variables
3. The project section of the configuration file
4. The top level of the configuration file
5. The default values in the sample configuration file below

### Environment variables

Set any top-level key from the sample configuration file with the variable `NEATFILE_KEY`, where `KEY` is the key name in uppercase. For example, `NEATFILE_SEPARATOR` sets `separator`.

neatfile reads each value as plain text, without quotes. A boolean key accepts `true` or `false` in any case. A key with named values, such as `separator`, accepts the name in any case. Write a list as a TOML array, for example `NEATFILE_STOPWORDS='["draft", "final"]'`. A list from an environment variable replaces the global list from the configuration files, and an empty array (`[]`) clears it. Keys inside a `[projects.NAME]` section have no environment variable. neatfile ignores variables that do not name a key.

```bash
NEATFILE_SEPARATOR=underscore neatfile clean report.pdf
```

If a value has the wrong type, neatfile prints the key, the source, the value, and the allowed values, then exits with code 1. A boolean in a file must be a TOML boolean, and a list must be a list of strings. If a key in a file looks like a misspelled setting, neatfile shows a warning with the correct name and continues without that setting.

### Sample configuration file

```toml
# Global settings
# A [projects.NAME] section can override each one except undo_history_runs.

# How to interpret ambiguous date formats such as 03-04-12.
# Defaults to US format with month first.
# If date_format is %y%m%d, %d%m%y, or %m%d%y, or one of these with %Y, a run of digits
# with the same length, such as 240506, is read in the order of date_format instead.
# Options: "day", "month", "year"
date_first = "month"

# Format of the date that `clean` and `process` add to the filename. For example: %Y-%m-%d
# If this is empty, they add no date, and they remove a date that the filename has.
# See Python datetime docs for format codes:
# https://docs.python.org/3/library/datetime.html#strftime-and-strptime-format-codes
# A date that names only a month, week, quarter, or half year keeps a short form,
# such as 2025-03 or 2024-Q3, instead of this format. A year alone, such as 2024,
# is not read as a date.
date_format = ""

# Date to use when neither the filename nor the file's metadata holds one.
# "created" uses the creation date where the system reports it, else the modified date.
# Options: "created", "modified"
date_fallback = "created"

# Ignore files and subfolders with a name that starts with a period, also a file that
# you name on the command line.
# true or false
ignore_dotfiles = true

# Ignore each file and subfolder with a name that this regular expression matches,
# anywhere in the name. neatfile does not look inside an ignored subfolder.
# Use single quotes, so that TOML keeps each backslash.
ignore_file_regex = ''

# Names of files and subfolders to ignore. Each entry must be the full name.
# neatfile does not look inside an ignored subfolder.
ignored_files = []

# Where to insert the date.
# Options: "before", "after"
insert_location = "before"

# Force the casing of certain words.
# Useful for acronyms or proper nouns such as 'iMac', 'CEO', or 'John'
match_case_list = []

# What to do with an existing file that a renamed or moved file replaces.
# If false, neatfile keeps a backup of it. If true, it is lost.
# true or false
overwrite_existing = false

# Separator to use between words.
# Options: "ignore", "underscore", "space", "dash", "period", "none"
# "ignore" uses the separator that the filename has most often, or an underscore if it has none.
separator = "ignore"

# Read runs of 4 to 7 digits with no separators, such as 120524 or 9819, as dates.
# Off by default because such runs are usually invoice numbers, counts, or IDs.
# Runs of 8 digits that form a date, such as 20240512, are always read as dates.
# If date_format writes a run of 4 to 7 digits, such as 051224 from %m%d%y, this is always on.
# true or false
short_digit_dates = false

# Split CamelCase words into separate words.
# true or false
split_words = false

# Extra words to remove from filenames, in addition to the built-in filler words
stopwords = []

# Remove filler words such as "the", "of", and "and" from filenames.
# Words in match_case_list are never removed, and IT, US, OR, IN, ON,
# AT, ME, and AS are kept when written in capitals, even if listed in stopwords.
# true or false
strip_stopwords = true

# Transform the case of the filename.
# Options: "ignore", "lower", "upper", "title", "sentence", "camelcase"
# "camelcase" joins the words without a separator.
transform_case = "ignore"

# Time zone for the dates that neatfile reads from filenames, file metadata, and file dates.
# Use an IANA time zone name. If you do not set it, neatfile uses the local time zone.
# tz = "America/New_York"

# Number of recent runs that `undo` can reverse. Each run that renames or
# moves files counts as one. Set to 0 to turn the undo journal off.
# Only the top level of the configuration file can set this.
undo_history_runs = 50

# Extra terms that `sort` and `process` use to match files to folders.
# A project section can set its own list, which replaces this one, and `--term`
# flags replace both.
user_terms = []

# Override the global settings for specific projects and tell neatfile
# how to organize files into a directory tree.
[projects]
    # Replace project_name with a name of your choice. Use it on the command line: --project=project_name
    # In a terminal, `sort` and `process` also work without --project. You then choose a project for each file.
    [projects.project_name]
        # The path to the project's directory
        path = ""

        # The type of project.
        # Options: "jd" for Johnny Decimal, "folder" for a folder structure
        type = "folder"

        # The number of folder levels below the project's root path to index.
        # 1 indexes only the root's subfolders. Must be 1 or more.
        # Johnny Decimal projects ignore this value and always index
        # areas, categories, and subcategories.
        depth = 3

        # Default configuration values specified above can be overridden here on a per project basis
        # `stopwords`, `ignored_files`, and `match_case_list` in a project combine with the global lists.
        # Every other key replaces the global value.
        # For example: user_terms = ["legal", "invoice"]
```

## Directory Matching

neatfile compares each filename with the folders of the project:

-   It compares the words in the filename with the words in each folder name, down to the configured depth.
-   If capitals join the words of a filename, it also compares each part. For example, `quarterlyBudgetReport` can match a "Budget" folder.
-   If a folder name joins words, it compares the joined word. For example, both `tax returns` and `TaxReturns` match a "TaxReturns" folder better than a "Tax" folder.
-   It uses exact matches and vector similarity. For example, a file with "budget" in its name can match a "Finance" folder.
-   It skips a folder that contains a `.neatfileignore` file, but still compares the folders below it.
-   A link to a folder can receive files, but neatfile does not compare the folders inside it.

To see the folders that files can go to, run `neatfile tree`. The tree shows the extra terms of a folder and the label `ignored`:

```console
$ neatfile tree --project=work
work  ~/work · files can go to 9 folders
├── admin
│   ├── hr  also matches handbook
│   └── legal
├── finance
│   ├── budgets
│   └── invoices
├── ignore-me  ignored
└── marketing
    ├── campaigns
    └── social-media
```

### Customizing Match Behavior

You can influence how files match to directories in two ways:

1. **Using `--term` Flags**: Specify additional matching terms when running a command:

    ```bash
    neatfile sort --project=work --term=legal contract.pdf
    ```

    neatfile also matches folders to "legal", although the filename does not contain that term.

2. **Creating `.neatfile` Files**: Add a `.neatfile` text file to a directory, with more terms that match it:

    ```bash
    # /path/to/work/admin/legal/.neatfile
    contract
    agreement
    nda
    ```

    Write one term on each line. neatfile ignores blank lines and lines that start with `#`, including indented ones.

    A file with one of these terms in its name can then match the `legal` directory.

### Example Scenario

With a project structure like:

```shell
work/
├── admin/
│   ├── hr/
│   │   └── .neatfile # Contains the term "handbook"
│   └── legal/
├── finance/
│   ├── budgets/
│   └── invoices/
├── ignore-me/
│   └── .neatfileignore # Ignore this directory
└── marketing/
    ├── campaigns/
    └── social-media/
```

Configured in config.toml:

```toml
[projects.work]
path = "/path/to/work"
depth = 2
```

If `~/Downloads` contains these three files, `neatfile sort --project=work ~/Downloads` plans these moves:

-   Move `2023_employee_handbook.pdf` to the `hr` directory
-   Move `Q2_budget_forecast.xlsx` to the `budgets` directory
-   Move `new_campaign_assets.zip` to the `campaigns` directory

### Vector matching

Behind the scenes, neatfile uses a language model to find similar terms in a filename and a directory name by comparing their vector embeddings. This is useful for matching terms that are similar but not exactly the same. For example, this will match the term `mockups` with the directory name `mockup` or the term `budget` with the term `finance`.

## Undo

neatfile records each file that `clean`, `sort`, and `process` rename or move. `neatfile undo` moves the files of the last run back to their original paths. Run it again to put back the run before that one.

```bash
# Choose what goes back on a screen
neatfile undo

# Put back every file that can go back, without a review
neatfile undo --yes

# Show what undo will do and change nothing
neatfile undo --dry-run

# List the runs that undo can put back, newest first
neatfile history
```

The undo screen lists the files of the last run. Press `a` to put them back, or `q` to close the screen and change nothing. Press Space to keep a file as it is now. When you then press `a`, that file leaves the undo journal, so undo cannot put it back later.

If a run replaced an existing file and kept a backup, undo also moves the backup back. If another file already has that path, the backup stays where it is and undo shows its path.

Undo never overwrites or deletes a file. In these cases it leaves the file alone and shows the reason:

-   Another file has the original name. Move the other file, then run `neatfile undo` again.
-   The folder of the renamed file is missing, for example because its drive is not connected. Bring the folder back, then run `neatfile undo` again. If the folder is gone, select each waiting file on the undo screen and press Space to let it go. Then press `a` one time to remove all of these files from the journal, so that undo can reach older runs. If many files wait for a folder, it is quicker to bring the folder back.
-   The renamed file is not at its path, but its folder exists. The file leaves the journal, because undo cannot find it.

While files of a run wait for a name or a folder, the next `neatfile undo` works on that run again before it goes to an older one.

Undo knows files only by their path. If you move a file by hand after a run, undo can report it as not found. If you put a different file at the same path, undo can take it for the original and move it.

The journal is at `$XDG_STATE_HOME/neatfile/undo-journal.jsonl`. If `XDG_STATE_HOME` is not set, the journal is at `~/.local/state/neatfile/undo-journal.jsonl`. The `undo_history_runs` setting sets how many runs the journal keeps. If the journal has a line that neatfile cannot read, undo shows the line number. The next change to the journal removes that line.

## Caveats

`neatfile` is built for my own personal use. While this CLI is thoroughly tested, I make no warranties for any data loss or other issues that result from use. Read the review screen before you press `a`, and use `--dry-run` before you use `--yes`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for more information.
