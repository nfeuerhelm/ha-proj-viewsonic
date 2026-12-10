"""Run the mock projector: python -m mock_projector [--port 4661] [--control-port 8080]."""

from __future__ import annotations

import argparse
import asyncio
import logging

from .projector import MockProjector


async def _main(args: argparse.Namespace) -> None:
    projector = MockProjector(args.host, args.port)
    projector.state.power = args.power
    projector.state.warmup = args.warmup
    projector.state.cooldown = args.cooldown
    await projector.start()
    await projector.start_control_api(args.host, args.control_port)
    try:
        await asyncio.Event().wait()  # run until interrupted
    finally:
        await projector.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Fake ViewSonic projector for testing")
    parser.add_argument("--host", default="0.0.0.0", help="Address to listen on (default: all)")
    parser.add_argument("--port", type=int, default=4661, help="Projector control port (default: 4661)")
    parser.add_argument("--control-port", type=int, default=8080, help="HTTP control API port (default: 8080)")
    parser.add_argument("--power", default="off", choices=["off", "on"], help="Initial power state")
    parser.add_argument("--warmup", type=float, default=3.0, help="Seconds spent warming up (default: 3)")
    parser.add_argument("--cooldown", type=float, default=3.0, help="Seconds spent cooling down (default: 3)")
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(_main(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
