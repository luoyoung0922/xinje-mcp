"""Public entry point for Codex stdio and the original offline API."""

from api import (
    app,
    CheckScan,
    Rung,
    draft_ladder,
    review_il,
    simulate_il,
    verify_scenario,
    diff_il,
    prepare_editor_paste,
    write_current_page,
)

__all__ = [
    "app",
    "Rung",
    "CheckScan",
    "draft_ladder",
    "review_il",
    "simulate_il",
    "verify_scenario",
    "diff_il",
    "prepare_editor_paste",
    "write_current_page",
]
if __name__ == "__main__":
    app.run(transport="stdio")
