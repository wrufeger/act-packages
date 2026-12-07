#!/usr/bin/env python3
"""Build the package zips, `dist/index.json` and the catalogue page `site/index.html`.

    python tools/build.py [--template <template checkout>] [--tag <release tag>]

For every `packages/<id>/` this reads the header of `package.md`, writes `dist/<id>-<version>.zip` (the package
root at the zip root, sorted names, fixed timestamps, so a second run gives the same bytes), then `dist/index.json`
(per package: version, zip, sig, `contents`, `tools`, `stack` where the header has one, `red` where
`maintainers/red.json` names the package) and `site/index.html`. With `--template` each package is first checked by that template's `packages.py plan`, run
in a throwaway copy of the template's `.act/` folder; a refusal stops the build and prints the reasons.
A zip that has a `.sig` is never rewritten: when its members equal what would be packed it is kept as it is, otherwise
the build stops before writing anything and asks for a new version. This tool never signs; the maintainers sign each
zip afterwards. The page shows, per package, its Contents text and the rules, skills, roles and scripts found in its
folders, and the date of the release tag as build date: `--tag`, else the greatest tag on HEAD (date-named tags
first, by date and number), else `not released`; the date of a date-named tag is its name, else the tagger date,
else the commit's. Tags count only when this folder is the top of its own git repository.
"""
from __future__ import annotations

import argparse
import datetime
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
ZIP_TIME = (1980, 1, 1, 0, 0, 0)
REQUIRED = ("id", "version", "requires-template", "tools", "license", "contains-code")
PLAN_TIMEOUT = 120
GIT_TIMEOUT = 30
RULE_HEADING_RE = re.compile(r"^## `(R-[^`]+)`", re.MULTILINE)
SIDES = ("pre-template", "post-template")
DATE_TAG_RE = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})(\.[0-9]+)?")
NOT_RELEASED = "not released"


class BuildError(Exception):
    """A package that cannot be built; the message names the package and the reason."""


def read_package(folder: Path) -> Dict[str, object]:
    """Header fields and the Contents text of `<folder>/package.md`."""
    path = folder / "package.md"
    if not path.is_file():
        raise BuildError(f"{folder.name}: no package.md")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise BuildError(f"{folder.name}: package.md is not valid UTF-8 ({error.reason} at byte {error.start})") from error
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        raise BuildError(f"{folder.name}: package.md does not start with a --- header")
    header: Dict[str, str] = {}
    end = None
    for number, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            end = number
            break
        if ":" in line:
            key, _, value = line.partition(":")
            header[key.strip()] = value.strip()
    if end is None:
        raise BuildError(f"{folder.name}: package.md header is not closed by ---")
    for key in REQUIRED:
        if not header.get(key):
            raise BuildError(f"{folder.name}: header field `{key}` is missing or empty")
    if not ID_RE.match(header["id"]) or header["id"] != folder.name:
        raise BuildError(f"{folder.name}: header id `{header['id']}` must be a valid id equal to the folder name")
    if not VERSION_RE.match(header["version"]):
        raise BuildError(f"{folder.name}: version `{header['version']}` is not X.Y.Z")
    contents: List[str] = []
    inside = False
    for line in lines[end + 1:]:
        if line.startswith("## "):
            inside = line[3:].strip() == "Contents"
            continue
        if inside:
            contents.append(line)
    return {
        "id": header["id"],
        "version": header["version"],
        "requires": header["requires-template"],
        "tools": [tool.strip() for tool in header["tools"].split(",") if tool.strip()],
        "stack": [item.strip() for item in header.get("stack", "").split(",") if item.strip()],
        "license": header["license"],
        "code": header["contains-code"],
        "contents": " ".join(" ".join(contents).split()),
        "contents_text": "\n".join(line.rstrip() for line in contents).strip("\n"),
        "units": package_units(folder),
    }


def _names(folder: Path, pattern: str) -> List[str]:
    return [path.name for path in folder.glob(pattern)]


