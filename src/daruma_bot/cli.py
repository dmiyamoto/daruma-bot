"""Command line interface. Default mode is the device-free simulation."""

from __future__ import annotations

import argparse
import logging
import os
import random
import sys
import time
from collections.abc import Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from .clock import PacedVirtualClock, VirtualClock
from .config import GameConfig
from .simulation import SCENARIOS, SimulationResult, run_simulation
from .vision import DEFAULT_MODEL_PATH

MODES = ("simulation", "camera-check", "vision", "live")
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
        help="simulation: no devices. camera-check: head camera only, logs eye measurements. "
        "vision: camera + face/voice, virtual motion (servos never connected). "
        "live: real motion, requires safety acknowledgement; CLI needs typed ARM.",
    )
    parser.add_argument("--difficulty", type=int, choices=(1, 2, 3), default=2, help="1=easy, 2=normal, 3=hard")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="demo", help="simulation script")
    parser.add_argument("--seed", type=int, default=0, help="seed for voice-line variants")
    parser.add_argument("--round-seconds", type=float, default=45.0, help="round timeout in seconds")
    parser.add_argument("--voice", action="store_true", help="speak Japanese lines")
    parser.add_argument(
        "--tts",
        choices=("local", "openai"),
        default="local",
        help="voice engine for --voice: local Piper (offline) or OpenAI TTS (needs OPENAI_API_KEY and network; "
        "falls back to local)",
    )
    parser.add_argument(
        "--realtime",
        action="store_true",
        help="simulation: run at wall-clock speed so the round can be watched (default: instant)",
    )
    parser.add_argument(
        "--face",
        action="store_true",
        help="simulation: show expressions on the robot's face display (servos are never used)",
    )
    parser.add_argument("--model-path", type=Path, default=DEFAULT_MODEL_PATH, help="face landmarker model")
    parser.add_argument("--no-model-download", action="store_true", help="fail instead of downloading the model once")
    parser.add_argument(LIVE_ACK, dest="live_ack", action="store_true", help="required for --mode live")
    parser.add_argument(
        "--gait", choices=("creep", "forward"), default="forward", help="live: SDK gait for sneaking (creep is slowest)"
    )
    parser.add_argument("--check-seconds", type=float, default=60.0, help="camera-check: how long to log")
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


def run_simulation_cli(args: argparse.Namespace) -> SimulationResult:
    """Run the simulation, optionally paced in real time and shown on the face display/voice."""
    clock = PacedVirtualClock(start=100.0) if args.realtime else VirtualClock(start=100.0)
    log.info(
        "event=simulation_start scenario=%s realtime=%s face=%s voice=%s tts=%s note='servos unused'",
        args.scenario,
        args.realtime,
        args.face,
        args.voice,
        args.tts,
    )
    if not (args.face or args.voice):
        return run_simulation(
            args.scenario, args.difficulty, args.seed, round_timeout_s=args.round_seconds, clock=clock
        )

    from .app import open_display, open_speaker
    from .effects import PalmimoEffectSink

    display = open_display() if args.face else None
    speaker = open_speaker(args.voice, args.tts)
    sink = PalmimoEffectSink(display, speaker, random.Random(args.seed))
    try:
        result = run_simulation(
            args.scenario,
            args.difficulty,
            args.seed,
            round_timeout_s=args.round_seconds,
            clock=clock,
            device_effects=sink,
        )
        # Let the final reaction be shown/spoken before the process exits.
        if not sink.wait_idle(timeout=15.0):
            log.warning("event=effects_not_finished")
        time.sleep(1.0)
        return result
    finally:
        sink.close()
        if speaker is not None:
            speaker.close()
        if display is not None:
            display.disconnect()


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
        print_result(run_simulation_cli(args))
        return 0
    if args.mode == "camera-check":
        from .app import run_camera_check

        return run_camera_check(
            model_path=args.model_path,
            allow_model_download=not args.no_model_download,
            seconds=args.check_seconds,
        )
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
        tts=args.tts,
        gait=args.gait,
        live_ack=args.live_ack,
        model_path=args.model_path,
        allow_model_download=not args.no_model_download,
    )


if __name__ == "__main__":
    sys.exit(main())
