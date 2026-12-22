# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The VM's backend.env keeps optional settings across an update.

Runs ``render_env_files`` from ``deploy/vm/lib/env.sh`` the way
``pablo-update`` does (config.env, then local.env, then render), with Secret
Manager stood in for by a directory of files.
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
from app.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_SH = REPO_ROOT / "deploy" / "vm" / "lib" / "env.sh"
PABLO_CONFIG = REPO_ROOT / "deploy" / "vm" / "bin" / "pablo-config"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

REQUIRED_SECRETS = (
    "pablo-db-password",
    "GOOGLE_CALENDAR_ENCRYPTION_KEY",
    "AUTH_SECRET",
    "AUTH_COOKIE_SIGNATURE_KEY",
)
CONFIG = {
    "PROJECT_ID": "proj",
    "REGION": "us-central1",
    "PABLO_HOST": "pablo.example.org",
    "GOOGLE_CLIENT_ID": "",
    "TRANSCRIPTION_PROVIDER": "assemblyai",
    "AUDIO_BUCKET": "audio",
    "DOCUMENTS_BUCKET": "docs",
    "COMPLIANCE_BUCKET": "compliance",
    "VERSION": "v2.1.0",
    "FIREBASE_API_KEY": "fb-key",
    "FIREBASE_AUTH_DOMAIN": "proj.firebaseapp.com",
    "FIREBASE_APP_ID": "fb-app",
}


def _array(path: Path, name: str) -> list[str]:
    match = re.search(rf"^(?:readonly -a )?{name}=\((.*?)\)$", path.read_text(), re.M | re.S)
    assert match, f"no {name} in {path}"
    return match.group(1).split()


SETTINGS = _array(ENV_SH, "OPTIONAL_SETTINGS")
SECRETS = _array(ENV_SH, "OPTIONAL_SECRETS")


def _run(
    tmp_path: Path, local: dict[str, str], secrets: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    store = tmp_path / "secrets"
    store.mkdir(exist_ok=True)
    for name, value in {**dict.fromkeys(REQUIRED_SECRETS, "x"), **secrets}.items():
        (store / name).write_text(value + "\n")
    config = tmp_path / "config.env"
    config.write_text("".join(f"{k}={shlex.quote(v)}\n" for k, v in CONFIG.items()))
    local_env = tmp_path / "local.env"
    local_env.write_text("".join(f"{k}={shlex.quote(v)}\n" for k, v in local.items()))
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    script = f"""
        set -euo pipefail
        source {shlex.quote(str(ENV_SH))}
        secret() {{ cat "$STORE/$1"; }}
        source {shlex.quote(str(config))}
        source {shlex.quote(str(local_env))}
        render_env_files "$OUT" https://pablo.example.org host.docker.internal https://pablo.example.org
    """
    return subprocess.run(  # noqa: S603 — fixed argv, bash on PATH
        ["bash", "-c", script],  # noqa: S607
        env={"PATH": "/usr/bin:/bin", "STORE": str(store), "OUT": str(out)},
        capture_output=True,
        text=True,
        check=False,
    )


def _render(tmp_path: Path, local: dict[str, str], secrets: dict[str, str]) -> str:
    result = _run(tmp_path, local, secrets)
    assert result.returncode == 0, result.stderr
    return (tmp_path / "out" / "backend.env").read_text()


def test_nothing_optional_set_adds_nothing(tmp_path: Path) -> None:
    rendered = _render(tmp_path, {}, {})

    names = {line.split("=", 1)[0] for line in rendered.splitlines()}
    assert names.isdisjoint(SETTINGS + SECRETS)
    assert rendered.endswith("ASSEMBLYAI_API_KEY=\nFRONTEND_FORWARD_SECRET=\n")


def test_optional_settings_and_secrets_render_and_survive_a_second_render(
    tmp_path: Path,
) -> None:
    local = {key: f"plain {key.lower()}" for key in SETTINGS}
    secrets = {key: f"secret-{key.lower()}" for key in SECRETS}

    first = _render(tmp_path, local, secrets)
    second = _render(tmp_path, local, secrets)

    for key, value in {**local, **secrets}.items():
        assert f"\n{key}={value}\n" in first
    assert second == first


# Each is a value Compose's dotenv parser would rewrite or refuse.
COMPOSE_CHANGES = [
    "Tr0ub4dor$horse",
    "Riverside Counseling #2 <office@example.org>",
    "'quoted-start",
    '"quoted-start',
    "two\nlines",
    " leading-space",
    "trailing-space ",
]


@pytest.mark.parametrize("value", COMPOSE_CHANGES)
@pytest.mark.parametrize("kind", ["setting", "secret"])
def test_a_value_compose_would_change_stops_the_render_by_name(
    tmp_path: Path, value: str, kind: str
) -> None:
    key = "SMTP_FROM" if kind == "setting" else "SMTP_PASSWORD"
    local, secrets = ({key: value}, {}) if kind == "setting" else ({}, {key: value})

    result = _run(tmp_path, local, secrets)

    assert result.returncode != 0
    assert key in result.stderr
    assert value.strip() not in result.stderr
    assert not (tmp_path / "out" / "backend.env").exists()


def test_a_hash_or_quote_inside_a_value_is_kept(tmp_path: Path) -> None:
    rendered = _render(
        tmp_path, {"SMTP_FROM": 'Office#2 "Riverside"'}, {"SMTP_PASSWORD": "p@ss#w'rd"}
    )

    assert '\nSMTP_FROM=Office#2 "Riverside"\n' in rendered
    assert "\nSMTP_PASSWORD=p@ss#w'rd\n" in rendered


def test_pablo_config_allows_exactly_the_plain_settings() -> None:
    allowed = _array(PABLO_CONFIG, "ALLOWED")

    assert allowed == SETTINGS
    assert not set(allowed) & set(SECRETS)
    secret_shaped = [key for key in allowed if re.search(r"SECRET|PASSWORD|TOKEN|_KEY$", key)]
    assert secret_shaped == ["STRIPE_PATIENT_BILLING_PUBLISHABLE_KEY"]


def test_every_optional_key_is_a_backend_setting() -> None:
    fields = set(Settings.model_fields)

    assert [key for key in SETTINGS + SECRETS if key.lower() not in fields] == []
