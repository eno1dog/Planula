#!/usr/bin/env python3
"""Fail when a workflow uses an action by a mutable ref.

A tag or branch can be force-pushed upstream, and the next run executes
whatever it points at with this repository's token — `contents: write`,
`packages: write` or `id-token: write` depending on the job. A commit SHA
cannot move, so every `uses:` must name one, with the version in a comment
(Dependabot keeps the pair in sync).

Local actions (`./path`) are fine: they come from this commit.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

WORKFLOWS = Path(".github/workflows")
PINNED = re.compile(r"^[0-9a-f]{40}$")
USES = re.compile(r"uses:\s*(\S+)")


def main() -> int:
    bad: list[str] = []
    files = sorted(WORKFLOWS.glob("*.y*ml")) if WORKFLOWS.is_dir() else []
    if not files:
        print(f"check_actions_pinned: no workflows under {WORKFLOWS}", file=sys.stderr)
        return 2
    for path in files:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            match = USES.search(line)
            if not match:
                continue
            ref = match.group(1).split("#", 1)[0].strip().strip("'\"")
            if ref.startswith("./"):
                continue
            if "@" not in ref:
                bad.append(f"{path}:{number}: {ref} has no @ref")
                continue
            _action, _, pin = ref.rpartition("@")
            if not PINNED.match(pin):
                bad.append(f"{path}:{number}: {ref} is a mutable ref")
    if bad:
        print("unpinned GitHub Actions:", file=sys.stderr)
        for line in bad:
            print(f"  {line}", file=sys.stderr)
        print(
            "\npin the commit SHA and keep the version in a comment:\n"
            "  uses: actions/checkout@<40 hex> # v7",
            file=sys.stderr,
        )
        return 1
    print(f"actions pinned — {len(files)} workflow file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
