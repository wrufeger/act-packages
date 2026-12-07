"""Tests of the catalogue page of tools/build.py: what a package holds, and the build date from the release tag."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Tuple
from unittest import mock

BUILD_PATH = Path(__file__).resolve().parents[1] / "tools" / "build.py"
HEADER = """---
id: {id}
version: 1.0.0
requires-template: >=2.8.0
tools: claude-code
license: MIT
contains-code: {code}
---
## Contents
{text}
"""
RULES = """# Rules

## `R-rich-first` — First
text

## `R-rich-second` — Second
text
"""
COMMIT_DATE = "2026-11-01"
TAG_DATE = "2026-11-30"


def load_build() -> Any:
    spec = importlib.util.spec_from_file_location("build_site_under_test", BUILD_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {BUILD_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


BUILD = load_build()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class BuildSiteTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        packages = self.root / "packages"
        write(packages / "rich" / "package.md", HEADER.format(id="rich", code="yes", text="A rich <b>package</b>."))
        write(packages / "rich" / "install.py", "print('hi')\n")
        write(packages / "rich" / "pre-template" / "rules" / "rich.md", RULES)
        write(packages / "rich" / "post-template" / "skills" / "rich-hello" / "SKILL.md", "skill\n")
        write(packages / "rich" / "post-template" / "skills" / "rich-bye" / "SKILL.md", "skill\n")
        write(packages / "rich" / "post-template" / "agents" / "a&b.md", "role\n")
        write(packages / "rich" / "post-template" / "scripts" / "rich_tool.py", "pass\n")
        write(packages / "plain" / "package.md", HEADER.format(id="plain", code="no", text="Just text."))
        self.repo = self.root  # where git runs in the helpers; a test may put the repository above the root
        self.site = self.root / "site" / "index.html"
        # A git call from the build must never find a repository above the throwaway folder.
        patcher = mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(self.root.parent)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self._old_root = BUILD.ROOT
        BUILD.ROOT = self.root
        self.addCleanup(setattr, BUILD, "ROOT", self._old_root)

    def git(self, *args: str, date: str = TAG_DATE) -> str:
        """Run git in `self.repo` with the committer and author date `date` and no signing and no hooks."""
        stamp = f"{date}T12:00:00+0000"
        env = dict(os.environ, GIT_COMMITTER_DATE=stamp, GIT_AUTHOR_DATE=stamp)
        done = subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", "-c", "core.hooksPath=",
                               *args], capture_output=True, text=True, encoding="utf-8", env=env, check=False)
        self.assertEqual(done.returncode, 0, f"git {' '.join(args)}: {done.stderr}")
        return done.stdout

    def make_repo(self, *tags: str) -> None:
        """A repository with one commit dated COMMIT_DATE; the lightweight tags are made later (TAG_DATE)."""
        self.git("init", "-q")
        self.assertEqual(Path(self.git("rev-parse", "--show-toplevel").strip()).resolve(), self.repo.resolve())
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "packages", date=COMMIT_DATE)
        for tag in tags:
            self.git("tag", tag)

    def build(self, *argv: str) -> Tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = BUILD.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def card(self, page: str, package: str) -> str:
        start = page.index(f'id="{package}"')
        return page[start:page.index("</section>", start)]

    def test_sections_and_date_with_a_tag(self) -> None:
        self.make_repo("v1.9.0", "v1.10.0", "v0.1.0")
        code, _, err = self.build()
        self.assertEqual(code, 0, err)
        page = self.site.read_text(encoding="utf-8")
        self.assertIn(COMMIT_DATE, page, "a lightweight tag with a name that is no date: the date of its commit")
        self.assertIn("v1.9.0", page, "the greatest other name by refname is the release")
        self.assertNotIn("not released", page)
        rich = self.card(page, "rich")
        self.assertIn("A rich &lt;b&gt;package&lt;/b&gt;.", rich)
        for line in ("Rules", "R-rich-first", "R-rich-second", "Skills", "rich-hello", "rich-bye", "Roles", "a&amp;b",
                     "Scripts", "rich_tool.py", "install.py"):
            self.assertIn(line, rich)
        self.assertNotIn("a&b", rich, "names taken from a package are escaped")
        plain = self.card(page, "plain")
        for group in ("Rules", "Skills", "Roles", "Scripts"):
            self.assertNotIn(group, plain, f"an empty group is left out: {group}")
        self.assertIn("Just text.", plain)
        for old in ("Tools", "License", "Contains code", "Requires template", "packages.py fetch plain"):
            self.assertIn(old, plain)

    def test_option_tag_names_the_release(self) -> None:
        self.make_repo("v2.0.0")
        self.git("tag", "-a", "-m", "old", "v1.0.0")
        code, _, err = self.build("--tag", "v1.0.0")
        self.assertEqual(code, 0, err)
        page = self.site.read_text(encoding="utf-8")
        self.assertIn("v1.0.0", page)
        self.assertIn(TAG_DATE, page, "an annotated tag: its tagger date, not the commit's")
        self.assertNotIn(COMMIT_DATE, page)
        code, _, err = self.build("--tag", "v9.9.9")
        self.assertNotEqual(code, 0)
        self.assertIn("v9.9.9", err)

    def test_not_released_without_a_tag(self) -> None:
        self.make_repo()
        code, _, err = self.build()
        self.assertEqual(code, 0, err)
        page = self.site.read_text(encoding="utf-8")
        self.assertIn("not released", page)
        self.assertNotIn(TAG_DATE, page)
        self.assertNotIn(COMMIT_DATE, page)
        rich = self.card(page, "rich")
        self.assertIn("R-rich-first", rich, "the sections do not depend on the tag")
        self.assertIn("rich-hello", rich)

    def test_not_released_outside_a_repository(self) -> None:
        code, _, err = self.build()
        self.assertEqual(code, 0, err)
        self.assertIn("not released", self.site.read_text(encoding="utf-8"))

    def released(self, *argv: str) -> str:
        code, _, err = self.build(*argv)
        self.assertEqual(code, 0, err)
        return self.site.read_text(encoding="utf-8")

    def test_date_named_lightweight_tag_gives_its_date_not_the_commits(self) -> None:
        self.make_repo("2026-11-30.2")  # made after the commit of COMMIT_DATE
        page = self.released()
        self.assertIn(f"{TAG_DATE} (release 2026-11-30.2)", page)
        self.assertNotIn(COMMIT_DATE, page)

    def test_lightweight_tag_without_a_date_name_gives_the_commit_date(self) -> None:
        self.make_repo("v3.0.0")
        self.assertIn(f"{COMMIT_DATE} (release v3.0.0)", self.released())

    def test_annotated_tag_without_a_date_name_gives_the_tagger_date(self) -> None:
        self.make_repo()
        self.git("tag", "-a", "-m", "release", "v3.1.0", date=TAG_DATE)
        self.assertIn(f"{TAG_DATE} (release v3.1.0)", self.released())

    def test_date_named_tags_win_by_date_and_numeric_suffix(self) -> None:
        self.make_repo("2026-12-07.9", "2026-12-07.10", "2026-12-06.30", "2026-12-07", "v9.9.9", "zzz")
        page = self.released()
        self.assertIn("2026-12-07 (release 2026-12-07.10)", page)
        self.assertNotIn("2026-12-07.9)", page)

    def test_a_name_that_is_no_calendar_date_counts_as_another_name(self) -> None:
        self.make_repo("2026-13-45", "2026-11-30")
        self.assertIn(f"{TAG_DATE} (release 2026-11-30)", self.released())

    def test_option_tag_is_no_glob_and_must_exist(self) -> None:
        self.make_repo("2026-11-30", "2026-11-29")
        for name in ("2026-*", "2026-11-3", "refs/tags/2026-11-30"):
            with self.subTest(name=name):
                code, _, err = self.build("--tag", name)
                self.assertEqual(code, 1)
                self.assertIn(f"--tag {name}: no such tag", err)
                self.assertFalse(self.site.exists(), "nothing is written when the tag is refused")
        self.assertIn("(release 2026-11-29)", self.released("--tag", "2026-11-29"))

    def test_tags_of_a_repository_above_the_root_are_not_used(self) -> None:
        outer = self.root.parent / "outer"
        sub = outer / "sub"
        shutil.copytree(self.root / "packages", sub / "packages")
        self.repo = outer
        self.make_repo("2026-11-30")
        BUILD.ROOT = sub
        self.site = sub / "site" / "index.html"
        self.assertIn("not released", self.released())
        code, _, err = self.build("--tag", "2026-11-30")
        self.assertEqual(code, 1)
        self.assertIn("2026-11-30", err)

    def test_a_failing_git_call_is_an_error_naming_the_command(self) -> None:
        for failure in (FileNotFoundError("git is not installed"), subprocess.TimeoutExpired("git", 30)):
            with self.subTest(failure=type(failure).__name__):
                with mock.patch.object(BUILD.subprocess, "run", side_effect=failure):
                    code, _, err = self.build()
                self.assertEqual(code, 1)
                self.assertIn("git -C", err)
                self.assertIn("rev-parse", err)
                self.assertNotIn("no such tag", err)

    def test_package_units_by_group(self) -> None:
        units = BUILD.package_units(self.root / "packages" / "rich")
        self.assertEqual(units, {"Rules": ["R-rich-first", "R-rich-second"], "Skills": ["rich-bye", "rich-hello"],
                                 "Roles": ["a&b"], "Scripts": ["install.py", "rich_tool.py"]})
        self.assertEqual(BUILD.package_units(self.root / "packages" / "plain"), {})


if __name__ == "__main__":
    unittest.main()
