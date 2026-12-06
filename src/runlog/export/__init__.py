"""The export pack: what you paste into Claude to get an analysis or a training plan."""

from runlog.export import dashboard_data, dashboard_render
from runlog.export.fit import Fitted, PackTooLarge, build_within
from runlog.export.pack import (
    DEFAULT_DETAIL_WEEKS,
    MAX_HISTORY_MONTHS,
    MAX_RUNS,
    MAX_WEEKS,
    Pack,
    RunChoice,
    RunExport,
    build_pack,
    build_run,
    check_choice,
    find_run,
    recent_runs,
)
from runlog.export.prompts import (
    PromptError,
    available_prompts,
    describe_prompt,
    load_prompt,
    request_text,
)
from runlog.export.render import (
    SectionInfo,
    describe_sections,
    put_request_first,
    render_json,
    render_markdown,
    render_run_json,
    render_run_markdown,
)

__all__ = [
    "DEFAULT_DETAIL_WEEKS",
    "MAX_HISTORY_MONTHS",
    "MAX_RUNS",
    "MAX_WEEKS",
    "Fitted",
    "Pack",
    "PackTooLarge",
    "PromptError",
    "RunChoice",
    "RunExport",
    "SectionInfo",
    "available_prompts",
    "build_pack",
    "build_run",
    "build_within",
    "check_choice",
    "dashboard_data",
    "dashboard_render",
    "describe_prompt",
    "describe_sections",
    "find_run",
    "load_prompt",
    "put_request_first",
    "request_text",
    "recent_runs",
    "render_json",
    "render_markdown",
    "render_run_json",
    "render_run_markdown",
]
