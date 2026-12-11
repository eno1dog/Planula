#!/usr/bin/env python3
"""Release gate: fail fast when version metadata disagrees with itself.

Run locally before tagging, and in CI on every tag:

    uv run python scripts/check_release.py            # consistency only
    uv run python scripts/check_release.py --tag v0.1.0

Exits 0 when everything lines up, 1 with a list of problems otherwise.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 only
    print("error: Python 3.11+ required (tomllib)", file=sys.stderr)
    raise SystemExit(2) from None

ROOT = Path(__file__).resolve().parent.parent
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:[-+].*)?$")

# A second GitHub org in the tree means a dead link on PyPI and in SECURITY.md.
# `internal/` is private notes, the build outputs are generated, and the
# checklist quotes the string on purpose (it tells you to grep for it).
# Split so this file does not itself contain the string it looks for.
FOREIGN_ORG = re.compile("planula" + "-ai")
SCANNED = (
    "*.md",
    "*.yml",
    "*.yaml",
    "*.toml",
    "*.py",
    "*.cff",
    "*.html",
    "*.txt",
    "*.rb",
    # Licence and notice files ship in every wheel and sdist, and one of them
    # named a GitHub org that does not exist. They have no extension, so the
    # glob above skipped exactly the file a downstream packager reads.
    "LICENSE",
    "LICENSE-CATALOG",
    "NOTICE",
)
SKIPPED_DIRS = {"internal", "dist-site", "site", "dist", "build", "node_modules", ".git", ".venv"}
SKIPPED_FILES = {"governance/RELEASE-CHECKLIST.md"}


def _foreign_org_files() -> list[str]:
    hits = []
    for pattern in SCANNED:
        for path in ROOT.rglob(pattern):
            rel = path.relative_to(ROOT)
            if set(rel.parts) & SKIPPED_DIRS or rel.as_posix() in SKIPPED_FILES:
                continue
            if FOREIGN_ORG.search(path.read_text(errors="ignore")):
                hits.append(rel.as_posix())
    return sorted(hits)


def _pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def _init_version() -> str:
    text = (ROOT / "planula" / "__init__.py").read_text()
    m = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not m:
        raise SystemExit("planula/__init__.py has no __version__ assignment")
    return m.group(1)


def check(*, tag: str | None = None) -> list[str]:
    problems: list[str] = []
    project = _pyproject()["project"]
    version = project["version"]
    init_version = _init_version()

    if version != init_version:
        problems.append(
            f"version mismatch: pyproject.toml has {version}, "
            f"planula/__init__.py has {init_version}"
        )

    if not SEMVER.match(version):
        problems.append(f"version {version!r} is not SemVer (MAJOR.MINOR.PATCH)")

    changelog = (ROOT / "CHANGELOG.md").read_text()
    if f"## [{version}]" not in changelog:
        problems.append(f"CHANGELOG.md has no '## [{version}]' section")

    if tag is not None:
        expected = f"v{version}"
        if tag != expected:
            problems.append(f"git tag {tag!r} != expected {expected!r}")

        formula = ROOT / "packaging" / "homebrew" / "planula.rb"
        if formula.is_file():
            text = formula.read_text()
            if f"/download/v{version}/planula-{version}.tar.gz" not in text:
                problems.append(
                    f"packaging/homebrew/planula.rb does not point at v{version}'s sdist"
                )
            if 'sha256 "0000000000000000000000000000000000000000000000000000000000000000"' in text:
                problems.append(
                    "packaging/homebrew/planula.rb still has the placeholder sha256; "
                    "build the sdist at this commit (SOURCE_DATE_EPOCH=$(git log -1 "
                    "--pretty=%ct)), copy its digest into the formula, commit that, "
                    "then tag — the formula is not inside the sdist, so the digest "
                    "does not depend on itself"
                )

    licence = project.get("license")
    if isinstance(licence, dict):
        problems.append(
            "license uses the deprecated table form; use a PEP 639 expression "
            '(license = "Apache-2.0")'
        )
    for name in ("LICENSE", "NOTICE", "LICENSE-CATALOG"):
        if not (ROOT / name).is_file():
            problems.append(f"missing {name}")
    if "license-files" not in project:
        problems.append("pyproject.toml is missing license-files (PEP 639)")

    html = ROOT / "planula" / "webui.html"
    if not html.is_file():
        problems.append("planula/webui.html is missing (the wheel would break `planula web`)")

    citation = (ROOT / "CITATION.cff").read_text()
    if f"version: {version}" not in citation:
        problems.append(f"CITATION.cff does not say version: {version}")

    # RFC 9116: an Expires in the past means a reporter is told to ignore the
    # file. Catch it here rather than on the day it lapses.
    sec_txt = ROOT / "web" / ".well-known" / "security.txt"
    if sec_txt.is_file():
        import datetime as _dt

        m = re.search(r"^Expires:\s*(\S+)", sec_txt.read_text(), re.MULTILINE)
        if not m:
            problems.append("web/.well-known/security.txt has no Expires field")
        else:
            try:
                when = _dt.datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
            except ValueError:
                problems.append(f"security.txt Expires is not ISO 8601: {m.group(1)!r}")
            else:
                if when <= _dt.datetime.now(_dt.UTC):
                    problems.append("web/.well-known/security.txt has expired — update Expires")

    for name in _foreign_org_files():
        problems.append(f"{name} mentions the nonexistent second org")

    readme = (ROOT / "README.md").read_text()
    if "docs/assets/badges/" not in readme:
        problems.append("README.md does not use the local badges in docs/assets/badges/")

    # The version badge is generated from __init__.py; a bump that forgets to
    # re-render ships a README that lies about the release.
    import sys as _sys

    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    import make_badges  # noqa: PLC0415 — sibling script, same directory

    for path, svg in make_badges.build().items():
        if not path.is_file() or path.read_text() != svg:
            problems.append(f"stale badge: {path.relative_to(ROOT)} (run scripts/make_badges.py)")

    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tag", help="Git tag being released, e.g. v0.1.0")
    args = ap.parse_args(argv)

    problems = check(tag=args.tag)
    if problems:
        print("release check FAILED:", file=sys.stderr)
        for p in problems:
            print(f"  ✗ {p}", file=sys.stderr)
        return 1
    print(f"release check OK — {_pyproject()['project']['version']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
