"""Resize and convert images in bulk from the command line.

Uses Pillow. Supports fit, fill and stretch sizing, format conversion,
quality control, recursive folders, dry runs, parallel workers and a
JSON report of what changed.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger("bulk_image_resizer")

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tiff", ".tif"}
FORMAT_BY_EXTENSION = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
    ".bmp": "BMP",
    ".gif": "GIF",
    ".tiff": "TIFF",
    ".tif": "TIFF",
}
EXTENSION_BY_FORMAT = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
    "BMP": ".bmp",
    "GIF": ".gif",
    "TIFF": ".tiff",
}
RESAMPLE_FILTERS = {
    "lanczos": Image.LANCZOS,
    "bicubic": Image.BICUBIC,
    "bilinear": Image.BILINEAR,
    "nearest": Image.NEAREST,
}


@dataclass
class ResizeOptions:
    width: int | None = None
    height: int | None = None
    max_width: int | None = None
    max_height: int | None = None
    scale: float | None = None
    mode: str = "fit"
    output_format: str | None = None
    quality: int = 85
    suffix: str = ""
    overwrite: bool = False
    no_upscale: bool = False
    background: tuple[int, int, int] = (255, 255, 255)
    resample: str = "lanczos"
    keep_exif: bool = False

    def validate(self) -> None:
        if self.mode not in {"fit", "fill", "stretch"}:
            raise ValueError(f"unknown mode: {self.mode}")
        if self.resample not in RESAMPLE_FILTERS:
            raise ValueError(f"unknown resample filter: {self.resample}")
        if not 1 <= self.quality <= 100:
            raise ValueError("quality must be between 1 and 100")
        for name in ("width", "height", "max_width", "max_height"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive")
        if self.scale is not None and self.scale <= 0:
            raise ValueError("scale must be positive")
        if self.output_format is not None:
            fmt = self.output_format.upper()
            if fmt == "JPG":
                fmt = "JPEG"
            if fmt not in EXTENSION_BY_FORMAT:
                raise ValueError(f"unsupported output format: {self.output_format}")
            self.output_format = fmt
        if self.mode in {"fill", "stretch"} and not (self.width and self.height):
            raise ValueError(f"{self.mode} mode needs both --width and --height")


@dataclass
class FileResult:
    source: str
    destination: str | None = None
    status: str = "ok"
    original_size: list[int] | None = None
    new_size: list[int] | None = None
    original_bytes: int = 0
    new_bytes: int = 0
    error: str | None = None


@dataclass
class BatchReport:
    results: list[FileResult] = field(default_factory=list)

    @property
    def succeeded(self) -> int:
        return sum(1 for r in self.results if r.status == "ok")

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if r.status == "error")

    @property
    def skipped(self) -> int:
        return sum(1 for r in self.results if r.status == "skipped")

    @property
    def bytes_saved(self) -> int:
        return sum(r.original_bytes - r.new_bytes for r in self.results if r.status == "ok")

    def to_dict(self) -> dict:
        return {
            "total": len(self.results),
            "succeeded": self.succeeded,
            "failed": self.failed,
            "skipped": self.skipped,
            "bytes_saved": self.bytes_saved,
            "results": [asdict(r) for r in sorted(self.results, key=lambda r: r.source)],
        }


def parse_background(text: str) -> tuple[int, int, int]:
    parts = text.split(",")
    if len(parts) != 3:
        raise argparse.ArgumentTypeError("background must look like 255,255,255")
    try:
        values = tuple(int(p.strip()) for p in parts)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("background values must be integers") from exc
    if any(not 0 <= v <= 255 for v in values):
        raise argparse.ArgumentTypeError("background values must be between 0 and 255")
    return values  # type: ignore[return-value]


def compute_target_size(
    original: tuple[int, int], options: ResizeOptions
) -> tuple[int, int]:
    """Work out the output pixel size for one image."""
    width, height = original
    if options.mode in {"fill", "stretch"}:
        target = (options.width, options.height)  # type: ignore[assignment]
    elif options.scale is not None:
        target = (round(width * options.scale), round(height * options.scale))
    elif options.width and options.height:
        ratio = min(options.width / width, options.height / height)
        target = (round(width * ratio), round(height * ratio))
    elif options.width:
        ratio = options.width / width
        target = (options.width, round(height * ratio))
    elif options.height:
        ratio = options.height / height
        target = (round(width * ratio), options.height)
    else:
        target = (width, height)

    target_w, target_h = target
    if options.max_width and target_w > options.max_width:
        ratio = options.max_width / target_w
        target_w, target_h = options.max_width, round(target_h * ratio)
    if options.max_height and target_h > options.max_height:
        ratio = options.max_height / target_h
        target_w, target_h = round(target_w * ratio), options.max_height
    if options.no_upscale:
        target_w = min(target_w, width)
        target_h = min(target_h, height)
    return (max(1, target_w), max(1, target_h))


def find_images(inputs: list[Path], recursive: bool = False) -> list[Path]:
    found: list[Path] = []
    for item in inputs:
        if item.is_dir():
            pattern = "**/*" if recursive else "*"
            found.extend(
                p for p in sorted(item.glob(pattern))
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
            )
        elif item.is_file():
            if item.suffix.lower() in SUPPORTED_EXTENSIONS:
                found.append(item)
            else:
                logger.warning("skipping unsupported file: %s", item)
        else:
            logger.warning("input not found: %s", item)
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in found:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique


def destination_for(
    source: Path,
    output_dir: Path | None,
    options: ResizeOptions,
    base_dir: Path | None = None,
) -> Path:
    fmt = options.output_format or FORMAT_BY_EXTENSION[source.suffix.lower()]
    extension = EXTENSION_BY_FORMAT[fmt]
    name = f"{source.stem}{options.suffix}{extension}"
    if output_dir is None:
        return source.with_name(name)
    if base_dir is not None:
        try:
            relative = source.resolve().relative_to(base_dir.resolve())
            return output_dir / relative.parent / name
        except ValueError:
            pass
    return output_dir / name


def unique_destination(path: Path, overwrite: bool, source: Path) -> Path:
    if overwrite:
        return path
    if path.resolve() == source.resolve():
        candidate = path.with_name(f"{path.stem}_resized{path.suffix}")
        return unique_destination(candidate, overwrite, source)
    if not path.exists():
        return path
    counter = 1
    while True:
        candidate = path.with_name(f"{path.stem}_{counter}{path.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def prepare_for_format(
    image: Image.Image, fmt: str, background: tuple[int, int, int]
) -> Image.Image:
    if fmt in {"JPEG", "BMP"}:
        if image.mode in {"RGBA", "LA", "P"}:
            rgba = image.convert("RGBA")
            flattened = Image.new("RGB", rgba.size, background)
            flattened.paste(rgba, mask=rgba.split()[-1])
            return flattened
        if image.mode != "RGB":
            return image.convert("RGB")
    if fmt == "GIF" and image.mode not in {"P", "L"}:
        return image.convert("P", palette=Image.ADAPTIVE)
    return image


def resize_image(image: Image.Image, options: ResizeOptions) -> Image.Image:
    resample = RESAMPLE_FILTERS[options.resample]
    target = compute_target_size(image.size, options)
    if options.mode == "fill":
        return ImageOps.fit(image, target, method=resample)
    if target == image.size:
        return image.copy()
    return image.resize(target, resample)


def process_one(
    source: Path,
    output_dir: Path | None,
    options: ResizeOptions,
    dry_run: bool = False,
    base_dir: Path | None = None,
) -> FileResult:
    result = FileResult(source=str(source))
    try:
        result.original_bytes = source.stat().st_size
    except OSError as exc:
        result.status = "error"
        result.error = str(exc)
        return result
    destination = unique_destination(
        destination_for(source, output_dir, options, base_dir),
        options.overwrite,
        source,
    )
    result.destination = str(destination)
    try:
        with Image.open(source) as opened:
            opened.load()
            image = ImageOps.exif_transpose(opened)
            exif = image.info.get("exif") if options.keep_exif else None
            result.original_size = list(image.size)
            resized = resize_image(image, options)
            result.new_size = list(resized.size)
            if dry_run:
                result.status = "skipped"
                result.new_bytes = 0
                return result
            fmt = options.output_format or FORMAT_BY_EXTENSION[source.suffix.lower()]
            prepared = prepare_for_format(resized, fmt, options.background)
            destination.parent.mkdir(parents=True, exist_ok=True)
            save_kwargs: dict = {}
            if fmt in {"JPEG", "WEBP"}:
                save_kwargs["quality"] = options.quality
            if fmt == "JPEG":
                save_kwargs["optimize"] = True
                save_kwargs["progressive"] = True
            if fmt == "PNG":
                save_kwargs["optimize"] = True
            if exif and fmt in {"JPEG", "WEBP", "TIFF"}:
                save_kwargs["exif"] = exif
            prepared.save(destination, format=fmt, **save_kwargs)
        result.new_bytes = destination.stat().st_size
        logger.info(
            "%s -> %s (%sx%s to %sx%s)",
            source.name,
            destination.name,
            result.original_size[0],
            result.original_size[1],
            result.new_size[0],
            result.new_size[1],
        )
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        result.status = "error"
        result.error = f"{type(exc).__name__}: {exc}"
        logger.error("failed on %s: %s", source, result.error)
    return result


def process_batch(
    sources: list[Path],
    output_dir: Path | None,
    options: ResizeOptions,
    dry_run: bool = False,
    workers: int = 1,
    base_dir: Path | None = None,
) -> BatchReport:
    options.validate()
    report = BatchReport()
    if workers <= 1 or len(sources) <= 1:
        for source in sources:
            report.results.append(
                process_one(source, output_dir, options, dry_run, base_dir)
            )
        return report
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(process_one, s, output_dir, options, dry_run, base_dir): s
            for s in sources
        }
        for future in as_completed(futures):
            report.results.append(future.result())
    return report


def load_config(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("config file must contain a JSON object")
    allowed = set(ResizeOptions.__dataclass_fields__)
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f"unknown config keys: {', '.join(sorted(unknown))}")
    if "background" in data:
        data["background"] = tuple(data["background"])
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bulk-image-resizer",
        description="Resize and convert a folder of images with Pillow.",
    )
    parser.add_argument("inputs", nargs="+", type=Path, help="Image files or folders")
    parser.add_argument("-o", "--output", type=Path, help="Output folder")
    parser.add_argument("--width", type=int, help="Target width in pixels")
    parser.add_argument("--height", type=int, help="Target height in pixels")
    parser.add_argument("--max-width", type=int, help="Cap the output width")
    parser.add_argument("--max-height", type=int, help="Cap the output height")
    parser.add_argument("--scale", type=float, help="Scale factor, for example 0.5")
    parser.add_argument(
        "--mode", choices=["fit", "fill", "stretch"], default="fit",
        help="fit keeps aspect, fill center crops, stretch ignores aspect",
    )
    parser.add_argument(
        "--format", dest="output_format",
        choices=["jpeg", "jpg", "png", "webp", "bmp", "gif", "tiff"],
        help="Convert every image to this format",
    )
    parser.add_argument("--quality", type=int, default=85, help="JPEG/WebP quality 1-100")
    parser.add_argument("--suffix", default="", help="Text added to output file names")
    parser.add_argument("--overwrite", action="store_true", help="Replace existing outputs")
    parser.add_argument("--no-upscale", action="store_true", help="Never enlarge an image")
    parser.add_argument(
        "--background", type=parse_background, default=(255, 255, 255),
        help="Background for transparency flattened to JPEG, as R,G,B",
    )
    parser.add_argument(
        "--resample", choices=sorted(RESAMPLE_FILTERS), default="lanczos",
        help="Resampling filter",
    )
    parser.add_argument("--keep-exif", action="store_true", help="Keep EXIF data in output")
    parser.add_argument("-r", "--recursive", action="store_true", help="Search subfolders")
    parser.add_argument("--dry-run", action="store_true", help="List planned work, write nothing")
    parser.add_argument("--workers", type=int, default=1, help="Parallel worker threads")
    parser.add_argument("--config", type=Path, help="JSON config file with option values")
    parser.add_argument("--report", type=Path, help="Write a JSON report to this path")
    parser.add_argument("--log-file", type=Path, help="Also write log lines to this file")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show per file log lines")
    return parser


def options_from_args(args: argparse.Namespace) -> ResizeOptions:
    values: dict = {}
    if args.config:
        values.update(load_config(args.config))
    cli_values = {
        "width": args.width,
        "height": args.height,
        "max_width": args.max_width,
        "max_height": args.max_height,
        "scale": args.scale,
        "mode": args.mode,
        "output_format": args.output_format,
        "quality": args.quality,
        "suffix": args.suffix,
        "overwrite": args.overwrite,
        "no_upscale": args.no_upscale,
        "background": args.background,
        "resample": args.resample,
        "keep_exif": args.keep_exif,
    }
    defaults = {"mode": "fit", "quality": 85, "suffix": "", "background": (255, 255, 255),
                "resample": "lanczos"}
    for key, value in cli_values.items():
        if value is None or value is False:
            continue
        if key in defaults and value == defaults[key] and key in values:
            continue
        values[key] = value
    options = ResizeOptions(**values)
    options.validate()
    return options


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if args.log_file:
        handlers.append(logging.FileHandler(args.log_file, encoding="utf-8"))
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(message)s",
        handlers=handlers,
    )
    try:
        options = options_from_args(args)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    sources = find_images(args.inputs, recursive=args.recursive)
    if not sources:
        print("error: no supported images found", file=sys.stderr)
        return 2
    base_dir = args.inputs[0] if len(args.inputs) == 1 and args.inputs[0].is_dir() else None
    report = process_batch(
        sources, args.output, options,
        dry_run=args.dry_run, workers=max(1, args.workers), base_dir=base_dir,
    )
    for result in sorted(report.results, key=lambda r: r.source):
        if result.status == "error":
            print(f"ERROR {result.source}: {result.error}")
        elif args.dry_run:
            print(
                f"DRY RUN {result.source} -> {result.destination} "
                f"{result.original_size} to {result.new_size}"
            )
        else:
            print(
                f"OK {result.source} -> {result.destination} "
                f"{result.original_size} to {result.new_size}, "
                f"{result.original_bytes} to {result.new_bytes} bytes"
            )
    print(
        f"Done: {report.succeeded} written, {report.skipped} skipped, "
        f"{report.failed} failed, {report.bytes_saved} bytes saved."
    )
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8"
        )
        print(f"Report written to {args.report}")
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
