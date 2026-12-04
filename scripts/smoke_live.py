"""Live self-check of the running server (level 2 of the tests, docs/20-freedom-plan.md):

    docker compose exec studio python scripts/smoke_live.py

Prints the same report as /selftest; exit code 1 when a check failed.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import selftest  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.services import build_services  # noqa: E402


async def main() -> int:
    s = build_services(get_settings())
    results = await selftest.run(s)
    print(selftest.report(results))
    return 1 if any(r[0] == "fail" for r in results) else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