def package_units(folder: Path) -> Dict[str, List[str]]:
    """Names of what the package holds, by group (`Rules`, `Skills`, `Roles`, `Scripts`); an empty group is left out.

    Rules are the `R-...` ids of the `## ` headings in `rules/*.md` (the file name where a file has none), skills the
    folders of `skills/` with a `SKILL.md`, roles the `agents/*.md`, scripts `install.py`, `scripts/*.py` and
    `hooks/checks/*.py`, each on both sides `pre-template/` and `post-template/`."""
    groups: Dict[str, Set[str]] = {"Rules": set(), "Skills": set(), "Roles": set(), "Scripts": set()}
    if (folder / "install.py").is_file():
        groups["Scripts"].add("install.py")
    for side in SIDES:
        base = folder / side
        for path in (base / "rules").glob("*.md"):
            ids = RULE_HEADING_RE.findall(path.read_text(encoding="utf-8", errors="replace"))
            groups["Rules"].update(ids or [path.stem])
        groups["Skills"].update(p.parent.name for p in (base / "skills").glob("*/SKILL.md"))
        groups["Roles"].update(p.stem for p in (base / "agents").glob("*.md"))
        groups["Scripts"].update(_names(base / "scripts", "*.py"))
        groups["Scripts"].update(f"hooks/checks/{name}" for name in _names(base / "hooks" / "checks", "*.py"))
    return {group: sorted(names) for group, names in groups.items() if names}


def _git(*args: str) -> "subprocess.CompletedProcess[str]":
    """Run `git -C <ROOT> <args>` (messages in English); the caller reads the return code, stdout and stderr. Git that
    is missing, cannot be started or does not answer in time is a `BuildError` naming the command."""
    command = " ".join(["git", "-C", str(ROOT), *args])
    try:
        return subprocess.run(["git", "-C", str(ROOT), *args], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT,
                              env={**os.environ, "LC_ALL": "C"})
    except OSError as error:
        raise BuildError(f"`{command}` could not run: {error}") from error
    except subprocess.TimeoutExpired as error:
        raise BuildError(f"`{command}` did not answer within {GIT_TIMEOUT} seconds") from error


def _git_failed(done: "subprocess.CompletedProcess[str]", *args: str) -> BuildError:
    command = " ".join(["git", "-C", str(ROOT), *args])
    return BuildError(f"`{command}` failed with exit code {done.returncode}: {done.stderr.strip() or '(no message)'}")


def in_own_repository() -> bool:
    """True when ROOT is the top folder of a git repository; a folder inside another repository, or none, is not (an
    extracted copy must not take the tags of the repository around it). Any other git failure is a `BuildError`."""
    done = _git("rev-parse", "--show-toplevel")
    if done.returncode != 0:
        if "not a git repository" in done.stderr:
            return False
        raise _git_failed(done, "rev-parse", "--show-toplevel")
    top = done.stdout.strip()
    return bool(top) and os.path.exists(top) and os.path.samefile(top, ROOT)


def tag_name_date(tag: str) -> Optional[str]:
    """`YYYY-MM-DD` when the tag is named `YYYY-MM-DD` or `YYYY-MM-DD.N` with a real calendar date, else None."""
    match = DATE_TAG_RE.fullmatch(tag)
    if match is None:
        return None
    try:
        datetime.date.fromisoformat(match.group(1))
    except ValueError:
        return None
    return match.group(1)


def tag_rank(tag: str) -> Tuple[int, str, int, str]:
    """Sort key, greatest wins: a date-named tag beats any other name, by date, then by the number after the dot
    (`.10` beats `.9`, no number is lowest); other names by name."""
    date = tag_name_date(tag)
    if date is None:
        return (0, "", 0, tag)
    suffix = DATE_TAG_RE.fullmatch(tag).group(2)  # type: ignore[union-attr]
    return (1, date, int(suffix[1:]) if suffix else -1, tag)


