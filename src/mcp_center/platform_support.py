from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path


def config_dir(
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> Path:
    home_path = (home or Path.home()).expanduser()
    environment = env if env is not None else os.environ
    platform_name = platform if platform is not None else sys.platform
    if platform_name.startswith("win"):
        value = environment.get("APPDATA")
        return Path(value) if value else home_path / "AppData" / "Roaming"
    if platform_name == "darwin":
        return home_path / "Library" / "Application Support"
    value = environment.get("XDG_CONFIG_HOME")
    return Path(value) if value else home_path / ".config"


def process_name_key(value: str) -> str:
    name = value.strip().strip('"').replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def build_open_command(
    target: Path,
    platform: str | None = None,
    opener: str | None = None,
) -> list[str] | None:
    platform_name = platform if platform is not None else sys.platform
    if not target.exists():
        return None
    is_file = target.is_file()
    if platform_name.startswith("win"):
        return ["explorer", "/select,", str(target)] if is_file else None
    if platform_name == "darwin":
        return ["open", "-R", str(target)] if is_file else ["open", str(target)]
    directory = target.parent if is_file else target
    if not opener:
        return None
    if Path(opener).name.lower() == "gio":
        return [opener, "open", str(directory)]
    return [opener, str(directory)]
