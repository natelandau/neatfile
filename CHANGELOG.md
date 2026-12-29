## v7.0.0 (2026-12-29)

### BREAKING CHANGE

- in a terminal, clean, sort, and process open the review screen and change files only after you press Enter. To apply the changes without the screen, add --yes. If neatfile cannot read keys from the terminal, it changes nothing and exits with code 1. The --force and --confirm options are removed. When the output goes to a file or a pipe, neatfile prints one line for each changed file: the old path, a tab, and the new path. A tab, a line break, or a backslash in a path prints as an escape, such as \t. Messages and errors go to standard error. undo also shows a screen first, and needs --yes when there is no terminal. undo --dry-run exits with code 1 if a file cannot go back. A failed move exits with code 1, not 0. An invalid --date value, an empty file name, and --depth 0 are usage errors and exit with code 2. --date and --date-only need a date format, and without one neatfile stops with code 1.

### Feat

- **review**: set options for each file on the screen (#161)
- **review**: choose the name, date, and project per file (#159)
- **review**: clean files without choosing a project (#158)
- **cli**: choose a project for each file (#157)
- **cli**: approve every change on one review screen (#155)

### Fix

- **dates**: read digit-only dates in date_format order (#163)
- **sort**: match filenames whose words are joined (#162)
- **cli**: search a linked folder named in the command (#160)

## v6.0.0 (2026-11-25)

### BREAKING CHANGE

- runs of 4 to 7 digits, such as 120524, are
no longer read as dates. Set short_digit_dates = true to read
them. Digit runs that date_format itself writes are always
read.
- a project that sets `depth` indexes one level
fewer than before. Add 1 to the value to keep the same
folders. The default rises from 2 to 3, so projects that do
not set `depth` are unchanged. `depth = 0` is now a
configuration error.

### Feat

- **clean**: date undated files from their metadata (#152)
- **clean**: upgrade date detection to datefind 1.0.1 (#149)
- **undo**: add an undo journal and neatfile undo (#146)
- **clean**: show each cleaning step at -v
- **clean**: use filename stopwords and fix cleaning bugs (#144)

### Fix

- **clean**: keep new filenames valid on every platform (#150)
- **file**: keep dotted names whole, skip same-folder moves (#148)
- **project**: rework project folder indexing and depth (#147)
- **clean**: keep possessives as one word (#145)
- **cli**: exit with an error when a prompt gets no input

### Refactor

- **clean**: plan names without touching the file
- **config**: replace dynaconf with typed settings (#143)
- **types**: fix issues flagged by ty

### Perf

- **move**: rename instead of copy on the same filesystem (#151)

## v5.1.0 (2026-09-04)

### Feat

- **sort**: replace spacy with static word embeddings (#134)

### Fix

- **clean**: honor overwrite_existing from the configuration file
- **cli**: count each file once in the confirmation table total
- **sort**: verify the similarity model download is complete
- **sort**: skip files with no folder match instead of aborting
- **cli**: drop the unused full_tree option from settings
- **clean**: use file birth time for the fallback date
- **clean**: rename files that differ only by letter case
- **clean**: keep compound extensions like .tar.gz whole
- **clean**: preserve non-ASCII letters in filenames
- **clean**: make split_words gate camelCase splitting

### Refactor

- **folder**: derive JD name and number from the type pattern

### Perf

- **sort**: score every folder with one matrix product per file
- **clean**: walk directories once when searching for files
- **cli**: cut startup time by dropping inflect and deferring imports

## v5.0.1 (2026-06-19)

### Fix

- **deps**: fix upstream error with missing click package

## v5.0.0 (2026-05-07)

### Feat

- **build**: drop support for python <3.12

## v4.2.2 (2026-04-22)

### Fix

- **deps**: download spacy model at runtime (#124)

## v4.2.1 (2026-04-21)

### Fix

- **deps**: move spacy wheel URL to uv.sources (#123)

## v4.2.0 (2026-04-21)

### Feat

- **deps**: bundle spaCy en_core_web_md model (#122)
- **config**: combine global and project specific lists (#116)

## v4.1.0 (2025-08-09)

### Feat

- support `.neatfileignore` files (#115)

## v4.0.0 (2025-05-28)

### BREAKING CHANGE

- `date_region` configuration value renamed to `date_first` with possible values of "day", "month", "year"

### Feat

- support python 3.13 (#111)
- use datefind library for finding dates in text (#110)

### Fix

- improve behavior when writing to existing files (#108)

## v3.0.6 (2025-04-27)

### Fix

- download language model on first run (#106)

## v3.0.5 (2025-04-27)

### Fix

- include spacy model in build (#105)

## v3.0.4 (2025-04-27)

### Fix

- fix error finding python executable

## v3.0.3 (2025-04-27)

### Fix

- add neatfile version to trace output

## v3.0.2 (2025-04-27)

### Fix

- drop support for python v3.13 (#104)

## v3.0.1 (2025-04-27)

### Fix

- download spacy language model on first run (#103)

## v3.0.0 (2025-04-27)

### BREAKING CHANGE

- New package name and new cli interface

### Feat

- rename to neatfile and refactor cli (#101)

## v2.0.1 (2025-01-13)

### Fix

- correctly compute last month in January (#99)

## v2.0.0 (2024-11-21)

### BREAKING CHANGE

- new location for configuration file `~/.config/jdfile/config.toml`

### Feat

- use XDG spec for configuration files (#95)
- add `--format-dates/--no-format-dates` option (#90)
- support non-johnnydecimal project structures (#89)

### Refactor

- migrate to uv (#93)
- use inflect package for pluralization (#59)

## v1.1.5 (2023-05-14)

### Fix

-   `--separator` no longer contains NoneType to avoid error printing help

## v1.1.4 (2023-03-31)

### Fix

-   `last month` defaults to day 1

## v1.1.3 (2023-03-26)

### Fix

-   improve edge case management when inserting strings
-   usage alerts use console width

## v1.1.2 (2023-02-28)

### Fix

-   log messages no longer bold
-   filter files by regex
-   gracefully handle invalid date exceptions
-   improve instructions in default configuration file

## v1.1.1 (2023-02-27)

### Fix

-   respect verbosity in file lists

### Refactor

-   improve handling of files without matching folders

## v1.1.0 (2023-02-26)

### Feat

-   add `--organize`, `--no-organize` to control filing into a project

### Fix

-   improve error handling with invalid path to project
-   **stopwords**: keep stopwords when combined with numbers

## v1.0.0 (2023-02-26)

### Refactor

-   full rewrite (#33)
-   refactor alerts
-   **package**: renamge package from `filemanager` to `jdfile`

## v0.4.7 (2022-11-19)

### Fix

-   use correct package name for logfile

### Refactor

-   remove unnecessary `else` and `elif` statements

## v0.4.6 (2022-10-08)

### Fix

-   **cli**: Bypass Typer when validating specified configuration files

## v0.4.5 (2022-09-27)

### Fix

-   **clean**: do not strip separators from dates in YYYY-MM-DD at beginning of filename

## v0.4.4 (2022-09-26)

### Fix

-   **organize**: fix for not showing relative path to target folder

## v0.4.3 (2022-09-25)

### Fix

-   **organize**: show paths relative to project root

## v0.4.2 (2022-09-23)

### Fix

-   **stopwords**: remove numbers from stopwords list
-   **clean**: specify a date for a file with --date
-   **organize**: fix display of progress bar when selecting multiple folders
-   **stopwords**: make less restrictive
-   **organize**: don't clean files without a matching folder

### Refactor

-   simplify counting files with changes
-   refactor filenames and function locations

## v0.4.1 (2022-09-20)

### Fix

-   **clean**: add progress bar
-   **clean**: retain camelcase words specified in config file 'match_case'

## v0.4.0 (2022-09-19)

### Feat

-   **cli**: add -split-words to split camelCase into separate words
-   **cli**: add --filter-correct option
-   add --depth option
-   **clean**: matching casing for specified words
-   display output in tables, allow iterating over multiple files

### Fix

-   **logging**: add trace level logs
-   break folder names into individual words
-   **stopwords**: remove 'org', 'points', 'sr', and 'project'
-   don't show diff if no changes
-   don't ask for user input when no changes
-   **clean**: ignore files named .jdfile

### Refactor

-   **logging**: date matching to TRACE
-   remove unnecessary functions

## v0.3.0 (2022-09-12)

### Feat

-   **organize**: file directly to a specified --number
-   **organize**: add skip and abort to organize options

### Fix

-   **organize**: correctly escape variable name
-   correctly filter ignored files

## v0.2.0 (2022-09-11)

### Feat

-   **organize**: confirm move if single folder found
-   **organize**: print matching terms

### Fix

-   **config**: remove non-standard config file locations
-   fix error when no ignored_files specified

## v0.1.1 (2022-09-11)

### Refactor

-   **organize**: refactor building project folder lists
-   rename cabinets to projects

## v0.1.0 (2022-09-09)

### Feat

-   **options**: Add `--version` flag to print version number and then exit
-   Organize files into johnny decimal folders

## v0.0.2 (2022-09-04)

### Fix

-   default to clean filenames

## v0.0.1 (2022-09-04)

### Fix

-   don't overwrite files when names unchanged
-   replace files
-   initial clean command
