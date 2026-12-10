"""The one command: ``obsplan serve`` starts the planner and opens it in your browser."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _choose_data_dir(given: str | None) -> None:
    """Use ``--data PATH`` (and remember it), or ask once in the terminal on the first start."""
    from .settings import settings
    if given:
        print(f"Data folder: {settings.set_data_dir(given)}")
        return
    if settings.configured:
        return
    path = settings.data_dir
    if sys.stdin.isatty():
        print("obsplan keeps your runs, backups and exports in one folder of your choice.")
        ans = input(f"Data folder [{path}]: ").strip()
        path = Path(ans).expanduser() if ans else path
    print(f"Data folder: {settings.set_data_dir(path)}  (change it later with `obsplan serve --data PATH`)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="obsplan", description="Observing planner for Keck/KCWI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="start the planner and open it in your browser")
    s.add_argument("--data", metavar="PATH", help="keep your runs in this folder from now on")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--offline", action="store_true", help="never use the network; cached images and lookups only")
    s.add_argument("--no-browser", action="store_true", help="don't open a browser window")
    a = ap.parse_args(argv)
    if not os.environ.get("OBSPLAN_DATA"):
        _choose_data_dir(a.data)
    if a.offline:
        os.environ["OBSPLAN_OFFLINE"] = "1"
    from .web.app import serve
    serve(port=a.port, open_browser=not a.no_browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())
