"""Prompt files. Everything a model sees that we wrote lives in this folder."""

from __future__ import annotations

from functools import cache
from pathlib import Path

PROMPT_DIR = Path(__file__).parent


@cache
def load(name: str) -> str:
    """Load a prompt file by relative path, e.g. 'chaplain_system' or 'graders/sorh'."""
    return (PROMPT_DIR / f"{name}.md").read_text().strip()


def fill(template: str, **values: object) -> str:
    """Substitute {key} placeholders without interpreting any other braces."""
    out = template
    for k, v in values.items():
        out = out.replace("{" + k + "}", str(v))
    return out
