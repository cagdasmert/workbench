"""`modelctl link` / `unlink`: LM Studio sees a catalog model through a symlink, and `mv` / `rm` keep it right."""
from __future__ import annotations

import contextlib
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import modelctl as m

REPO = "org/Chat-4bit"


def weights(fmt: str | None) -> bytes:
    """A safetensors file with no tensors, marked with the framework it was saved for."""
    head = json.dumps({"__metadata__": {"format": fmt}} if fmt else {}).encode()
    return struct.pack("<Q", len(head)) + head


class LinkCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.roots = {"internal": base / "internal", "external": base / "external"}
        for root in self.roots.values():
            root.mkdir()
        self.lms = base / "lmstudio"
        self.lms.mkdir()
        for patcher in (mock.patch.object(m.Config, "load", return_value=m.Config(self.roots, "internal")),
                        mock.patch.object(m, "lmstudio_dir", return_value=self.lms, create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def model(self, repo: str = REPO, *, where: str = "internal", rev: str = "aaa", fmt: str | None = "mlx",
              files: dict[str, bytes] | None = None) -> Path:
        snap = self.roots[where] / m.folder_for(repo) / "snapshots" / rev
        snap.mkdir(parents=True)
        for name, data in (files or {"config.json": b"{}", "model.safetensors": weights(fmt)}).items():
            (snap / name).write_bytes(data)
        return snap

    def link(self, repo: str = REPO) -> Path:
        return self.lms / repo

    def run_cli(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = m.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue()


class LinkTest(LinkCase):
    def test_link_points_lm_studio_at_the_snapshot(self) -> None:
        snap = self.model()
        code, out = self.run_cli("link", REPO)
        self.assertEqual(code, 0, out)
        self.assertTrue(self.link().is_symlink())
        self.assertEqual(self.link().resolve(), snap.resolve())

    def test_linking_twice_is_fine(self) -> None:
        self.model()
        self.run_cli("link", REPO)
        code, out = self.run_cli("link", REPO)
        self.assertEqual(code, 0, out)
        self.assertIn("already", out)

    def test_linking_again_after_an_update_points_at_the_new_snapshot(self) -> None:
        old = self.model(rev="aaa")
        self.run_cli("link", REPO)
        for f in old.iterdir():
            f.unlink()
        old.rmdir()
        new = self.model(rev="bbb")
        code, out = self.run_cli("link", REPO)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.link().resolve(), new.resolve())

    def test_a_model_that_is_not_local_is_refused(self) -> None:
        code, out = self.run_cli("link", REPO)
        self.assertEqual(code, 1)
        self.assertIn("modelctl pull", out)
        self.assertFalse(self.link().is_symlink())

    def test_a_format_lm_studio_cannot_run_is_refused_unless_forced(self) -> None:
        self.model(fmt="pt")
        code, out = self.run_cli("link", REPO)
        self.assertEqual(code, 1)
        self.assertIn("MLX or GGUF", out)
        self.assertFalse(self.link().is_symlink())
        self.assertEqual(self.run_cli("link", REPO, "--force")[0], 0)
        self.assertTrue(self.link().is_symlink())

    def test_a_gguf_model_is_accepted(self) -> None:
        self.model(files={"chat-Q4_K_M.gguf": b"GGUF"})
        self.assertEqual(self.run_cli("link", REPO)[0], 0)

    def test_a_damaged_weight_file_is_refused_not_a_crash(self) -> None:
        self.model(files={"config.json": b"{}", "model.safetensors": b"\xff" * 12})
        code, out = self.run_cli("link", REPO)
        self.assertEqual(code, 1)
        self.assertIn("MLX or GGUF", out)

    def test_files_lm_studio_downloaded_itself_are_never_replaced(self) -> None:
        self.model()
        self.link().mkdir(parents=True)
        (self.link() / "own.safetensors").write_text("x")
        for argv in (("link", REPO), ("link", REPO, "--force"), ("unlink", REPO)):
            code, _ = self.run_cli(*argv)
            self.assertEqual(code, 1, argv)
            self.assertEqual((self.link() / "own.safetensors").read_text(), "x")

    def test_someone_elses_link_is_left_alone(self) -> None:
        self.model()
        other = self.lms / "elsewhere"
        other.mkdir()
        self.link().parent.mkdir()
        self.link().symlink_to(other)
        for argv in (("link", REPO, "--force"), ("unlink", REPO), ("rm", REPO, "-y")):
            self.run_cli(*argv)
            self.assertEqual(self.link().resolve(), other.resolve(), argv)


class UnlinkTest(LinkCase):
    def test_unlink_removes_the_link_and_keeps_the_model(self) -> None:
        snap = self.model()
        self.run_cli("link", REPO)
        code, out = self.run_cli("unlink", REPO)
        self.assertEqual(code, 0, out)
        self.assertFalse(self.link().is_symlink())
        self.assertTrue((snap / "model.safetensors").exists())

    def test_a_broken_link_can_be_unlinked(self) -> None:
        self.link().parent.mkdir()
        self.link().symlink_to(self.roots["internal"] / m.folder_for(REPO) / "snapshots" / "gone")
        self.assertEqual(self.run_cli("unlink", REPO)[0], 0)
        self.assertFalse(self.link().is_symlink())

    def test_unlinking_what_is_not_linked_says_so(self) -> None:
        self.model()
        code, out = self.run_cli("unlink", REPO)
        self.assertEqual(code, 1)
        self.assertIn("not linked", out)


class MoveAndRemoveTest(LinkCase):
    def test_mv_moves_the_link_along(self) -> None:
        self.model()
        self.run_cli("link", REPO)
        code, out = self.run_cli("mv", REPO, "external")
        self.assertEqual(code, 0, out)
        want = self.roots["external"] / m.folder_for(REPO) / "snapshots" / "aaa"
        self.assertEqual(self.link().resolve(strict=True), want.resolve())

    def test_mv_keep_leaves_the_link_on_the_original(self) -> None:
        snap = self.model()
        self.run_cli("link", REPO)
        self.run_cli("mv", REPO, "external", "--keep")
        self.assertEqual(self.link().resolve(strict=True), snap.resolve())

    def test_mv_does_not_link_a_model_that_was_not_linked(self) -> None:
        self.model()
        self.run_cli("mv", REPO, "external")
        self.assertFalse(self.link().is_symlink())

    def test_rm_removes_the_link(self) -> None:
        self.model()
        self.run_cli("link", REPO)
        code, out = self.run_cli("rm", REPO, "-y")
        self.assertEqual(code, 0, out)
        self.assertFalse(self.link().is_symlink())

    def test_rm_of_one_copy_keeps_a_link_to_the_other(self) -> None:
        self.model(where="external")
        self.run_cli("link", REPO)
        self.model(where="internal")
        self.run_cli("rm", REPO, "-y")                     # `internal` is found first
        self.assertTrue(self.link().resolve(strict=True).is_relative_to(self.roots["external"].resolve()))

    def test_answering_no_to_rm_keeps_the_link(self) -> None:
        self.model()
        self.run_cli("link", REPO)
        with mock.patch("builtins.input", return_value="n"):
            self.run_cli("rm", REPO)
        self.assertTrue(self.link().is_symlink())


class CopyTest(LinkCase):
    def test_a_drive_without_symlinks_gets_real_files_and_no_blobs(self) -> None:
        snap = self.model()
        blob = snap.parent.parent / "blobs" / "abc"
        blob.parent.mkdir()
        blob.write_text("weights")
        (snap / "extra.bin").symlink_to("../../blobs/abc")
        with mock.patch.object(m, "supports_symlinks", return_value=False):
            code, out = self.run_cli("mv", REPO, "external")
        self.assertEqual(code, 0, out)
        moved = self.roots["external"] / m.folder_for(REPO)
        self.assertFalse((moved / "snapshots" / "aaa" / "extra.bin").is_symlink())
        self.assertEqual((moved / "snapshots" / "aaa" / "extra.bin").read_text(), "weights")
        self.assertEqual(list((moved / "blobs").iterdir()), [])


class LmStudioDirTest(unittest.TestCase):
    def folder(self, settings: str | None) -> Path:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".lmstudio"
            home.mkdir()
            if settings is not None:
                (home / "settings.json").write_text(settings)
            with mock.patch.object(m, "LMSTUDIO_HOME", home):
                return m.lmstudio_dir().relative_to(home) if settings is None or "bad" in settings else m.lmstudio_dir()

    def test_the_folder_comes_from_lm_studios_own_settings(self) -> None:
        self.assertEqual(self.folder('{"downloadsFolder": "/Volumes/X/Models"}'), Path("/Volumes/X/Models"))

    def test_without_readable_settings_it_is_lm_studios_default(self) -> None:
        self.assertEqual(self.folder(None), Path("models"))
        self.assertEqual(self.folder("bad json"), Path("models"))

    def test_link_stops_when_the_folder_is_missing(self) -> None:
        with mock.patch.object(m, "lmstudio_dir", return_value=Path("/nonexistent/models")), \
                self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as err:
            m.lmstudio_link(REPO, must_exist=True)
        self.assertIn("/nonexistent/models", err.getvalue())


if __name__ == "__main__":
    unittest.main()
