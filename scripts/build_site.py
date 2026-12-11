#!/usr/bin/env python3
"""Build the planula.dev bundle: landing page at `/`, docs at `/docs/`.

The landing page is hand-written static HTML (no build step, no framework);
the docs are the same MkDocs site that GitHub Pages would serve, built with
`site_url` pointing at https://planula.dev/docs/ so every relative link and
asset resolves under that prefix.

    uv run --group docs python scripts/build_site.py   # -> dist-site/
    npx wrangler pages deploy dist-site --project-name planula

Cloudflare Pages reads `_headers` and `_redirects` from the output root, so
they are copied verbatim. Nothing here needs a network connection.
"""

from __future__ import annotations

import datetime as dt
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
OUT = ROOT / "dist-site"
DOCS_OUT = OUT / "docs"


def _run(cmd: list[str]) -> None:
    print("+", " ".join(cmd))
    try:
        subprocess.run(cmd, cwd=ROOT, check=True)
    except subprocess.CalledProcessError:
        if "mkdocs" in cmd:
            print(
                "mkdocs is in the `docs` dependency group: "
                "run `uv run --group docs python scripts/build_site.py`.",
                file=sys.stderr,
            )
        raise


# Authoring notes stay in the repo; they are not part of the deployed site.
_SKIP = {"README.md"}


def _copy_tree(src: Path, dest: Path) -> None:
    for item in src.iterdir():
        if item.name in _SKIP:
            continue
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)


def _sitemap() -> str:
    urls = ["https://planula.dev/"]
    for page in sorted(DOCS_OUT.rglob("index.html")):
        rel = page.relative_to(DOCS_OUT)
        path = rel.parent.as_posix()
        urls.append("https://planula.dev/docs/" + ("" if path == "." else path + "/"))
    body = "".join(f"  <url><loc>{u}</loc></url>\n" for u in urls)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{body}</urlset>\n"
    )


def main() -> int:
    if not (WEB / "index.html").is_file():
        print("error: web/index.html is missing", file=sys.stderr)
        return 1
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    # Docs first: Material writes into a directory that must already exist.
    _run(
        [
            sys.executable,
            "-m",
            "mkdocs",
            "build",
            "--strict",
            "--site-dir",
            str(DOCS_OUT),
        ]
    )
    _copy_tree(WEB, OUT)

    # Stamp the landing page with when it was built. Cloudflare rewrites HTML
    # at the edge (it injects its analytics snippet), so comparing the deployed
    # document byte for byte always says "different"; comparing this marker
    # answers the question actually being asked, which is "is that build mine".
    index = OUT / "index.html"
    stamp = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    html_text = index.read_text(encoding="utf-8")
    if "</head>" in html_text:
        index.write_text(
            html_text.replace(
                "</head>", f'<meta name="planula-build" content="{stamp}">\n</head>', 1
            ),
            encoding="utf-8",
        )
    # One copy of the screenshots, in docs/assets so the README, the docs and
    # the landing page cannot drift. `web/` used to carry its own copies.
    shots = ROOT / "docs" / "assets" / "screenshots"
    if shots.is_dir():
        target = OUT / "assets" / "screenshots"
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(shots, target)
    (OUT / "sitemap.xml").write_text(_sitemap())

    # Pages' 404 page: send lost visitors to the catalog/docs rather than a
    # bare Cloudflare error. Root-relative so it works on any preview URL.
    (OUT / "404.html").write_text(
        """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Not found — Planula</title>
<style>
 body{margin:0;min-height:100vh;display:grid;place-items:center;background:#06111b;color:#e6eff6;
      font:16px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
 a{color:#3ecfc0} main{max-width:34rem;padding:2rem;text-align:center}
 h1{font-size:2rem;letter-spacing:-.03em;margin:0 0 .5rem} p{color:#90adc1}
 code{font-family:ui-monospace,Menlo,monospace;color:#f5c451}
</style></head><body><main>
<h1>That page swam off.</h1>
<p>The reef is <a href="/">this way</a>, and the docs start at
<a href="/docs/">/docs/</a>.</p>
<p><code>planula get org/model</code> still works.</p>
</main></body></html>
"""
    )

    total = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    pages = sum(1 for _ in OUT.rglob("*.html"))
    print(f"built {pages} pages, {total / 1e6:.1f} MB -> {OUT.relative_to(ROOT)}")
    print(f"  landing  /    ({time.strftime('%Y-%m-%d %H:%M')})")
    print("  docs     /docs/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
