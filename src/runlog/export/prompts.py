"""Prompt templates: the request that goes in front of a pack when you paste it into Claude.

They are plain Markdown files in runlog/export/prompts/. Edit them freely: the text in square
brackets is for you to replace before you send it.
"""

import re
from importlib import resources

from runlog import plan_import

NAME = re.compile(r"^[a-z][a-z0-9_-]*$")

# What each request asks for, in a few words, for the export page. A prompt you add yourself has
# no entry here and is shown by its name alone.
DESCRIPTIONS = {
    "analysis": "reviews my recent training: load, how I've felt, warning signs, and an outline "
    "of the next two weeks",
    "plan": "writes me a training plan, and gives it back as a table to paste into the Plan page: "
    "fill in the [brackets] for the number of weeks, the start date and anything else it "
    "should know",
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


TABLE_HEADING = "## The table to paste back"


def request_text(name: str) -> str:
    """The request to put in front of a pack: a prompt, and for the plan the table to give back.

    The table's columns are the ones the Plan page's import accepts, so they are written here from
    the import's own lists rather than kept in a prompt file (where they would drift, and where the
    guard on the files forbids the words a list of session types needs).
    """
    text = load_prompt(name)
    if name == "plan":
        text = f"{text.rstrip()}\n\n{TABLE_HEADING}\n\n{plan_import.format_request()}\n"
    return text
