import json

import pytest
from PIL import Image

from bulk_image_resizer import (
    ResizeOptions,
    compute_target_size,
    destination_for,
    find_images,
    load_config,
    main,
    parse_background,
    prepare_for_format,
    process_batch,
    process_one,
    resize_image,
    unique_destination,
)


def make_image(path, size=(400, 200), color=(200, 40, 40), mode="RGB"):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new(mode, size, color).save(path)
    return path


# Sizing maths

def test_fit_width_keeps_aspect():
    assert compute_target_size((400, 200), ResizeOptions(width=100)) == (100, 50)


def test_fit_height_keeps_aspect():
    assert compute_target_size((400, 200), ResizeOptions(height=50)) == (100, 50)


def test_fit_both_uses_smaller_ratio():
    assert compute_target_size((400, 200), ResizeOptions(width=100, height=100)) == (100, 50)


def test_scale_half():
    assert compute_target_size((401, 201), ResizeOptions(scale=0.5)) == (200, 100)


def test_no_size_keeps_original():
    assert compute_target_size((320, 240), ResizeOptions()) == (320, 240)


def test_max_width_caps_output():
    opts = ResizeOptions(width=800, max_width=200)
    assert compute_target_size((400, 200), opts) == (200, 100)


def test_max_height_caps_output():
    opts = ResizeOptions(max_height=50)
    assert compute_target_size((400, 200), opts) == (100, 50)


def test_no_upscale_blocks_enlarging():
    opts = ResizeOptions(width=800, no_upscale=True)
    assert compute_target_size((400, 200), opts) == (400, 200)


def test_stretch_uses_exact_size():
    opts = ResizeOptions(width=100, height=100, mode="stretch")
    assert compute_target_size((400, 200), opts) == (100, 100)


def test_fill_uses_exact_size():
    opts = ResizeOptions(width=100, height=100, mode="fill")
    assert compute_target_size((400, 200), opts) == (100, 100)


def test_tiny_scale_stays_at_least_one_pixel():
    assert compute_target_size((10, 10), ResizeOptions(scale=0.01)) == (1, 1)


# Option validation

@pytest.mark.parametrize(
    "kwargs",
    [
        {"quality": 0},
        {"quality": 101},
        {"width": 0},
        {"height": -5},
        {"scale": 0},
        {"mode": "bogus"},
        {"resample": "bogus"},
        {"output_format": "svg"},
        {"mode": "fill", "width": 100},
        {"mode": "stretch", "height": 100},
    ],
)
def test_invalid_options_rejected(kwargs):
    with pytest.raises(ValueError):
        ResizeOptions(**kwargs).validate()


def test_jpg_format_normalised():
    opts = ResizeOptions(output_format="jpg")
    opts.validate()
    assert opts.output_format == "JPEG"


def test_parse_background():
    assert parse_background("10, 20,30") == (10, 20, 30)


@pytest.mark.parametrize("text", ["255,255", "a,b,c", "300,0,0"])
def test_parse_background_rejects_bad_input(text):
    with pytest.raises(Exception):
        parse_background(text)


# Finding and naming files

def test_find_images_in_folder(tmp_path):
    make_image(tmp_path / "a.png")
    make_image(tmp_path / "b.jpg")
    (tmp_path / "notes.txt").write_text("hi")
    found = find_images([tmp_path])
    assert [p.name for p in found] == ["a.png", "b.jpg"]


def test_find_images_recursive(tmp_path):
    make_image(tmp_path / "a.png")
    make_image(tmp_path / "sub" / "b.png")
    assert len(find_images([tmp_path])) == 1
    assert len(find_images([tmp_path], recursive=True)) == 2


def test_find_images_deduplicates(tmp_path):
    path = make_image(tmp_path / "a.png")
    assert find_images([tmp_path, path]) == [path]


def test_find_images_missing_input(tmp_path):
    assert find_images([tmp_path / "nope"]) == []


def test_destination_uses_suffix_and_format(tmp_path):
    source = tmp_path / "photo.png"
    opts = ResizeOptions(suffix="_small", output_format="JPEG")
    opts.validate()
    assert destination_for(source, tmp_path / "out", opts).name == "photo_small.jpg"


def test_destination_keeps_subfolder(tmp_path):
    source = tmp_path / "in" / "sub" / "photo.png"
    dest = destination_for(source, tmp_path / "out", ResizeOptions(), base_dir=tmp_path / "in")
    assert dest == tmp_path / "out" / "sub" / "photo.png"


def test_unique_destination_avoids_existing(tmp_path):
    source = make_image(tmp_path / "a.png")
    taken = make_image(tmp_path / "out.png")
    assert unique_destination(taken, False, source).name == "out_1.png"
    assert unique_destination(taken, True, source) == taken


def test_unique_destination_avoids_source_itself(tmp_path):
    source = make_image(tmp_path / "a.png")
    assert unique_destination(source, False, source).name == "a_resized.png"


# Image handling

def test_resize_image_fit():
    image = Image.new("RGB", (400, 200))
    assert resize_image(image, ResizeOptions(width=100)).size == (100, 50)


