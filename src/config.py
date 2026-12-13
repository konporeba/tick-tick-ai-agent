from __future__ import annotations

import os
import yaml
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).parent.parent


def _load_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def get_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise EnvironmentError(f"Required environment variable '{name}' is not set.")
    return value


def load_allowed_tags() -> dict[str, str]:
    """Return {tag_name: guidance}. Iterating the result yields tag names."""
    data = _load_yaml(BASE_DIR / "config" / "allowed_tags.yaml")
    return data["allowed_tags"]


def load_allowed_projects() -> list[dict]:
    data = _load_yaml(BASE_DIR / "config" / "allowed_projects.yaml")
    return data["allowed_projects"]


def load_few_shot_examples() -> list[dict]:
    path = BASE_DIR / "examples" / "few_shot.yaml"
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_system_prompt() -> str:
    path = BASE_DIR / "prompts" / "system_prompt.md"
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def load_verifier_prompt() -> str:
    path = BASE_DIR / "prompts" / "verifier_prompt.md"
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def load_triage_rules() -> dict | None:
    """Personal triage rules (config/triage_rules.local.yaml). None disables Inbox triage."""
    path = BASE_DIR / "config" / "triage_rules.local.yaml"
    if not path.exists():
        return None
    return _load_yaml(path)


def load_image_prompt() -> str:
    with open(BASE_DIR / "prompts" / "image_prompt.md", "r", encoding="utf-8") as f:
        return f.read()


def read_images_enabled() -> bool:
    """READ_IMAGES in .env: on unless set to false/off/0/no."""
    return os.environ.get("READ_IMAGES", "true").strip().lower() not in ("false", "off", "0", "no")


def load_triage_prompt() -> str:
    with open(BASE_DIR / "prompts" / "triage_prompt.md", "r", encoding="utf-8") as f:
        return f.read()
