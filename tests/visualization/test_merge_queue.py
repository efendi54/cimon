# ruff: noqa: CPY001, D100, D103

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pyarrow.parquet as pq
import pytest

from cimon.visualization.renderers import merge_queue as renderer

if TYPE_CHECKING:
    from pathlib import Path


def _row(pr: int, event_type: str, at: str, *, reason: str | None = None, base: str = "main") -> dict[str, Any]:
    return {
        "host": "h",
        "owner": "o",
        "repo": "r",
        "pr_number": pr,
        "pr_state": "MERGED",
        "base_branch": base,
        "event_type": event_type,
        "event_at": f"2026-11-{at}Z",
        "reason": reason,
    }


def test_daily_queue_size_is_time_weighted_per_day() -> None:
    series = pd.DataFrame(
        {
            "t": pd.to_datetime(["2026-11-01T06:00:00Z", "2026-11-01T18:00:00Z", "2026-11-02T06:00:00Z"], utc=True),
            "queue_size": [1, 0, 2],
        },
    )

    daily = renderer.daily_queue_size(series)

    # day 1: size 1 for 12 of 24 h; day 2: size 0 until 06:00, then 2 until the last change (06:00) -> 0 s of size 2
    assert daily["mean"].tolist() == [0.5, 0.0]
    assert daily["max"].tolist() == [1, 0]


def test_render_writes_pages_and_data_for_the_busiest_branch(tmp_path: Path) -> None:
    rows = [
        _row(1, "added", "01T10:00:00"),
        _row(1, "removed", "01T12:00:00", reason="merged"),
        _row(2, "added", "01T11:00:00"),
        _row(2, "removed", "01T13:00:00", reason="failed_checks"),
        _row(3, "added", "01T10:00:00", base="release"),
        _row(3, "removed", "01T11:00:00", reason="merged", base="release"),
    ]

    renderer.render(rows, tmp_path, tz="UTC")

    target = tmp_path / "merge-queue"
    assert {path.name for path in target.iterdir()} == {
        "queue-size.html",
        "queue-size.parquet",
        "time-in-queue.html",
        "time-in-queue.parquet",
        "time-to-merge.html",
        "time-to-merge.parquet",
    }
    in_queue = pq.read_table(target / "time-in-queue.parquet").to_pylist()
    assert sorted((row["pr_number"], row["hours"], row["outcome"]) for row in in_queue) == [
        (1, 2.0, "merged"),
        (2, 2.0, "removed"),
    ]
    merged = pq.read_table(target / "time-to-merge.parquet").to_pylist()
    assert [(row["pr_number"], row["hours"]) for row in merged] == [(1, 2.0)]


def test_render_rejects_unknown_branch(tmp_path: Path) -> None:
    rows = [_row(1, "added", "01T10:00:00"), _row(1, "removed", "01T12:00:00", reason="merged")]

    with pytest.raises(ValueError, match="release"):
        renderer.render(rows, tmp_path, base_branch="release", tz="UTC")