def test_resize_image_fill_crops_to_exact():
    image = Image.new("RGB", (400, 200), (10, 20, 30))
    assert resize_image(image, ResizeOptions(width=100, height=100, mode="fill")).size == (100, 100)


def test_prepare_rgba_for_jpeg_flattens_on_background():
    image = Image.new("RGBA", (10, 10), (255, 0, 0, 0))
    prepared = prepare_for_format(image, "JPEG", (0, 0, 255))
    assert prepared.mode == "RGB"
    assert prepared.getpixel((0, 0)) == (0, 0, 255)


def test_prepare_png_keeps_alpha():
    image = Image.new("RGBA", (10, 10), (255, 0, 0, 128))
    assert prepare_for_format(image, "PNG", (255, 255, 255)).mode == "RGBA"


# Processing files

def test_process_one_writes_resized_copy(tmp_path):
    source = make_image(tmp_path / "in" / "a.png", (400, 200))
    result = process_one(source, tmp_path / "out", ResizeOptions(width=100))
    assert result.status == "ok"
    assert result.new_size == [100, 50]
    with Image.open(result.destination) as saved:
        assert saved.size == (100, 50)


def test_process_one_converts_png_to_jpeg(tmp_path):
    source = make_image(tmp_path / "a.png", (200, 100), (255, 0, 0, 128), mode="RGBA")
    result = process_one(source, tmp_path / "out", ResizeOptions(output_format="JPEG"))
    assert result.destination.endswith(".jpg")
    with Image.open(result.destination) as saved:
        assert saved.format == "JPEG"
        assert saved.mode == "RGB"


def test_process_one_dry_run_writes_nothing(tmp_path):
    source = make_image(tmp_path / "a.png")
    result = process_one(source, tmp_path / "out", ResizeOptions(width=100), dry_run=True)
    assert result.status == "skipped"
    assert not (tmp_path / "out").exists()


def test_process_one_corrupt_file_reports_error(tmp_path):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    result = process_one(bad, tmp_path / "out", ResizeOptions(width=100))
    assert result.status == "error"
    assert result.error


def test_process_batch_counts_and_report(tmp_path):
    make_image(tmp_path / "in" / "a.png", (400, 200))
    make_image(tmp_path / "in" / "b.png", (200, 200))
    (tmp_path / "in" / "bad.png").write_bytes(b"nope")
    sources = find_images([tmp_path / "in"])
    report = process_batch(sources, tmp_path / "out", ResizeOptions(width=100))
    assert report.succeeded == 2
    assert report.failed == 1
    data = report.to_dict()
    assert data["total"] == 3
    json.dumps(data)


def test_process_batch_parallel(tmp_path):
    for i in range(6):
        make_image(tmp_path / "in" / f"{i}.png", (300, 150))
    sources = find_images([tmp_path / "in"])
    report = process_batch(sources, tmp_path / "out", ResizeOptions(width=60), workers=3)
    assert report.succeeded == 6
    assert len(list((tmp_path / "out").glob("*.png"))) == 6


def test_recursive_batch_keeps_subfolders(tmp_path):
    make_image(tmp_path / "in" / "top.png")
    make_image(tmp_path / "in" / "sub" / "deep.png")
    sources = find_images([tmp_path / "in"], recursive=True)
    report = process_batch(
        sources, tmp_path / "out", ResizeOptions(width=50), base_dir=tmp_path / "in"
    )
    assert report.succeeded == 2
    assert (tmp_path / "out" / "sub" / "deep.png").exists()


# Config and CLI

def test_load_config(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"width": 800, "quality": 70, "background": [0, 0, 0]}))
    values = load_config(config)
    assert values["width"] == 800
    assert values["background"] == (0, 0, 0)


def test_load_config_rejects_unknown_keys(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"widht": 800}))
    with pytest.raises(ValueError):
        load_config(config)


def test_cli_end_to_end(tmp_path, capsys):
    make_image(tmp_path / "in" / "a.jpg", (800, 400))
    report_path = tmp_path / "report.json"
    code = main([
        str(tmp_path / "in"), "-o", str(tmp_path / "out"),
        "--width", "200", "--format", "webp", "--report", str(report_path),
    ])
    assert code == 0
    assert (tmp_path / "out" / "a.webp").exists()
    data = json.loads(report_path.read_text())
    assert data["succeeded"] == 1
    assert "Done: 1 written" in capsys.readouterr().out


def test_cli_dry_run(tmp_path, capsys):
    make_image(tmp_path / "in" / "a.png")
    code = main([str(tmp_path / "in"), "-o", str(tmp_path / "out"),
                 "--width", "100", "--dry-run"])
    assert code == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


def test_cli_no_images_returns_2(tmp_path):
    assert main([str(tmp_path)]) == 2


def test_cli_bad_quality_returns_2(tmp_path):
    make_image(tmp_path / "a.png")
    assert main([str(tmp_path), "--quality", "500"]) == 2


def test_cli_config_file(tmp_path):
    make_image(tmp_path / "in" / "a.png", (400, 200))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"width": 100, "suffix": "_small"}))
    code = main([str(tmp_path / "in"), "-o", str(tmp_path / "out"),
                 "--config", str(config)])
    assert code == 0
    assert (tmp_path / "out" / "a_small.png").exists()
