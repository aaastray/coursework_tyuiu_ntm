"""Non-secret local application settings loaded from the repository config.json."""
import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILE = ROOT / "config.json"


@dataclass(frozen=True)
class Settings:
    database_path: Path
    upload_path: Path
    tessdata_path: Path
    max_attempts: int
    lease_seconds: int
    embedded_worker: bool


def load_settings() -> Settings:
    raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))

    def path_value(key):
        path = Path(raw[key])
        return path if path.is_absolute() else ROOT / path

    return Settings(
        database_path=path_value("database_path"),
        upload_path=path_value("upload_path"),
        tessdata_path=path_value("tessdata_path"),
        max_attempts=int(raw["max_attempts"]),
        lease_seconds=int(raw["lease_seconds"]),
        embedded_worker=bool(raw["embedded_worker"]),
    )
