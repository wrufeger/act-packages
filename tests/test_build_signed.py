"""Tests of tools/build.py: a signed zip is kept byte for byte or the build stops; an unsigned zip is rebuilt."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any, Tuple

BUILD_PATH = Path(__file__).resolve().parents[1] / "tools" / "build.py"
HEADER = """---
id: demo
version: 1.0.0
requires-template: >=2.8.0
tools: claude-code
license: MIT
contains-code: no
---
## Contents
A demo package.
"""


def load_build() -> Any:
    spec = importlib.util.spec_from_file_location("build_under_test", BUILD_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {BUILD_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


BUILD = load_build()


def write_zip(folder: Path, target: Path, level: int) -> None:
    """A zip with the members of the package folder, but its own compression level and timestamps."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=level) as archive:
        for path in BUILD.package_files(folder):
            info = zipfile.ZipInfo(path.relative_to(folder).as_posix(), (2026, 12, 5, 10, 11, 12))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes(), compresslevel=level)


class BuildSignedTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.folder = self.root / "packages" / "demo"
        self.folder.mkdir(parents=True)
        (self.folder / "package.md").write_text(HEADER, encoding="utf-8", newline="\n")
        (self.folder / "rule.md").write_text("line\n" * 200, encoding="utf-8", newline="\n")
        self.dist = self.root / "dist"
        self.dist.mkdir()
        self.zip = self.dist / "demo-1.0.0.zip"
        self.sig = self.dist / "demo-1.0.0.zip.sig"
        self._old_root = BUILD.ROOT
        BUILD.ROOT = self.root
        self.addCleanup(setattr, BUILD, "ROOT", self._old_root)

    def run_build(self) -> Tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = BUILD.main([])
        return code, out.getvalue(), err.getvalue()

    def sign_foreign_zip(self) -> bytes:
        """A signed zip whose bytes the build's own compressor would not produce."""
        write_zip(self.folder, self.zip, level=1)
        self.sig.write_bytes(b"signature")
        data = self.zip.read_bytes()
        other = self.root / "other.zip"
        BUILD.build_zip(self.folder, other)
        self.assertNotEqual(data, other.read_bytes(), "the simulated zip must differ from the build's bytes")
        return data

    def test_signed_unchanged_zip_is_kept_byte_for_byte(self) -> None:
        before = self.sign_foreign_zip()
        code, out, err = self.run_build()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.zip.read_bytes(), before)
        self.assertEqual(self.sig.read_bytes(), b"signature")
        self.assertIn("kept dist/demo-1.0.0.zip", out)
        self.assertIn("signed", out)

    def test_signed_zip_with_changed_file_stops_the_build(self) -> None:
        before = self.sign_foreign_zip()
        (self.folder / "rule.md").write_text("changed\n", encoding="utf-8", newline="\n")
        code, _, err = self.run_build()
        self.assertNotEqual(code, 0)
        for word in ("demo", "1.0.0", "demo-1.0.0.zip", "rule.md", "raise the version"):
            self.assertIn(word, err)
        self.assertEqual(self.zip.read_bytes(), before)
        self.assertEqual(self.sig.read_bytes(), b"signature")
        self.assertFalse((self.dist / "index.json").exists(), "nothing may be written to dist/")

    def test_unsigned_zip_is_rebuilt(self) -> None:
        write_zip(self.folder, self.zip, level=1)
        before = self.zip.read_bytes()
        (self.folder / "rule.md").write_text("changed\n", encoding="utf-8", newline="\n")
        code, out, err = self.run_build()
        self.assertEqual(code, 0, err)
        self.assertIn("built dist/demo-1.0.0.zip", out)
        self.assertNotEqual(self.zip.read_bytes(), before)
        with zipfile.ZipFile(self.zip) as archive:
            self.assertEqual(archive.read("rule.md"), b"changed\n")

    def test_folder_with_only_caches_is_skipped(self) -> None:
        leftover = self.root / "packages" / "gone" / "scripts" / "__pycache__"
        leftover.mkdir(parents=True)
        code, out, err = self.run_build()
        self.assertEqual(code, 0, err)
        self.assertIn("skipped packages/gone", out)
        self.assertNotIn("gone", (self.dist / "index.json").read_text(encoding="utf-8"))

    def test_index_of_a_kept_zip_matches_its_bytes(self) -> None:
        before = self.sign_foreign_zip()
        code, _, err = self.run_build()
        self.assertEqual(code, 0, err)
        entry = json.loads((self.dist / "index.json").read_text(encoding="utf-8"))["packages"]["demo"]
        self.assertEqual((entry["zip"], entry["sig"], entry["version"]), (self.zip.name, self.sig.name, "1.0.0"))
        # The index holds no field taken from the zip's bytes today; a new one must come from the kept bytes.
        self.assertLessEqual(set(entry), {"version", "zip", "sig", "contents", "tools", "stack", "red"},
                             f"new index field in {sorted(entry)}: check it against the kept bytes here")
        self.assertEqual(self.zip.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
