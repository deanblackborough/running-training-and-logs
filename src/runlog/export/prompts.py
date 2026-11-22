"""Prompt templates: the request that goes in front of a pack when you paste it into Claude.

They are plain Markdown files in runlog/export/prompts/. Edit them freely: the text in square
brackets is for you to replace before you send it.
"""

import re
from importlib import resources

NAME = re.compile(r"^[a-z][a-z0-9_-]*$")


class PromptError(ValueError):
    """There is no prompt with that name."""


def available_prompts() -> list[str]:
    folder = resources.files("runlog.export") / "prompts"
    return sorted(
        entry.name.removesuffix(".md") for entry in folder.iterdir() if entry.name.endswith(".md")
    )


def load_prompt(name: str) -> str:
    """The text of a prompt template, for example load_prompt("analysis")."""
    if not NAME.fullmatch(name) or name not in available_prompts():
        raise PromptError(
            f"There is no prompt called {name!r}. Available: {', '.join(available_prompts())}"
        )
    return (resources.files("runlog.export") / "prompts" / f"{name}.md").read_text(encoding="utf-8")
