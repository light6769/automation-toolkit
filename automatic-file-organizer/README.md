# Automatic File Organizer

A command-line tool that sorts a messy folder into tidy subfolders —
by category, by extension, or by modification date. Every run can be
previewed with `--dry-run` first, and a real run writes an undo log so
the whole batch can be reversed with one command.

## Features

- **Three modes**: `category` (Images, Documents, Audio, Video,
  Archives, Code, Installers, Other), `extension` (one folder per
  file type), and `date` (`YYYY/MM` by last modified time)
- **Dry-run preview** — see every planned move and a per-folder
  summary before anything changes
- **Undo log** — each real run records every move to
  `.organizer-undo.json`; `undo` puts everything back and reports
  anything it could not restore instead of overwriting
- **Never overwrites**: name clashes get a ` (1)`, ` (2)` … suffix,
  both against files already on disk and against other files in the
  same batch
- **Safe defaults**: hidden files, symlinks, and subfolders are
  skipped (`--include-hidden` / `--recursive` to opt in), files
  already in their destination are left alone, and the undo log
  itself is never moved — so re-running is a no-op
- No dependencies — Python 3 standard library only
- 29 unit tests covering planning, collisions, apply/undo, and the CLI

## Usage

```bash
# Preview what would happen to your Downloads folder
python3 file_organizer.py organize ~/Downloads --dry-run

# Do it for real (category mode is the default)
python3 file_organizer.py organize ~/Downloads

# Other modes
python3 file_organizer.py organize ~/Downloads --mode extension
python3 file_organizer.py organize ~/Photos --mode date --recursive

# Changed your mind? Reverse the last run
python3 file_organizer.py undo ~/Downloads/.organizer-undo.json

# See which extensions go where
python3 file_organizer.py categories
```

Example session:

```text
$ python3 file_organizer.py organize ~/Downloads --dry-run
  backup.zip -> Archives/backup.zip
  mystery.xyz -> Other/mystery.xyz
  notes.txt -> Documents/notes.txt
  photo.jpg -> Images/photo.jpg
  report.pdf -> Documents/report.pdf
  script.py -> Code/script.py
  song.mp3 -> Audio/song.mp3

Dry run: 7 file(s) would move (Archives: 1, Audio: 1, Code: 1, Documents: 2, Images: 1, Other: 1).
Nothing was changed. Re-run without --dry-run to apply.
```

## Commands

| Command | Description |
|---|---|
| `organize PATH [--mode category\|extension\|date] [--dry-run] [--recursive] [--include-hidden] [--log PATH]` | Sort a folder |
| `undo LOG` | Reverse a previous run from its undo log |
| `categories` | List the category → extension mapping |

## Run the tests

```bash
python3 -m unittest -v
```

## Requirements

- Python 3.10+
- No external packages

## Author

**light6769** — GitHub: [@light6769](https://github.com/light6769)

## License

This project is licensed under the MIT License. See the [LICENSE](../LICENSE) file for details.
