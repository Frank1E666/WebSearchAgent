"""Archived regressions must work after cloning into a different directory."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from archive_paths import archived_artifact_path


class ArchivePathTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "fresh-checkout"
        self.target = self.root / "artifacts/captured/pages/source.txt"
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"retained source bytes")

    def test_windows_posix_and_relative_captures_read_same_local_bytes(self):
        for recorded in (
            r"C:\old-machine\WebSearchAgent\artifacts\captured\pages\source.txt",
            "/old-machine/WebSearchAgent/artifacts/captured/pages/source.txt",
            "artifacts/captured/pages/source.txt",
        ):
            with self.subTest(recorded=recorded):
                path = archived_artifact_path(recorded, root=self.root)
                self.assertEqual(path, self.target.resolve())
                self.assertEqual(path.read_bytes(), b"retained source bytes")

    def test_existing_original_path_is_never_used_as_fallback(self):
        old = Path(self.temporary.name) / "original/WebSearchAgent/artifacts/captured/pages/source.txt"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"different original-machine bytes")
        path = archived_artifact_path(str(old), root=self.root)
        self.assertEqual(path.read_bytes(), b"retained source bytes")
        self.target.unlink()
        with self.assertRaises(FileNotFoundError):
            path.read_bytes()
        self.assertEqual(old.read_bytes(), b"different original-machine bytes")

    def test_unmarked_or_non_artifact_paths_are_rejected(self):
        for recorded in (
            "source.txt", "/elsewhere/artifacts/source.txt",
            "https://example.com/WebSearchAgent/artifacts/source.txt",
            r"C:\old-machine\WebSearchAgent\data\source.txt",
        ):
            with self.subTest(recorded=recorded), self.assertRaises(ValueError):
                archived_artifact_path(recorded, root=self.root)

    def test_traversal_and_foreign_drive_paths_are_rejected(self):
        for recorded in (
            "artifacts/../outside.txt",
            "/old-machine/WebSearchAgent/artifacts/../../outside.txt",
            "artifacts/C:/outside.txt",
        ):
            with self.subTest(recorded=recorded), self.assertRaises(ValueError):
                archived_artifact_path(recorded, root=self.root)


if __name__ == "__main__":
    unittest.main()
