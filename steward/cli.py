"""Stdlib argparse command-line interface for steward."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from steward.expertise import (
    DEFAULT_HALF_LIFE_DAYS,
    DEFAULT_TOP_N,
    compute_expertise,
)
from steward.owners import DEFAULT_MAX_LOAD, generate_codeowners

_PATH_HELP = "Repository path (default: current directory)."
_HALF_LIFE_HELP = "Half-life in days for the decay function (default: 365)."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="steward",
        description="Recency-weighted git authorship tools.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    exp = sub.add_parser("expertise", help="Show top experts per file.")
    exp.add_argument("path", nargs="?", default=".", help=_PATH_HELP)
    exp.add_argument(
        "--half-life",
        dest="half_life_days",
        type=float,
        default=DEFAULT_HALF_LIFE_DAYS,
        help=_HALF_LIFE_HELP,
    )
    exp.add_argument(
        "--top",
        dest="top_n",
        type=int,
        default=DEFAULT_TOP_N,
        help="Number of experts to show per file (default: 3).",
    )

    gen = sub.add_parser("generate", help="Generate a balanced CODEOWNERS file.")
    gen.add_argument("path", nargs="?", default=".", help=_PATH_HELP)
    gen.add_argument(
        "--write",
        action="store_true",
        help="Write .github/CODEOWNERS instead of printing to stdout.",
    )
    gen.add_argument(
        "--max-load",
        dest="max_load",
        type=int,
        default=DEFAULT_MAX_LOAD,
        help=f"Maximum number of paths per owner (default: {DEFAULT_MAX_LOAD}).",
    )
    gen.add_argument(
        "--half-life",
        dest="half_life_days",
        type=float,
        default=DEFAULT_HALF_LIFE_DAYS,
        help=_HALF_LIFE_HELP,
    )
    gen.add_argument(
        "--fallback",
        default=None,
        help="Owner for the '*' fallback rule (default: repo-wide top expert).",
    )
    return parser


def _cmd_expertise(args: argparse.Namespace) -> int:
    repo = Path(args.path).resolve()
    results = compute_expertise(
        repo,
        half_life_days=args.half_life_days,
        top_n=args.top_n,
    )
    if not results:
        print(f"No git history found in {repo}.")
        return 0
    width = max(len(path) for path in results)
    rows = [
        (path, ", ".join(f"{author} ({score:.1f})" for author, score in experts))
        for path, experts in results.items()
    ]
    names_width = max(len(names) for _, names in rows)
    for path, names in rows:
        print(f"{path:<{width}}  {names:>{names_width}}")
    return 0


def _cmd_generate(args: argparse.Namespace) -> int:
    if args.max_load < 1:
        print("error: --max-load must be >= 1", file=sys.stderr)
        return 2
    repo = Path(args.path).resolve()
    content = generate_codeowners(
        repo,
        half_life_days=args.half_life_days,
        max_load=args.max_load,
        fallback=args.fallback,
    )
    if content is None:
        print(f"No git history found in {repo}.")
        return 0
    if args.write:
        target = repo / ".github" / "CODEOWNERS"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and target.read_text(encoding="utf-8") == content:
            # Already up to date: leave the file untouched and stay silent so
            # repeated --write runs are idempotent no-ops.
            return 0
        target.write_text(content, encoding="utf-8")
        print(f"Wrote {target}")
    else:
        sys.stdout.write(content)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "expertise":
        return _cmd_expertise(args)
    if args.command == "generate":
        return _cmd_generate(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
