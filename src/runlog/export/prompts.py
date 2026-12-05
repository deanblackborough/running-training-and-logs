"""Prompt templates: the request that goes in front of a pack when you paste it into Claude.

They are plain Markdown files in runlog/export/prompts/. Edit them freely: the text in square
brackets is for you to replace before you send it.
"""

import re
from importlib import resources

NAME = re.compile(r"^[a-z][a-z0-9_-]*$")

# What each request asks for, in a few words, for the export page. A prompt you add yourself has
# no entry here and is shown by its name alone.
DESCRIPTIONS = {
    "analysis": "reviews my recent training: load, how I've felt, warning signs, and an outline "
    "of the next two weeks",
    "plan": "writes me a training plan: fill in the [brackets] for the number of weeks, the "
    "start date and anything else it should know",
}


class PromptError(ValueError):
    """There is no prompt with that name."""


def available_prompts() -> list[str]:
    folder = resources.files("runlog.export") / "prompts"
    return sorted(
        entry.name.removesuffix(".md") for entry in folder.iterdir() if entry.name.endswith(".md")
    )


def describe_prompt(name: str) -> str:
    """What a prompt asks for, in a few words. Empty for one with no description."""
    return DESCRIPTIONS.get(name, "")


def load_prompt(name: str) -> str:
    """The text of a prompt template, for example load_prompt("analysis")."""
    if not NAME.fullmatch(name) or name not in available_prompts():
        raise PromptError(
            f"There is no prompt called {name!r}. Available: {', '.join(available_prompts())}"
        )
    return (resources.files("runlog.export") / "prompts" / f"{name}.md").read_text(encoding="utf-8")
