"""Every variable herald reads is declared once, and only mint's address comes from the suite file."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from argus_cortex.settings import render_env_example, suite_settings

from argus_herald import declared, mint
from argus_herald.platforms import DiscordPublisher, TelegramPublisher, TwitterPublisher
from argus_herald.privacy import DEFAULT_DENYLIST, GateUnavailable, load_gate
from argus_herald.ui.app import assert_ui_bind

ROOT = Path(__file__).resolve().parent.parent
SOURCES = sorted((ROOT / "src" / "argus_herald").rglob("*.py"))
COMMAND = "python -m argus_cortex.settings --env-example argus_herald.declared:SETTINGS"
NOT_OURS = {"VISUAL", "EDITOR"}  # the desktop's: see declared.py

# What lets a post out, or a person in.
CREDENTIALS = {
    "ARGUS_HERALD_UI_TOKEN",
    "ARGUS_HERALD_UI_SECRET",
    "ARGUS_HERALD_REVIEW_WEBHOOK",
    "ARGUS_HERALD_LLM_API_KEY",
    "ARGUS_MINT_POSTER_TOKEN",
    "X_API_KEY",
    "X_API_SECRET",
    "X_ACCESS_TOKEN",
    "X_ACCESS_TOKEN_SECRET",
    "DISCORD_WEBHOOK_URL",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "GITHUB_TOKEN",
    "ANTHROPIC_API_KEY",
    "YOUTUBE_API_KEY",
    "DEVTO_API_KEY",
    "CF_API_TOKEN",
    "CF_ACCOUNT_ID",
    "CF_SITE_TAG",
}


def _literal_reads(source: str) -> list[str]:
    """Upper-case names read by literal: x.get("NAME"), x["NAME"], getenv("NAME"). Not x["NAME"] = ... or del."""
    names = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and node.args:
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            key = node.args[0] if called in {"get", "getenv", "pop", "setdefault"} else None
        else:
            key = node.slice if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) else None
        if isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.isupper():
            names.append(key.value)
    return names


def test_setting_or_deleting_a_variable_is_not_a_read() -> None:
    assert _literal_reads('env["A_B"] = env["C_D"]\ndel env["E_F"]') == ["C_D"]


def test_no_variable_is_read_by_a_name_that_is_not_declared() -> None:
    assert _literal_reads('env.get("A_B")\nenv["C_D"]\nos.getenv("E_F")\nrow["id"]') == ["A_B", "C_D", "E_F"]
    found = {name for path in SOURCES for name in _literal_reads(path.read_text(encoding="utf-8"))}
    assert found - NOT_OURS == set()


def test_nothing_reads_a_setting_through_the_suite_file() -> None:
    """Setting.get() falls back to the file every service shares: declared.read() doesn't."""
    settings = {name for name, value in vars(declared).items() if isinstance(value, declared.Setting)}
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr in {"get", "source"}:
                owner = node.value
                name = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", "")
                assert name not in settings, f"{path.name}:{node.lineno}"


def test_env_example_is_the_declared_settings() -> None:
    rendered = render_env_example(declared.SETTINGS, command=COMMAND)
    assert (ROOT / ".env.example").read_text(encoding="utf-8") == rendered, f"run `{COMMAND}`"


def test_every_setting_is_listed_and_every_credential_is_secret() -> None:
    values = [value for value in vars(declared).values() if isinstance(value, declared.Setting)]
    assert set(values) == set(declared.SETTINGS) and len(values) == len(declared.SETTINGS)
    assert {setting.name for setting in declared.SETTINGS if setting.secret} == CREDENTIALS


def test_read_takes_the_mapping_it_is_given_then_the_default(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_HERALD_DESKTOP_NOTIFY", "0")
    assert declared.read(declared.DESKTOP_NOTIFY) == "0"
    assert declared.read(declared.DESKTOP_NOTIFY, {}) == "1"  # an empty mapping is not "use the process's"
    assert declared.read(declared.DESKTOP_NOTIFY, {"ARGUS_HERALD_DESKTOP_NOTIFY": ""}) == "1"
    assert declared.read(declared.UI_URL, {}) == ""


def test_a_credential_in_the_suite_file_is_not_heralds(tmp_path, monkeypatch) -> None:
    """Nor is a deny-list path there: the gate keeps its own place, and stays closed without a list."""
    suite = tmp_path / "suite.env"
    lines = [f"{setting.name}=from-the-suite-file" for setting in declared.SETTINGS if setting is not declared.MINT_URL]
    suite.write_text("\n".join([*lines, "ARGUS_MINT_URL=http://127.0.0.1:8108"]) + "\n", encoding="utf-8")
    suite.chmod(0o600)
    for setting in declared.SETTINGS:
        monkeypatch.delenv(setting.name, raising=False)
    monkeypatch.setenv("ARGUS_ENV_FILE", str(suite))
    assert suite_settings()["ARGUS_HERALD_UI_TOKEN"] == "from-the-suite-file"  # it is read, so the rest means something

    for setting in declared.SETTINGS:
        assert declared.read(setting) == (setting.default or "")
    env: dict[str, str] = {}
    assert mint.base_url(env) == "http://127.0.0.1:8108"
    assert len(TwitterPublisher("api").missing_secrets(env)) == 4
    assert DiscordPublisher().missing_secrets(env) == ["DISCORD_WEBHOOK_URL"]
    assert TelegramPublisher().missing_secrets(env) == ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]
    with pytest.raises(PermissionError):
        assert_ui_bind("0.0.0.0", env)
    monkeypatch.setattr("argus_herald.privacy.DEFAULT_DENYLIST", tmp_path / DEFAULT_DENYLIST.name / "absent")
    with pytest.raises(GateUnavailable, match="absent"):
        load_gate({})
