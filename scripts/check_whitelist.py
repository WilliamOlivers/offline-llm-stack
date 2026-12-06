#!/usr/bin/env python3
"""Check Python dependencies against the approved software list.

Direct dependencies (requirements*.in) must all be approved. Packages that only appear in the lock
files are reported; with --strict they fail too.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.\-]*)")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def names(path: Path) -> set[str]:
    found = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if not line or line.startswith("-"):
            continue
        m = NAME.match(line)
        if m:
            found.add(norm(m.group(1)))
    return found


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--whitelist", default=str(ROOT / "infra" / "whitelist.txt"))
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args()
    root = Path(args.root)

    approved = names(Path(args.whitelist))
    direct: set[str] = set()
    for f in root.glob("requirements*.in"):
        direct |= names(f)
    locked: set[str] = set()
    for f in root.glob("requirements*.lock"):
        locked |= names(f)

    bad_direct = sorted(direct - approved)
    transitive = sorted((locked - direct) - approved)
    if bad_direct:
        print("NOT APPROVED (direct dependencies):", ", ".join(bad_direct))
    if transitive:
        label = "NOT APPROVED (transitive)" if args.strict else "to include in the approval request (transitive)"
        print(f"{label}: {', '.join(transitive)}")
    if bad_direct or (args.strict and transitive):
        return 1
    print(f"OK: {len(direct)} direct dependencies approved, {len(transitive)} transitive not listed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
