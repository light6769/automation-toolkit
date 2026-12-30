import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path

from file_organizer import (
    apply_moves,
    category_for,
    destination_folder,
    main,
    plan_moves,
    summarise,
    undo,
    unique_destination,
    write_undo_log,
)


class OrganizerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, name, content="x"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()


class CategoryTests(OrganizerTestCase):
    def test_known_extensions(self):
        self.assertEqual(category_for(Path("photo.JPG")), "Images")
        self.assertEqual(category_for(Path("report.pdf")), "Documents")
        self.assertEqual(category_for(Path("song.mp3")), "Audio")
        self.assertEqual(category_for(Path("clip.mp4")), "Video")
        self.assertEqual(category_for(Path("backup.zip")), "Archives")
        self.assertEqual(category_for(Path("script.py")), "Code")

    def test_unknown_and_extensionless_go_to_other(self):
        self.assertEqual(category_for(Path("data.xyz")), "Other")
        self.assertEqual(category_for(Path("README")), "Other")

    def test_destination_folder_modes(self):
        photo = self.make("a.png")
        self.assertEqual(destination_folder(self.root, photo, "category"),
                         self.root / "Images")
        self.assertEqual(destination_folder(self.root, photo, "extension"),
                         self.root / "png")
        no_ext = self.make("LICENSE")
        self.assertEqual(destination_folder(self.root, no_ext, "extension"),
                         self.root / "no-extension")

    def test_destination_folder_date_mode(self):
        old = self.make("old.txt")
        stamp = datetime(2024, 3, 15, 12, 0).timestamp()
        os.utime(old, (stamp, stamp))
        self.assertEqual(destination_folder(self.root, old, "date"),
                         self.root / "2024" / "03")

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ValueError):
            destination_folder(self.root, self.make("a.txt"), "size")
        with self.assertRaises(ValueError):
            plan_moves(self.root, mode="size")


class PlanningTests(OrganizerTestCase):
    def test_plan_groups_by_category(self):
        self.make("a.jpg"); self.make("b.pdf"); self.make("c.mp3")
        moves = plan_moves(self.root)
        destinations = {m.destination.relative_to(self.root).as_posix()
                        for m in moves}
        self.assertEqual(destinations,
                         {"Images/a.jpg", "Documents/b.pdf", "Audio/c.mp3"})

    def test_plan_does_not_touch_filesystem(self):
        self.make("a.jpg")
        plan_moves(self.root)
        self.assertTrue((self.root / "a.jpg").exists())
        self.assertFalse((self.root / "Images").exists())

    def test_already_organised_files_are_skipped(self):
        self.make("Images/a.jpg")
        self.assertEqual(plan_moves(self.root, recursive=True), [])

    def test_hidden_files_skipped_by_default(self):
        self.make(".secret.txt"); self.make("visible.txt")
        names = {m.source.name for m in plan_moves(self.root)}
        self.assertEqual(names, {"visible.txt"})
        names = {m.source.name
                 for m in plan_moves(self.root, include_hidden=True)}
        self.assertEqual(names, {".secret.txt", "visible.txt"})

    def test_subfolders_ignored_unless_recursive(self):
        self.make("nested/deep.jpg"); self.make("top.jpg")
        self.assertEqual([m.source.name for m in plan_moves(self.root)],
                         ["top.jpg"])
        self.assertEqual(
            sorted(m.source.name for m in plan_moves(self.root, recursive=True)),
            ["deep.jpg", "top.jpg"])

    def test_symlinks_are_skipped(self):
        target = self.make("real.jpg")
        try:
            (self.root / "link.jpg").symlink_to(target)
        except OSError:
            self.skipTest("symlinks not supported here")
        self.assertEqual([m.source.name for m in plan_moves(self.root)],
                         ["real.jpg"])

    def test_excluded_log_file_is_not_planned(self):
        log = self.make("undo.json")
        self.make("a.jpg")
        moves = plan_moves(self.root, exclude=log)
        self.assertEqual([m.source.name for m in moves], ["a.jpg"])

    def test_missing_directory_raises(self):
        with self.assertRaises(NotADirectoryError):
            plan_moves(self.root / "does-not-exist")

    def test_collision_gets_numbered_suffix(self):
        self.make("Images/a.jpg", "existing")
        self.make("a.jpg", "new")
        (move,) = plan_moves(self.root)
        self.assertEqual(move.destination.name, "a (1).jpg")

    def test_two_incoming_files_do_not_collide(self):
        self.make("one/report.pdf"); self.make("two/report.pdf")
        moves = plan_moves(self.root, recursive=True)
        names = sorted(m.destination.name for m in moves)
        self.assertEqual(names, ["report (1).pdf", "report.pdf"])

    def test_unique_destination_counts_up(self):
        self.make("Images/a.jpg"); self.make("Images/a (1).jpg")
        result = unique_destination(self.root / "Images" / "a.jpg", set())
        self.assertEqual(result.name, "a (2).jpg")


