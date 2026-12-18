"""YAML config with history, plus generated engine files and secrets."""

from __future__ import annotations

import json
import os
import secrets as token
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

from . import generator
from .config import Config, default_config

KEEP_VERSIONS = 50
# libyaml when it is there: the pure Python parser is slow on a Pi.
Loader: type[yaml.SafeLoader] = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as handle:
        os.fchmod(handle.fileno(), mode)
        handle.write(text)
    os.replace(tmp, path)


class Store:
    def __init__(self, data_dir: Path, run_dir: Path) -> None:
        self.data_dir = data_dir
        self.run_dir = run_dir
        self.path = data_dir / "config.yaml"
        self.versions = data_dir / "versions"
        # The parsed file, kept until it changes on disk: telemetry asks twice a second.
        self._cached: tuple[tuple[int, int, int], dict[str, Any]] | None = None

    def load(self) -> Config:
        """A fresh copy each time, so a caller may change it without touching the stored one."""
        if not self.path.exists():
            self.save(default_config())
        info = self.path.stat()
        stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
        if self._cached is None or self._cached[0] != stamp:
            self._cached = (stamp, yaml.load(self.path.read_text(), Loader=Loader))
        return Config.model_validate(self._cached[1])

    def save(self, config: Config) -> None:
        # Render first: a config the engine cannot take is never stored.
        generator.render_engine_conf(config, self.secrets())
        text = yaml.safe_dump(config.model_dump(), sort_keys=False)
        if self.path.exists() and self.path.read_text() != text:
            atomic_write(self.versions / f"{time.time_ns()}.yaml", self.path.read_text())
            for old in sorted(self.versions.glob("*.yaml"))[:-KEEP_VERSIONS]:
                old.unlink()
        atomic_write(self.path, text)
        self.render(config)

    def history(self) -> list[str]:
        return sorted((p.stem for p in self.versions.glob("*.yaml")), reverse=True)

    def version(self, version: str) -> Config:
        if version not in self.history():
            raise KeyError(version)
        text = (self.versions / f"{version}.yaml").read_text()
        return Config.model_validate(yaml.load(text, Loader=Loader))

    def secrets(self) -> generator.Secrets:
        path = self.data_dir / "secrets.json"
        if not path.exists():
            values = {
                name: token.token_urlsafe(24)
                for name in ("source_password", "admin_password", "relay_password")
            }
            atomic_write(path, json.dumps(values))
        return generator.Secrets(**json.loads(path.read_text()))

    def render(self, config: Config) -> None:
        """Write engine inputs. They hold the stream password, and are read by other
        containers through a volume that only this stack mounts."""
        secrets = self.secrets()
        for name, text in (
            ("rtl_airband.conf", generator.render_engine_conf(config, secrets)),
            ("icecast.xml", generator.render_icecast_xml(config, secrets)),
            ("channels.json", generator.render_channels_json(config)),
            # Written last: the engine's supervisor acts on it.
            ("engine.restart", generator.restart_key(config, secrets)),
        ):
            target = self.run_dir / name
            # Unchanged files are left alone so the supervisors do not restart for nothing.
            if not target.exists() or target.read_text() != text:
                atomic_write(target, text, 0o644)