def release_tag(option: Optional[str]) -> Optional[str]:
    """The release tag, or None when there is none. `--tag <name>` must be an existing tag (exact name, no pattern).
    Without it, of the tags on HEAD the greatest: date-named tags (`YYYY-MM-DD`, `YYYY-MM-DD.N`) by date and number,
    ahead of every other name, which go by name. Tags count only when ROOT is the top folder of its own repository."""
    if not in_own_repository():
        if option:
            raise BuildError(f"--tag {option}: {ROOT} is not the top folder of a git repository")
        return None
    if option:
        ref = f"refs/tags/{option}"
        done = _git("rev-parse", "--verify", "-q", ref)
        if done.returncode == 0:
            return option
        if done.stderr.strip():
            raise _git_failed(done, "rev-parse", "--verify", "-q", ref)
        raise BuildError(f"--tag {option}: no such tag in {ROOT}")
    if _git("rev-parse", "--verify", "-q", "HEAD").returncode != 0:  # a repository without a commit
        return None
    done = _git("tag", "--points-at", "HEAD")
    if done.returncode != 0:
        raise _git_failed(done, "tag", "--points-at", "HEAD")
    tags = done.stdout.split()
    return max(tags, key=tag_rank) if tags else None


def tag_date(tag: str) -> str:
    """`YYYY-MM-DD` of a tag that exists: the date in its name when it is date-named, else the tagger date of an annotated
    tag, else (lightweight) the date of the tagged commit."""
    named = tag_name_date(tag)
    if named is not None:
        return named
    args = ("for-each-ref", "--format=%(taggerdate:short)|%(committerdate:short)", f"refs/tags/{tag}")
    done = _git(*args)
    if done.returncode != 0:
        raise _git_failed(done, *args)
    lines = done.stdout.splitlines()
    if len(lines) != 1:
        raise BuildError(f"tag {tag}: expected one ref, git answered {len(lines)} lines for `refs/tags/{tag}`")
    tagger, _, committer = lines[0].partition("|")
    date = tagger or committer
    if not date:
        raise BuildError(f"tag {tag}: git gives neither a tagger date nor a commit date")
    return date


