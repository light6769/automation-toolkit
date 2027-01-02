# Bulk Image Resizer

A command line tool that resizes and converts a folder of images in one run. It uses Pillow for image handling.

## What it does

- Takes image files or folders as input, with `-r` to include subfolders. Output keeps the same subfolder layout.
- Sizes by `--width`, `--height`, both, `--scale`, or caps with `--max-width` and `--max-height`.
- Three modes: `fit` keeps the aspect ratio inside the target box, `fill` center crops to the exact size, `stretch` sets the exact size and ignores aspect.
- Converts between JPEG, PNG, WebP, BMP, GIF and TIFF with `--format`.
- Sets JPEG and WebP quality with `--quality` (1 to 100, default 85).
- Applies EXIF orientation before resizing, so phone photos come out the right way up. EXIF data is dropped from output unless `--keep-exif` is passed.
- Flattens transparency onto a background color when converting to JPEG or BMP. Set it with `--background R,G,B` (default white).
- `--no-upscale` stops small images from being enlarged.
- `--dry-run` prints the planned output size for each file and writes nothing.
- `--workers N` processes files in parallel threads.
- `--report report.json` writes a JSON summary with per file sizes, byte counts and errors.
- `--config config.json` loads option values from a JSON file. Command line flags override the file.
- Existing output files are not replaced unless `--overwrite` is passed. Without it, a number is added to the file name. A source file is never overwritten in place without `--overwrite`.
- Corrupt or unsupported files are reported as errors and the rest of the batch still runs. The exit code is 1 if any file failed, 2 for bad input or options.

## Install

```bash
pip install -r requirements.txt
```

## Usage

Resize every image in a folder to 800 px wide, keeping aspect:

```bash
python bulk_image_resizer.py photos/ -o resized/ --width 800
```

Convert to WebP at quality 80, including subfolders, with a report:

```bash
python bulk_image_resizer.py photos/ -o web/ -r --width 1200 --format webp --quality 80 --report report.json
```

Make exact 400x400 thumbnails by center cropping:

```bash
python bulk_image_resizer.py photos/ -o thumbs/ --width 400 --height 400 --mode fill
```

Halve the size of two files and preview first:

```bash
python bulk_image_resizer.py a.jpg b.png --scale 0.5 --suffix _half --dry-run
```

Use a config file (see `config.example.json`):

```bash
python bulk_image_resizer.py photos/ -o resized/ --config config.json
```

Run `python bulk_image_resizer.py --help` for the full option list.

## Example output

```text
OK photos/logo.png -> resized/logo.webp [800, 800] to [400, 400], 4289 to 418 bytes
OK photos/photo.jpg -> resized/photo.webp [1600, 900] to [400, 225], 23430 to 254 bytes
Done: 2 written, 0 skipped, 0 failed, 27047 bytes saved.
```

## Tests

52 tests cover sizing maths, option validation, file discovery, naming, format conversion, transparency handling, dry runs, corrupt files, parallel runs, config loading and the command line.

```bash
pip install pytest
python -m pytest -q
```

## Limits

- Animated GIF and multi page TIFF files are saved as a single frame.
- EXIF orientation is applied, but other metadata such as GPS is dropped unless `--keep-exif` is used, and even then only formats that support EXIF keep it.
- Color profiles (ICC) are not copied to the output.
- Very large images are loaded fully into memory, one per worker thread.
