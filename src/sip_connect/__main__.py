"""Run the sip-connect server: `uv run sip-connect`."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the one-click SIP connect server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--env-file", default=".env")
    args = parser.parse_args()
    env_file = args.env_file if Path(args.env_file).exists() else None
    uvicorn.run(
        "sip_connect.api:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        env_file=env_file,
    )


if __name__ == "__main__":
    main()