class ApplyAndUndoTests(OrganizerTestCase):
    def test_apply_moves_files_and_creates_folders(self):
        self.make("a.jpg", "img"); self.make("b.pdf", "doc")
        done = apply_moves(plan_moves(self.root))
        self.assertEqual(len(done), 2)
        self.assertEqual((self.root / "Images" / "a.jpg").read_text(), "img")
        self.assertFalse((self.root / "a.jpg").exists())

    def test_apply_never_overwrites(self):
        self.make("Images/a.jpg", "keep me")
        self.make("a.jpg", "new file")
        apply_moves(plan_moves(self.root))
        self.assertEqual((self.root / "Images" / "a.jpg").read_text(), "keep me")
        self.assertEqual((self.root / "Images" / "a (1).jpg").read_text(),
                         "new file")

    def test_undo_restores_everything(self):
        self.make("a.jpg"); self.make("b.pdf")
        done = apply_moves(plan_moves(self.root))
        log = self.root / "undo.json"
        write_undo_log(log, self.root, "category", done)
        restored, problems = undo(log)
        self.assertEqual((restored, problems), (2, []))
        self.assertTrue((self.root / "a.jpg").exists())
        self.assertTrue((self.root / "b.pdf").exists())

    def test_undo_reports_missing_and_occupied(self):
        self.make("a.jpg"); self.make("b.pdf")
        done = apply_moves(plan_moves(self.root))
        log = self.root / "undo.json"
        write_undo_log(log, self.root, "category", done)
        (self.root / "Images" / "a.jpg").unlink()      # moved file vanished
        self.make("b.pdf", "someone new")              # original spot taken
        restored, problems = undo(log)
        self.assertEqual(restored, 0)
        self.assertEqual(len(problems), 2)
        self.assertTrue((self.root / "Documents" / "b.pdf").exists())

    def test_undo_log_is_valid_json_with_moves(self):
        self.make("a.jpg")
        done = apply_moves(plan_moves(self.root))
        log = self.root / "undo.json"
        write_undo_log(log, self.root, "category", done)
        payload = json.loads(log.read_text())
        self.assertEqual(payload["mode"], "category")
        self.assertEqual(len(payload["moves"]), 1)

    def test_undo_bad_log_raises(self):
        with self.assertRaises(FileNotFoundError):
            undo(self.root / "nope.json")
        bad = self.make("bad.json", "not json")
        with self.assertRaises(ValueError):
            undo(bad)

    def test_summarise_counts_per_folder(self):
        self.make("a.jpg"); self.make("b.png"); self.make("c.pdf")
        self.assertEqual(summarise(plan_moves(self.root), self.root),
                         {"Documents": 1, "Images": 2})


class CliTests(OrganizerTestCase):
    def test_dry_run_changes_nothing(self):
        self.make("a.jpg")
        code, out, _ = self.run_cli(["organize", str(self.root), "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("Dry run", out)
        self.assertTrue((self.root / "a.jpg").exists())

    def test_organize_then_undo_via_cli(self):
        self.make("a.jpg"); self.make("notes.txt")
        code, out, _ = self.run_cli(["organize", str(self.root)])
        self.assertEqual(code, 0)
        self.assertIn("Moved 2 file(s)", out)
        self.assertTrue((self.root / "Images" / "a.jpg").exists())
        log = self.root / ".organizer-undo.json"
        self.assertTrue(log.exists())

        code, out, _ = self.run_cli(["undo", str(log)])
        self.assertEqual(code, 0)
        self.assertIn("Restored 2", out)
        self.assertTrue((self.root / "a.jpg").exists())

    def test_rerun_is_a_noop_and_log_is_not_moved(self):
        self.make("a.jpg")
        self.run_cli(["organize", str(self.root)])
        code, out, _ = self.run_cli(["organize", str(self.root), "--recursive"])
        self.assertEqual(code, 0)
        self.assertIn("Nothing to organise", out)
        self.assertTrue((self.root / ".organizer-undo.json").exists())

    def test_extension_and_date_modes_via_cli(self):
        self.make("a.JPG")
        code, _, _ = self.run_cli(
            ["organize", str(self.root), "--mode", "extension"])
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "jpg" / "a.JPG").exists())

    def test_bad_path_returns_error(self):
        code, _, err = self.run_cli(["organize", str(self.root / "missing")])
        self.assertEqual(code, 1)
        self.assertIn("Error", err)

    def test_categories_command(self):
        code, out, _ = self.run_cli(["categories"])
        self.assertEqual(code, 0)
        self.assertIn("Images:", out)
        self.assertIn("Other:", out)


if __name__ == "__main__":
    unittest.main()
