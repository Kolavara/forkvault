"""Entry point: ``python -m bench.run [--out-dir bench] [--iterations N] [--quick]``.

Writes ``results.json`` (machine-readable) and ``RESULTS.md`` (rendered from it).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from bench.report import render
from bench.suite import run_all

DEFAULT_ITERATIONS = 40
QUICK_ITERATIONS = 3


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m bench.run", description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--iterations", type=int, default=None)
    parser.add_argument("--quick", action="store_true", help="few iterations (CI / tests)")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    iterations = args.iterations or (QUICK_ITERATIONS if args.quick else DEFAULT_ITERATIONS)
    if iterations < 1:
        sys.stderr.write("--iterations must be >= 1\n")
        return 2
    doc = run_all(iterations)
    out: Path = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(
        json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    (out / "RESULTS.md").write_text(render(doc), encoding="utf-8", newline="\n")
    summary = doc["safety"]["summary"]
    sys.stdout.write(
        f"safety: {summary['attacks_caught']}/{summary['attacks_attempted']} caught, "
        f"{summary['unintended_live_mutations']} unintended live mutations\n"
        f"wrote {out / 'results.json'} and {out / 'RESULTS.md'}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
