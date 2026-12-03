# ruff: noqa: CPY001
"""Tests for the `example-viz` visualization."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.parquet as pq

from cimon.visualization import pipeline
from cimon.visualization.renderers.example_viz import render

if TYPE_CHECKING:
    from pathlib import Path


def _jobs(*started: datetime) -> pa.Table:
    return pa.table(
        {
            "workflow_file": [".github/workflows/pr.yml"] * len(started),
            "job_id": [str(index) for index in range(len(started))],
            "job_name": [f"build {index}" for index in range(len(started))],
            "job_url": [f"https://example/actions/runs/1/job/{index}" for index in range(len(started))],
            "job_started_at": [value.strftime("%Y-%m-%dT%H:%M:%SZ") for value in started],
            "job_duration_sec": [60 * (index + 1) for index in range(len(started))],
            "job_conclusion": ["success", "failure"][: len(started)] + ["success"] * (len(started) - 2),
            "job_runner_name": [None] * len(started),
            "event": ["pull_request", "merge_group"][: len(started)] + ["pull_request"] * (len(started) - 2),
        },
    )


def test_render_writes_one_clickable_page_per_workflow_file(tmp_path: Path) -> None:
    """Each page embeds the job URLs that a click opens."""
    now = datetime.now(timezone.utc)
    render(_jobs(now, now - timedelta(hours=1)), tmp_path)

    page = (tmp_path / "example-viz" / "pr.html").read_text(encoding="utf-8").replace("\\u002f", "/")
    assert "https://example/actions/runs/1/job/0" in page
    assert "plotly_click" in page
    assert "merge_group" in page
    assert "pull_request" in page


def test_render_stacks_one_plot_per_context_with_pull_request_on_top(tmp_path: Path) -> None:
    """Every context gets its own row, `pull_request` above `merge_group`."""
    now = datetime.now(timezone.utc)
    render(_jobs(now, now - timedelta(hours=1)), tmp_path)

    page = (tmp_path / "example-viz" / "pr.html").read_text(encoding="utf-8")
    start = page.index("[", page.index(",", page.index("Plotly.newPlot(")))
    decoder = json.JSONDecoder()
    _, end = decoder.raw_decode(page, start)
    layout, _ = decoder.raw_decode(page, page.index("{", end))
    rows = {annotation["text"]: annotation["y"] for annotation in layout["annotations"]}
    assert rows.keys() == {"pull_request", "merge_group"}
    assert rows["pull_request"] > rows["merge_group"]


def test_render_without_finished_jobs_writes_nothing(tmp_path: Path) -> None:
    """An empty selection only logs a warning."""
    render(_jobs(), tmp_path)

    assert not (tmp_path / "example-viz").exists()


def test_pipeline_keeps_only_recent_finished_jobs(tmp_path: Path) -> None:
    """The registered spec drops jobs that started more than 7 days ago."""
    now = datetime.now(timezone.utc)
    cache = tmp_path / "workflows.parquet"
    pq.write_table(_jobs(now, now - timedelta(days=30)), cache)

    pipeline.run("example-viz", cache, tmp_path / "out")

    kept = pq.read_table(tmp_path / "out" / "example-viz.parquet")
    assert kept.column("job_id").to_pylist() == ["0"]
