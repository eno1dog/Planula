#!/usr/bin/env python3
"""Render the README badges as local SVG files.

Why local: hosted badge services are one more network dependency, and the
`github.com/<owner>/<repo>/actions/...` badges 404 while a repository is
private — which is exactly when you are looking at the README. These files are
generated from `pyproject.toml` and `planula/__init__.py`, so the version badge
cannot drift, and they render on GitHub, in an offline clone, and in the docs
site alike.

    uv run python scripts/make_badges.py           # rewrite docs/assets/badges
    uv run python scripts/make_badges.py --check    # exit 1 if stale (CI gate)

`check_release.py` calls the --check path, so a version bump that forgets the
badges fails the release gate instead of shipping a lie.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 only
    print("error: Python 3.11+ required (tomllib)", file=sys.stderr)
    raise SystemExit(2) from None

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "assets" / "badges"

# On-brand flat badges: deep-sea label, coral or teal value, white text.
LABEL_BG = "#0e2438"
VALUE_BG = "#ff7059"
VALUE_BG_ALT = "#2aa79b"
INK = "#ffffff"
FONT = "Verdana,Geneva,DejaVu Sans,sans-serif"

BADGES = (
    # (filename, label, value, alt colour?)
    ("version.svg", "version", "{version}", False),
    ("python.svg", "python", "{python}", True),
    ("license.svg", "license", "{license}", True),
    ("catalog-license.svg", "catalog", "{catalog}", False),
    # Status badges cannot be fetched from a private repository (the
    # github.com/<owner>/<repo>/actions badge 404s without auth), so these
    # render locally too and link to the live page. Swap them for the hosted
    # status badges once the repository is public — see governance/RELEASE-CHECKLIST.md.
    ("ci.svg", "ci", "GitHub Actions", True),
    ("codeql.svg", "codeql", "enabled", False),
    ("scorecard.svg", "scorecard", "OpenSSF", True),
)


def _pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def _version() -> str:
    text = (ROOT / "planula" / "__init__.py").read_text()
    for line in text.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("planula/__init__.py has no __version__ assignment")


def _python_floor() -> str:
    requires = _pyproject()["project"].get("requires-python", ">=3.11")
    # ">=3.11,<3.14" -> "3.11-3.13": the upper bound is exclusive, so the last
    # supported minor is one below it. A bare floor becomes "3.11+".
    parts = [p.strip() for p in requires.split(",")]
    lower = next((p[2:] for p in parts if p.startswith(">=")), "3.11")
    upper = next((p[1:] for p in parts if p.startswith("<") and not p.startswith("<=")), "")
    if upper:
        try:
            major, minor = upper.split(".")[:2]
            return f"{lower}-{major}.{int(minor) - 1}"
        except ValueError:
            return f"{lower}+"
    return f"{lower}+"


def _values() -> dict:
    project = _pyproject()["project"]
    license_expr = project.get("license")
    if isinstance(license_expr, dict):
        license_expr = license_expr.get("text") or license_expr.get("file")
    return {
        "version": "v" + _version(),
        "python": _python_floor(),
        "license": str(license_expr or "Apache-2.0"),
        "catalog": "CC0-1.0",
    }


def _width(text: str) -> float:
    # Verdana 11px averages ~6.6px per char; badges are forgiving.
    return max(28.0, len(text) * 6.6 + 12)


def render(label: str, value: str, alt: bool) -> str:
    lw, vw = _width(label), _width(value)
    total = round(lw + vw)
    lw, vw = round(lw), round(vw)
    x = round(lw + vw / 2)
    bg = VALUE_BG_ALT if alt else VALUE_BG
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{total}" height="20" \
role="img" aria-label="{label}: {value}">
  <title>{label}: {value}</title>
  <linearGradient id="s" x2="0" y2="100%">
    <stop offset="0" stop-color="#ffffff" stop-opacity=".12"/>
    <stop offset="1" stop-color="#000000" stop-opacity=".10"/>
  </linearGradient>
  <clipPath id="r"><rect width="{total}" height="20" rx="4" fill="#fff"/></clipPath>
  <g clip-path="url(#r)">
    <rect width="{lw}" height="20" fill="{LABEL_BG}"/>
    <rect x="{lw}" width="{vw}" height="20" fill="{bg}"/>
    <rect width="{total}" height="20" fill="url(#s)"/>
  </g>
  <g fill="{INK}" text-anchor="middle" font-family="{FONT}" font-size="11">
    <text x="{round(lw / 2)}" y="14" fill="#c8dced">{label}</text>
    <text x="{x}" y="14" font-weight="bold">{value}</text>
  </g>
</svg>
"""


def build() -> dict[Path, str]:
    values = _values()
    return {
        OUT / name: render(label, fmt.format(**values), alt) for name, label, fmt, alt in BADGES
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="verify, do not write")
    args = ap.parse_args()

    stale = []
    for path, svg in build().items():
        if args.check:
            if not path.is_file() or path.read_text() != svg:
                stale.append(path.relative_to(ROOT))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(svg)

    if not args.check:
        print(f"wrote {len(BADGES)} badge(s) to {OUT.relative_to(ROOT)}")
        return 0
    if stale:
        print("stale badges (run scripts/make_badges.py):", file=sys.stderr)
        for p in stale:
            print(f"  {p}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
