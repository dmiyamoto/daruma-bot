"""palmimo.toml follows docs app-manifest.md (schema 1) and matches the CLI."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from daruma_bot.cli import build_parser, main

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = tomllib.loads((ROOT / "palmimo.toml").read_text(encoding="utf-8"))
ALLOWED_TOP = {"schema", "name", "description", "command", "url", "thumbnail", "tags", "devices", "env", "params"}
PARAM_KEYS = {
    "string": {"type", "default", "description", "pattern", "max_length"},
    "int": {"type", "default", "description", "min", "max"},
    "float": {"type", "default", "description", "min", "max"},
    "enum": {"type", "choices", "default", "description"},
    "bool": {"type", "default", "description", "flag"},
}


def test_manifest_top_level() -> None:
    assert MANIFEST["schema"] == 1
    assert set(MANIFEST) <= ALLOWED_TOP
    assert MANIFEST["name"] == "daruma-bot"
    assert re.fullmatch(r"[a-z][a-z0-9-]{0,39}", MANIFEST["name"])
    assert 1 <= len(MANIFEST["description"]) <= 200
    assert set(MANIFEST["devices"]) <= {"camera", "audio", "motor_display"}
    assert {"camera", "motor_display"} <= set(MANIFEST["devices"])
    # The only secret is an optional OpenAI key for the opt-in voice engine.
    assert set(MANIFEST.get("env", {})) <= {"OPENAI_API_KEY"}
    for name, spec in MANIFEST.get("env", {}).items():
        assert not name.startswith("PALMIMO_")
        assert spec["required"] is False and 0 < len(spec["description"]) <= 200
        assert spec["help_url"].startswith("https://")


def test_params_are_valid() -> None:
    for name, spec in MANIFEST["params"].items():
        assert re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name)
        assert set(spec) <= PARAM_KEYS[spec["type"]], name
        if spec["type"] == "enum":
            assert spec["default"] in spec["choices"]
        if spec["type"] == "int":
            assert isinstance(spec["default"], int) and spec["min"] <= spec["default"] <= spec["max"]
        if spec["type"] == "bool":
            assert f"{{{name}}}" in MANIFEST["command"]  # bool placeholder is a whole element


def test_command_placeholders_declared() -> None:
    placeholders = set(re.findall(r"\{([^}]*)\}", " ".join(MANIFEST["command"])))
    assert placeholders <= set(MANIFEST["params"]) | {"host", "app_dir"}
    assert MANIFEST["command"][:2] == ["python", "main.py"]


def _actions():
    return {a.dest: a for a in build_parser()._actions}


def test_params_match_cli_choices_and_defaults() -> None:
    actions = _actions()
    params = MANIFEST["params"]
    assert set(params["mode"]["choices"]) <= set(actions["mode"].choices)
    assert "live" in params["mode"]["choices"]
    assert params["live_ack"]["default"] is False
    assert params["live_ack"]["flag"] == "--i-have-completed-the-safety-checklist"
    assert params["mode"]["default"] == "vision"
    assert actions["mode"].default == "simulation"
    assert set(actions["difficulty"].choices) == set(
        range(params["difficulty"]["min"], params["difficulty"]["max"] + 1)
    )
    assert params["difficulty"]["default"] == actions["difficulty"].default
    assert set(params["scenario"]["choices"]) == set(actions["scenario"].choices)
    assert params["scenario"]["default"] == actions["scenario"].default
    assert params["voice"]["flag"] == "--voice"
    assert params["voice"]["default"] is False
    assert params["face"]["flag"] == "--face" and actions["face"].dest == "face"
    assert "--realtime" in MANIFEST["command"]
    assert set(params["tts"]["choices"]) == set(actions["tts"].choices)
    assert params["tts"]["default"] == actions["tts"].default == "local"


def _expand(values: dict[str, object]) -> list[str]:
    argv: list[str] = []
    for element in MANIFEST["command"][2:]:
        m = re.fullmatch(r"\{(\w+)\}", element)
        if m and MANIFEST["params"][m.group(1)]["type"] == "bool":
            if values[m.group(1)]:
                argv.append(MANIFEST["params"][m.group(1)]["flag"])
            continue
        argv.append(re.sub(r"\{(\w+)\}", lambda mm: str(values[mm.group(1)]), element))
    return argv


class RecordingDisplay:
    def __init__(self) -> None:
        self.shown: list[str] = []
        self.disconnected = False

    def set_expression(self, name: str, hold_ms: int = 0) -> str:
        self.shown.append(name)
        return "OK"

    def disconnect(self) -> None:
        self.disconnected = True


def test_explicit_portal_simulation_runs_paced_on_face_display(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import daruma_bot.app
    import daruma_bot.cli
    from daruma_bot.clock import VirtualClock

    defaults = {k: v["default"] for k, v in MANIFEST["params"].items()}
    defaults["mode"] = "simulation"
    argv = _expand(defaults)
    args = build_parser().parse_args(argv)
    assert args.mode == "simulation" and args.realtime and args.face and not args.voice

    display = RecordingDisplay()
    paced: list[float] = []

    class FastPacedClock(VirtualClock):
        def __init__(self, start: float = 0.0) -> None:
            super().__init__(start)
            paced.append(start)

    monkeypatch.setattr(daruma_bot.cli, "PacedVirtualClock", FastPacedClock)
    monkeypatch.setattr(daruma_bot.app, "open_display", lambda: display)
    monkeypatch.setattr(daruma_bot.cli.time, "sleep", lambda s: None)
    assert main(argv) == 0
    assert paced, "Portal launch must use the real-time paced clock"
    assert "outcome" in capsys.readouterr().out
    assert display.shown and display.shown[-1] == "SAD"  # final reaction (human win) reached the face
    assert display.disconnected


@pytest.mark.parametrize("mode", ["simulation", "camera-check", "vision", "live"])
def test_every_portal_mode_parses(mode: str) -> None:
    values = {k: v["default"] for k, v in MANIFEST["params"].items()}
    values.update(mode=mode, voice=True)
    args = build_parser().parse_args(_expand(values))
    assert args.mode == mode and args.voice is True


def test_live_requires_acknowledgement() -> None:
    assert main(["--mode", "live"]) == 2


def test_i18n_companion_keys() -> None:
    import json

    data = json.loads((ROOT / "palmimo.toml.i18n.json").read_text(encoding="utf-8"))
    assert data["schema"] == 1
    allowed = (
        {"description"} | {f"params.{p}" for p in MANIFEST["params"]} | {f"env.{e}" for e in MANIFEST.get("env", {})}
    )
    for locale, messages in data["translations"].items():
        assert re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]+)*", locale)
        assert set(messages) <= allowed
        assert all(0 < len(v) <= 200 for v in messages.values())


def test_portal_live_requires_explicit_ack(monkeypatch):
    monkeypatch.setenv("PALMIMO_APP_ID", "dmiyamoto.daruma-bot")
    values = {k: v["default"] for k, v in MANIFEST["params"].items()}
    values["mode"] = "live"
    assert main(_expand(values)) == 2
    values["live_ack"] = True
    args = build_parser().parse_args(_expand(values))
    assert args.live_ack and args.mode == "live" and args.gait == "forward"