def package_files(folder: Path) -> List[Path]:
    """Every file of the package, sorted by its posix path; caches are left out."""
    files = [p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"]
    return sorted(files, key=lambda p: p.relative_to(folder).as_posix())


def packed_members(folder: Path) -> Dict[str, bytes]:
    """Member name -> bytes of what `build_zip` would pack for this folder."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in package_files(folder)}


def differing_members(folder: Path, zip_path: Path) -> List[str]:
    """Names of the members that differ between the zip and the package folder (timestamps, compression ignored)."""
    wanted = packed_members(folder)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            have = {i.filename: archive.read(i) for i in archive.infolist() if not i.is_dir()}
    except zipfile.BadZipFile as error:
        return [f"(the zip is unreadable: {error})"]
    names = sorted(set(wanted) | set(have))
    return [f"{n} ({'only in the zip' if n not in wanted else 'missing from the zip' if n not in have else 'content differs'})"
            for n in names if wanted.get(n) != have.get(n)]


def build_zip(folder: Path, target: Path) -> None:
    """Write the zip with sorted entries, fixed timestamps and fixed attributes."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in package_files(folder):
            info = zipfile.ZipInfo(path.relative_to(folder).as_posix(), ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes())


def check_with_template(template: Path, folders: List[Path]) -> List[str]:
    """Run the template's `packages.py plan` on each folder inside a throwaway copy of its `.act/`; return problems."""
    script = template / ".act" / "scripts" / "packages.py"
    if not script.is_file():
        raise BuildError(f"--template {template}: no .act/scripts/packages.py")
    problems: List[str] = []
    with tempfile.TemporaryDirectory(prefix="act-packages-build-") as work:
        project = Path(work) / "project"
        shutil.copytree(template / ".act", project / ".act", ignore=shutil.ignore_patterns("__pycache__"))
        config = template / "docs" / "ai" / "config.md"
        if config.is_file():
            (project / "docs" / "ai").mkdir(parents=True)
            shutil.copy2(config, project / "docs" / "ai" / "config.md")
        for folder in folders:
            try:
                done = subprocess.run([sys.executable, str(project / ".act" / "scripts" / "packages.py"), "plan",
                                       str(folder)], cwd=project, stdin=subprocess.DEVNULL, capture_output=True,
                                      text=True, encoding="utf-8", errors="replace", timeout=PLAN_TIMEOUT)
            except subprocess.TimeoutExpired:
                problems.append(f"{folder.name}: plan ran past {PLAN_TIMEOUT} seconds")
                continue
            if done.returncode != 0:
                reasons = (done.stdout + done.stderr).strip()
                problems.append(f"{folder.name}: the template refuses this package:\n{reasons}")
    return problems


def load_red() -> Dict[str, str]:
    """`maintainers/red.json`: `{"<id>": "<reason>"}`."""
    path = ROOT / "maintainers" / "red.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise BuildError(f"maintainers/red.json: {error}") from error
    if not isinstance(data, dict):
        raise BuildError(f"maintainers/red.json must be an object of {{\"<id>\": \"<reason>\"}}, "
                         f"not {type(data).__name__}")
    for key, value in data.items():
        if not isinstance(value, str) or not value.strip():
            raise BuildError(f"maintainers/red.json: the reason for {key!r} must be a non-empty string, "
                             f"not {value!r}")
    return data


def index_entry(info: Dict[str, object], zip_name: str, red: Dict[str, str]) -> Dict[str, object]:
    """One entry of `dist/index.json`: what `fetch` needs, then the optional fields a reader gets. A field the package
    does not have (no Contents text, no `stack` header, not red) is left out, never written empty."""
    entry: Dict[str, object] = {"version": str(info["version"]), "zip": zip_name, "sig": f"{zip_name}.sig"}
    if info["contents_text"]:
        entry["contents"] = info["contents_text"]
    if info["tools"]:
        entry["tools"] = info["tools"]
    if info["stack"]:
        entry["stack"] = info["stack"]
    reason = red.get(str(info["id"]))
    if reason is not None:
        entry["red"] = reason
    return entry


def render_site(packages: List[Dict[str, object]], red: Dict[str, str], release: Optional[str] = None,
                built: Optional[str] = None) -> str:
    """The catalogue page: plain HTML and CSS, no external resources. `release` is the tag and `built` its date; without
    a date the page says `not released`. Every text taken from a package or the repository is escaped."""
    esc = html.escape
    stamp = f"{esc(built)} (release {esc(release or '')})" if built else NOT_RELEASED
    cards: List[str] = []
    for pkg in packages:
        reason = red.get(str(pkg["id"]))
        mark = f'<p class="red">RED: {esc(reason)}</p>' if reason is not None else ""
        units = "".join(f"<dt>{esc(group)}</dt><dd>{esc(', '.join(names))}</dd>"
                        for group, names in pkg["units"].items())  # type: ignore[attr-defined]
        cards.append(
            f'<section class="pkg{" is-red" if reason is not None else ""}" id="{esc(str(pkg["id"]))}">'
            f'<h2>{esc(str(pkg["id"]))} <small>{esc(str(pkg["version"]))}</small></h2>{mark}'
            f'<p>{esc(str(pkg["contents"]))}</p>'
            f"<dl>{units}"
            f'<dt>Tools</dt><dd>{esc(", ".join(pkg["tools"]))}</dd>'  # type: ignore[arg-type]
            f'<dt>License</dt><dd>{esc(str(pkg["license"]))}</dd>'
            f'<dt>Contains code</dt><dd>{esc(str(pkg["code"]))}</dd>'
            f'<dt>Requires template</dt><dd>{esc(str(pkg["requires"]))}</dd>'
            "</dl>"
            f'<p><code>python .act/scripts/packages.py fetch {esc(str(pkg["id"]))}</code></p>'
            "</section>"
        )
    body = "\n".join(cards) if cards else "<p>No packages yet.</p>"
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>act packages</title>\n<style>\n"
        "body{font-family:sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;line-height:1.5}\n"
        ".pkg{border:1px solid #ccc;border-radius:6px;padding:.5rem 1rem;margin:1rem 0}\n"
        ".pkg.is-red{border-color:#b00020}\n.red{color:#b00020;font-weight:bold}\n"
        "dl{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem}dt{font-weight:bold}dd{margin:0}\n"
        "small{color:#555}\n"
        "</style>\n</head>\n<body>\n<h1>act packages</h1>\n"
        f"<p>Build date: {stamp}</p>\n"
        "<p>Packages for the agentic coding template, from template v2.7.0 on. Fetch one with "
        "<code>packages.py fetch &lt;id&gt;</code>, then read the plan from <code>packages.py add &lt;id&gt;</code> "
        "before you say yes.</p>\n"
        "<p>More: <a href=\"https://github.com/wrufeger/agentic-coding-template\">the template</a> · "
        "<a href=\"https://wrufeger.github.io/agentic-coding-template-docs/packages/\">"
        "packages on the documentation site</a> · "
        "<a href=\"https://wrufeger.github.io/agentic-coding-template-docs/guides/packages/\">"
        "guide: using, creating and submitting packages</a> · "
        "<a href=\"https://github.com/wrufeger/act-packages\">package repository</a></p>\n"
        f"{body}\n</body>\n</html>\n"
    )


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build package zips, dist/index.json and site/index.html.")
    parser.add_argument("--template", help="a template checkout: run its packages.py plan on every package first")
    parser.add_argument("--tag", help="the release tag whose date is the build date "
                                      "(default: the greatest tag on HEAD; none: the page says 'not released')")
    args = parser.parse_args(argv)
    try:
        folders = sorted(p for p in (ROOT / "packages").iterdir() if p.is_dir()) if (ROOT / "packages").is_dir() else []
        for leftover in [f for f in folders if not package_files(f)]:  # only caches left, e.g. after a branch switch
            print(f"skipped packages/{leftover.name} (no files besides caches)")
            folders.remove(leftover)
        infos = [read_package(folder) for folder in folders]
        if args.template:
            problems = check_with_template(Path(args.template).resolve(), folders)
            if problems:
                print("\n".join(problems), file=sys.stderr)
                return 1
        red = load_red()
        unknown = sorted(set(red) - {str(i["id"]) for i in infos})
        if unknown:
            raise BuildError(f"maintainers/red.json names packages that do not exist: {', '.join(unknown)}")
        tag = release_tag(args.tag)
        built = tag_date(tag) if tag else None
    except (BuildError, OSError, ValueError) as error:
        print(f"build: {error}", file=sys.stderr)
        return 1
    dist = ROOT / "dist"
    index: Dict[str, Dict[str, object]] = {}
    target = dist
    signed: Dict[str, bool] = {}
    refused: List[str] = []
    for folder, info in zip(folders, infos):
        name = f"{info['id']}-{info['version']}.zip"
        zip_path = dist / name
        signed[name] = zip_path.is_file() and (dist / f"{name}.sig").is_file()
        if signed[name]:
            different = differing_members(folder, zip_path)
            if different:
                refused.append(f"{info['id']} {info['version']}: dist/{name} is signed but the package changed in: "
                               f"{', '.join(different)}; raise the version in package.md")
    if refused:
        print("build: nothing written.", *refused, sep=chr(10), file=sys.stderr)
        return 1
    try:
        dist.mkdir(exist_ok=True)
        for folder, info in zip(folders, infos):
            name = f"{info['id']}-{info['version']}.zip"
            target = dist / name
            if signed[name]:
                print(f"kept dist/{name} (signed, content equal)")
            else:
                build_zip(folder, target)
                print(f"built dist/{name}")
            index[str(info["id"])] = index_entry(info, name, red)
        target = dist / "index.json"
        write_text(target, json.dumps({"packages": index}, indent=2, sort_keys=True) + "\n")
        target = ROOT / "site" / "index.html"
        write_text(target, render_site(infos, red, tag, built))
    except OSError as error:
        print(f"build: cannot write {target}: {error}", file=sys.stderr)
        return 1
    print(f"wrote dist/index.json and site/index.html ({len(infos)} packages)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
