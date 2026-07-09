from __future__ import annotations

import argparse

from .server import run_server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="智能网关 Edge IM adapter")
    parser.add_argument("--config", default="config/im-adapter.example.json")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    run_server(args.config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

