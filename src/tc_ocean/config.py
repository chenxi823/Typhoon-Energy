"""Application configuration, directory management, and CMEMS credential helpers."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv import dotenv_values


CMEMS_CRED_FILE = Path.home() / ".copernicusmarine" / ".copernicusmarine-credentials"
DEFAULT_USER_AGENT = "tc-ocean/0.1.0"
CMEMS_USERNAME = "COPERNICUSMARINE_SERVICE_USERNAME"
CMEMS_PASSWORD = "COPERNICUSMARINE_SERVICE_PASSWORD"


@dataclass
class AppSettings:
    project_root: Path
    cache_dir: Path
    output_dir: Path
    env_file: Path

    @classmethod
    def load(cls, project_root: Path | None = None) -> "AppSettings":
        root = (project_root or Path.cwd()).resolve()
        env_file = root / ".env"
        config = dotenv_values(env_file)

        def directory(key: str, default: str) -> Path:
            value = (os.environ.get(key, config.get(key)) or "").strip()
            return (root / Path(value or default).expanduser()).resolve()

        cache_dir = directory("TC_OCEAN_CACHE_DIR", "cache")
        output_dir = directory("TC_OCEAN_OUTPUT_DIR", "output")

        cache_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)
        return cls(
            project_root=root,
            cache_dir=cache_dir,
            output_dir=output_dir,
            env_file=env_file,
        )

    def get_cmems_credentials(self) -> tuple[str | None, str | None, str]:
        """Return (username, password, source) where source is 'env', 'credentials_file', or 'none'."""
        # Read the current file each time, without leaking settings across workspaces
        # or expanding literal password characters into environment variable values.
        values = dotenv_values(self.env_file, interpolate=False)
        user = (os.environ.get(CMEMS_USERNAME, values.get(CMEMS_USERNAME)) or "").strip()
        pwd = (os.environ.get(CMEMS_PASSWORD, values.get(CMEMS_PASSWORD)) or "").strip()
        if user and pwd:
            return user, pwd, "env"

        if CMEMS_CRED_FILE.exists() and CMEMS_CRED_FILE.stat().st_size > 0:
            # Let copernicusmarine SDK read its native credential file
            return None, None, "credentials_file"

        return None, None, "none"

    def has_cmems_credentials(self) -> tuple[bool, str]:
        _, _, source = self.get_cmems_credentials()
        return source != "none", source

    def save_cmems_to_env(self, username: str, password: str) -> Path:
        """Replace both settings atomically, keeping unrelated workspace configuration."""
        def quote(value: str) -> str:
            if not value.strip() or len(value.splitlines()) != 1 or any(c in value for c in "\r\n\0"):
                raise ValueError("Credentials must be non-empty, single-line values.")
            escaped = value.strip().replace("\\", "\\\\").replace("'", "\\'")
            return f"'{escaped}'"

        entries = [f"{CMEMS_USERNAME}={quote(username)}", f"{CMEMS_PASSWORD}={quote(password)}"]
        if self.env_file.exists():
            lines = self.env_file.read_text(encoding="utf-8-sig").splitlines()
            key = re.compile(rf"^\s*(?:export\s+)?(?:{CMEMS_USERNAME}|{CMEMS_PASSWORD})\s*=")
            entries = [line for line in lines if not key.match(line)] + entries

        stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.env_file.parent, delete=False)
        tmp = Path(stream.name)
        try:
            with stream:
                stream.write("\n".join(entries) + "\n")
            tmp.replace(self.env_file)
        finally:
            tmp.unlink(missing_ok=True)
        return self.env_file
