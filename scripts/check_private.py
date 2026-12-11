"""Check that nothing private is about to be published.

    python scripts/check_private.py

List words that must never appear in the repository, one per line (your own target names,
proposal IDs, collaborators, your user name...), in ``~/.obsplan/private_terms.txt``.  That file
stays on your computer.  The check reads every file git would publish (tracked, or untracked and
not ignored), binary files included, and also looks for home-folder paths and for databases
other than the test fixture.  Matching ignores case; a term must start a word.

Exit status 0 means clean.  To run it before every push:

    printf '#!/bin/sh\npython scripts/check_private.py\n' > .git/hooks/pre-push && chmod +x .git/hooks/pre-push
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME_PATH = re.compile(rb"/(?:Users|home)/[A-Za-z0-9._-]+")
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "build", "dist", "obsplan-data", ".obsplan", "__MACOSX"}


def published_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT,
                             capture_output=True, check=True).stdout
        return [ROOT / f for f in out.decode().split("\0") if f and (ROOT / f).is_file()]
    except (OSError, subprocess.CalledProcessError):        # not a git checkout yet: every file but build leftovers
        return [p for p in sorted(ROOT.rglob("*")) if p.is_file()
                and not any(part in SKIP_DIRS or part.endswith(".egg-info") for part in p.relative_to(ROOT).parts)]


def tracked_but_ignored() -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files", "--cached", "--ignored", "--exclude-standard", "-z"], cwd=ROOT,
                             capture_output=True, check=True).stdout
        return [f for f in out.decode().split("\0") if f]
    except (OSError, subprocess.CalledProcessError):
        return []


def private_terms() -> list[str]:
    f = Path.home() / ".obsplan" / "private_terms.txt"
    if not f.exists():
        return []
    return [t.strip() for t in f.read_text().splitlines() if t.strip() and not t.startswith("#")]


def main() -> int:
    terms = private_terms()
    pats = [(t, re.compile(rb"(?<![A-Za-z0-9])" + re.escape(t.encode()), re.I)) for t in terms]
    problems = []
    files = published_files()
    for p in files:
        rel = p.relative_to(ROOT)
        if p.suffix == ".sqlite" and rel.parts[:2] != ("tests", "fixtures"):
            problems.append(f"{rel}: a database (your runs belong in your data folder)")
        if p.name == ".DS_Store" or "__MACOSX" in rel.parts:
            problems.append(f"{rel}: a macOS leftover")
        data = p.read_bytes()
        if rel.as_posix() != "scripts/check_private.py":
            for m in sorted(set(HOME_PATH.findall(data))):
                problems.append(f"{rel}: a home-folder path, {m.decode(errors='replace')}")
        for t, rx in pats:
            if rx.search(data):
                problems.append(f"{rel}: private term {t!r}")
    if problems:
        print("Not clean:")
        for x in problems:
            print("  " + x)
        tracked = tracked_but_ignored()
        if tracked:
            print(f"\n{len(tracked)} of these files are in git although .gitignore lists them (they were added before the\n"
                  "rule existed).  To take them out of git, leaving the files on your disk:\n\n"
                  "    git rm -r -q --cached . && git add -A && git commit -m \"Stop tracking ignored files\"\n")
        elif not (ROOT / ".gitignore").exists():
            print("\nThere is no .gitignore in this folder, so git publishes everything in it.  Copy .gitignore from the\n"
                  "download (it is a hidden file: use  cp -R observing-planner/. .  rather than dragging files in Finder).\n")
        return 1
    print(f"Clean: {len(files)} files, {len(terms)} private terms checked"
          + ("" if terms else " (none listed in ~/.obsplan/private_terms.txt)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
