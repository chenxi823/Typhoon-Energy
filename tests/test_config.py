"""The web studio can reload local settings without mutating the host environment."""

import os
from pathlib import Path

import pytest

from tc_ocean.config import AppSettings, CMEMS_PASSWORD, CMEMS_USERNAME


def test_workspace_settings_and_credential_round_trip(tmp_path: Path, monkeypatch) -> None:
    for key in (CMEMS_USERNAME, CMEMS_PASSWORD, "TC_OCEAN_CACHE_DIR", "TC_OCEAN_OUTPUT_DIR"):
        monkeypatch.delenv(key, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# keep this\nTC_OCEAN_CACHE_DIR=local-cache\n"
        f"export {CMEMS_USERNAME} = old\n{CMEMS_PASSWORD}=old\n",
        encoding="utf-8",
    )
    settings = AppSettings.load(tmp_path)
    assert settings.cache_dir == tmp_path / "local-cache"
    assert settings.get_cmems_credentials() == ("old", "old", "env")
    password = r"pa'ss # abc\\def ${USER}x"
    settings.save_cmems_to_env("demo", password)
    assert settings.get_cmems_credentials() == ("demo", password, "env")
    assert AppSettings.load(tmp_path).get_cmems_credentials() == ("demo", password, "env")
    assert CMEMS_PASSWORD not in os.environ
    contents = env_file.read_text(encoding="utf-8")
    assert contents.startswith("# keep this\nTC_OCEAN_CACHE_DIR=local-cache\n")
    assert contents.count(CMEMS_USERNAME) == contents.count(CMEMS_PASSWORD) == 1
    monkeypatch.setenv(CMEMS_PASSWORD, "external")
    assert settings.get_cmems_credentials()[1] == "external"


@pytest.mark.parametrize("value", [" ", "bad\nOTHER=x", "bad\rline", "bad\0line"])
def test_invalid_credentials_leave_env_unchanged(tmp_path: Path, value: str) -> None:
    settings = AppSettings.load(tmp_path)
    settings.env_file.write_bytes(b"# keep")
    with pytest.raises(ValueError):
        settings.save_cmems_to_env("demo", value)
    assert settings.env_file.read_bytes() == b"# keep"
