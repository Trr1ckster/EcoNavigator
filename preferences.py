"""Локальное сохранение настроек поездки между сессиями."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock


_lock = Lock()


def _path():
    return Path(os.getenv(
        "ECONAV_SETTINGS_PATH",
        str(Path(__file__).with_name(".streamlit") / "local-settings.json"),
    ))


def load_preferences():
    try:
        values = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return values if isinstance(values, dict) else {}


def save_preferences(changes):
    with _lock:
        values = {**load_preferences(), **changes}
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
        try:
            temporary.write_text(json.dumps(values, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
