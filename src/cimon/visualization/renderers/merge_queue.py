# ruff: noqa: CPY001
"""Merge-queue metrics: queue size over time, time in the queue and time from entering the queue to the merge.

Rendered from `merge_queue_events.parquet` (see `cimon sync-queue`), so unlike the other visualizations this one
doesn't go through the filter-spec pipeline, which is tied to the workflows cache. Stays in the queue without a known
end are ignored (see `cimon.workflows.merge_queue.queue_intervals`).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pandas as pd
import plotly.graph_objects as go
import pyarrow as pa

from cimon.parquet_io import write_table_atomic
from cimon.workflows.merge_queue import queue_intervals, queue_size_series

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

# Opens the PR URL (first `customdata` entry of a clicked dot) in a new tab; traces without customdata are ignored.
_CLICK_TO_OPEN_PR_URL = """
document.getElementById('{plot_id}').on('plotly_click', function(data) {
    var custom = data.points[0].customdata;
    if (custom && custom[0]) { window.open(custom[0], '_blank'); }
});
"""


def daily_queue_size(series: pd.DataFrame) -> pd.DataFrame:
    """Time-weighted mean and maximum queue size per calendar day.

    `series` has the tz-aware column `t` and `queue_size`, the size valid from `t` on (sorted by `t`). The result is
    indexed by the (tz-aware) day and covers the time from the first to the last change.
    """
    steps = series.groupby("t")["queue_size"].last()
    boundaries = pd.date_range(steps.index.min().normalize(), steps.index.max().normalize(), freq="D")
    index = steps.index.union(boundaries)
    assert isinstance(index, pd.DatetimeIndex)
    sizes = steps.reindex(index).ffill().fillna(0)

    frame = pd.DataFrame(
        {
            "queue_size": sizes.to_numpy()[:-1],
            "seconds": pd.TimedeltaIndex(index[1:] - index[:-1]).total_seconds(),
        },
        index=index[:-1],
    )
    frame["weighted"] = frame["queue_size"] * frame["seconds"]
    days = frame.groupby(index[:-1].normalize())
    return pd.DataFrame(
        {"mean": days["weighted"].sum() / days["seconds"].sum(), "max": days["queue_size"].max()},
    )


def _to_frame(records: list[dict[str, Any]], time_columns: list[str], tz: str) -> pd.DataFrame:
    frame = pd.DataFrame(records)
    for column in time_columns:
        frame[column] = pd.to_datetime(frame[column], utc=True).dt.tz_convert(tz)
    return frame


def _write(figure: go.Figure, path: Path) -> None:
    figure.write_html(path, include_plotlyjs="cdn", post_script=_CLICK_TO_OPEN_PR_URL)
    logger.info(f"Wrote {path}")


def _queue_size_figure(frame: pd.DataFrame, branch: str, tz: str) -> go.Figure:
    daily = daily_queue_size(frame.rename(columns={"event_at": "t"}))
    figure = go.Figure()
    figure.add_scatter(
        x=frame["event_at"],
        y=frame["queue_size"],
        mode="lines",
        line={"shape": "hv", "width": 1, "color": "rgba(31, 119, 180, 0.35)"},
        name="queue size after each change",
    )
    figure.add_scatter(x=daily.index, y=daily["max"], mode="lines+markers", name="daily maximum")
    figure.add_scatter(x=daily.index, y=daily["mean"], mode="lines+markers", name="daily mean (time-weighted)")
    figure.update_layout(
        title=f"Merge queue size of '{branch}'",
        xaxis_title=f"time ({tz})",
        yaxis_title="PRs in the queue",
    )
    return figure


def _duration_figure(frame: pd.DataFrame, title: str, tz: str) -> go.Figure:
    """Hours per stay at the time it ended (one dot per PR and outcome, click opens the PR) plus daily mean/median."""
    daily = frame.groupby(frame["left_at"].dt.normalize())["hours"].agg(["mean", "median"])
    figure = go.Figure()
    for outcome, stays in frame.groupby("outcome"):
        figure.add_scatter(
            x=stays["left_at"],
            y=stays["hours"],
            mode="markers",
            marker={"size": 5, "opacity": 0.4},
            customdata=stays[["pr_url", "pr_number", "closed_by"]],
            hovertemplate="PR #%{customdata[1]}<br>%{y:.1f} h<br>%{customdata[2]} at %{x}<extra></extra>",
            name=f"{outcome} (click to open PR)",
        )
    figure.add_scatter(x=daily.index, y=daily["mean"], mode="lines+markers", name="daily mean")
    figure.add_scatter(x=daily.index, y=daily["median"], mode="lines+markers", name="daily median")
    figure.update_layout(
        title=(
            f"{title}: mean {frame['hours'].mean():.1f} h, median {frame['hours'].median():.1f} h, {len(frame)} stays"
        ),
        xaxis_title=f"left the queue at ({tz})",
        yaxis_title="hours in the queue",
    )
    return figure


def _write_duration_metric(frame: pd.DataFrame, title: str, name: str, target_dir: Path, tz: str) -> None:
    write_table_atomic(pa.Table.from_pandas(frame, preserve_index=False), target_dir / f"{name}.parquet")
    _write(_duration_figure(frame, title, tz), target_dir / f"{name}.html")


def render(rows: list[dict[str, Any]], output_dir: Path, *, base_branch: str | None = None, tz: str) -> None:
    """Write queue-size, time-in-queue and time-to-merge metrics of one target branch to `<output_dir>/merge-queue/`.

    `rows` are the rows of `merge_queue_events.parquet`. `base_branch` defaults to the target branch with the most
    stays in the queue. For each metric a Parquet file with the plotted data is written next to its HTML page.
    Raises `ValueError` if there are no usable stays.
    """
    intervals, ignored = queue_intervals(rows)
    if ignored:
        logger.info(f"Ignored {ignored} stay(s) in the queue without a known end (no `removed` event)")
    if not intervals:
        msg = "No stays in the merge queue found. Run `cimon sync-queue` first."
        raise ValueError(msg)

    if base_branch is None:
        counts = pd.Series([i["base_branch"] for i in intervals]).value_counts()
        base_branch = counts.index[0]
        logger.info(f"No --base-branch given; using '{base_branch}', the target branch with the most stays")
    intervals = [i for i in intervals if i["base_branch"] == base_branch]
    if not intervals:
        msg = f"No stays in the merge queue of '{base_branch}' found."
        raise ValueError(msg)

    target_dir = output_dir / "merge-queue"
    target_dir.mkdir(parents=True, exist_ok=True)

    size = _to_frame(queue_size_series(intervals), ["event_at"], tz)
    write_table_atomic(pa.Table.from_pandas(size, preserve_index=False), target_dir / "queue-size.parquet")
    _write(_queue_size_figure(size, base_branch, tz), target_dir / "queue-size.html")

    finished = [
        {
            "pr_number": i["pr_number"],
            "pr_url": i["pr_url"],
            "entered_at": i["start"],
            "left_at": i["end"],
            "closed_by": i["closed_by"],
            "outcome": "merged" if i["closed_by"] == "merged" else "removed",
        }
        for i in intervals
        if i["end"]
    ]
    if not finished:
        logger.warning(f"No finished stays in the queue of '{base_branch}', skipping the duration metrics")
        return
    frame = _to_frame(finished, ["entered_at", "left_at"], tz)
    frame["hours"] = (frame["left_at"] - frame["entered_at"]).dt.total_seconds() / 3600

    _write_duration_metric(
        frame,
        f"Time in the merge queue of '{base_branch}' until merged or removed",
        "time-in-queue",
        target_dir,
        tz,
    )
    merged = frame[frame["outcome"] == "merged"]
    if merged.empty:
        logger.warning(f"No merged PRs in the queue of '{base_branch}', skipping the time-to-merge metric")
        return
    _write_duration_metric(
        merged,
        f"Time from entering the merge queue of '{base_branch}' to the merge",
        "time-to-merge",
        target_dir,
        tz,
    )
