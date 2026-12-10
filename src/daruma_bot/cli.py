"""Command line interface. Default mode is the device-free simulation."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from .config import GameConfig
from .simulation import SCENARIOS, SimulationResult, run_simulation
from .vision import DEFAULT_MODEL_PATH

MODES = ("simulation", "vision", "live")
LIVE_ACK = "--i-have-completed-the-safety-checklist"

log = logging.getLogger("daruma_bot")


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser (also used by the manifest consistency test)."""
    parser = argparse.ArgumentParser(
        prog="daruma-bot",
        description="DarumaBot: reverse Red Light, Green Light for Palmimo.",
    )
    parser.add_argument(
        "--mode",
        choices=MODES,
        default="simulation",
        help="simulation: no devices. vision: camera + face/voice, virtual motion (servos never connected). "
        "live: real motion, CLI-only, needs the safety acknowledgement flag and typed ARM.",
    )
    parser.add_argument("--difficulty", type=int, choices=(1, 2, 3), default=2, help="1=easy, 2=normal, 3=hard")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="demo", help="simulation script")
    parser.add_argument("--seed", type=int, default=0, help="seed for voice-line variants")
    parser.add_argument("--round-seconds", type=float, default=45.0, help="round timeout in seconds")
    parser.add_argument("--voice", action="store_true", help="speak Japanese lines (local TTS)")
    parser.add_argument("--model-path", type=Path, default=DEFAULT_MODEL_PATH, help="face landmarker model")
    parser.add_argument("--no-model-download", action="store_true", help="fail instead of downloading the model once")
    parser.add_argument(LIVE_ACK, dest="live_ack", action="store_true", help="required for --mode live")
    parser.add_argument("--list-scenarios", action="store_true", help="list simulation scenarios and exit")
    parser.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING"))
    return parser


def print_result(result: SimulationResult) -> None:
    """Print a human-readable summary of a simulation."""
    lat = result.stop_latencies
    print("--- DarumaBot simulation summary ---")
    print(f"scenario       : {result.scenario}")
    print(f"outcome        : {result.outcome} ({result.reason})")
    print(f"catches        : {result.catches}")
    print(f"progress       : {result.progress} episodes")
    print(f"bursts started : {result.episodes} (robot moves: {result.robot_moves})")
    print(f"virtual travel : {result.virtual_travel_s:.3f} s of commanded motion")
    if lat:
        print(f"stop latency   : max {max(lat) * 1000:.0f} ms (simulated; not a physical measurement)")
    print("voice lines    :")
    for name, expression, line in result.effects:
        if line:
            print(f"  [{name}/{expression}] {line}")


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        sdk_version = version("palmimo-sdk")
    except PackageNotFoundError:
        sdk_version = "missing"
    log.info(
        "event=startup mode=%s difficulty=%d app_id=%s palmimo_sdk=%s",
        args.mode,
        args.difficulty,
        os.environ.get("PALMIMO_APP_ID", "(outside Portal)"),
        sdk_version,
    )
    if args.list_scenarios:
        for name, spec in sorted(SCENARIOS.items()):
            print(f"{name:22s} {spec.description}")
        return 0
    if not 10.0 <= args.round_seconds <= 120.0:
        log.error("event=bad_argument round_seconds must be within 10..120")
        return 2
    if args.mode == "simulation":
        result = run_simulation(args.scenario, args.difficulty, args.seed, round_timeout_s=args.round_seconds)
        print_result(result)
        return 0
    if args.mode == "live" and not args.live_ack:
        log.error("event=live_refused reason='missing %s; read docs/SAFETY.md first'", LIVE_ACK)
        return 2
    if args.mode == "live":
        log.warning("event=live_unvalidated note='live motion has not passed hardware acceptance'")
    from .app import run_device_mode

    config = GameConfig.for_difficulty(args.difficulty, round_timeout_s=args.round_seconds)
    return run_device_mode(
        args.mode,
        config,
        seed=args.seed,
        voice=args.voice,
        model_path=args.model_path,
        allow_model_download=not args.no_model_download,
    )


if __name__ == "__main__":
    sys.exit(main())
