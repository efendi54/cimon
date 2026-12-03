# ruff: noqa: CPY001
"""Example visualization: duration of finished jobs over time, one clickable Plotly page per workflow file.

Intentionally simple, meant as a template for new visualizations (see the README's "Adding a new visualization"):
every dot is one job (x: start time, y: duration, colour: conclusion). Each context (the `event` the run was
triggered by, e.g. `pull_request` or `merge_group`) gets its own plot below the previous one, sharing the time axis.
Hovering shows the job and its runner,
clicking a dot opens the job on GitHub. Only needs the core dependencies (`pandas`, `plotly`).
"""

from __future__ import annotations

import logging
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

import pandas as pd
import plotly.express as px

if TYPE_CHECKING:
    from pathlib import Path

    import pyarrow as pa

logger = logging.getLogger(__name__)

COLORS = {"success": "#2ca02c", "failure": "#d62728"}
# Row order of the context plots; other events follow in alphabetical order.
EVENT_ORDER = ("pull_request", "merge_group")
ROW_HEIGHT_PX = 320
EXTRA_HEIGHT_PX = 140
# Opens the job URL (first `customdata` entry) in a new tab when a dot is clicked.
_CLICK_TO_OPEN_JOB_URL = """
document.getElementById('{plot_id}').on('plotly_click', function(data) {
    var url = data.points[0].customdata[0];
    if (url) { window.open(url, '_blank'); }
});
"""


def _event_sort_key(event: str) -> tuple[int, str]:
    """Known contexts first, in `EVENT_ORDER`; all others after them, alphabetically."""
    return (EVENT_ORDER.index(event), "") if event in EVENT_ORDER else (len(EVENT_ORDER), event)


def render(table: pa.Table, output_dir: Path) -> None:
    """Write `<output_dir>/example-viz/<workflow file>.html` for every workflow file in `table`."""
    frame = table.to_pandas()
    frame = frame[frame["job_duration_sec"].notna() & frame["job_started_at"].notna()].copy()
    if frame.empty:
        logger.warning("No finished jobs in the selected time range - nothing to plot (run `cimon sync`).")
        return

    frame["job_started_at"] = pd.to_datetime(frame["job_started_at"], utc=True)
    frame["duration_min"] = frame["job_duration_sec"] / 60
    frame["job_runner_name"] = frame["job_runner_name"].fillna("(unknown)")
    frame["event"] = frame["event"].fillna("(unknown)")

    target_dir = output_dir / "example-viz"
    target_dir.mkdir(parents=True, exist_ok=True)
    for workflow_file, group in frame.groupby("workflow_file"):
        events = sorted(group["event"].unique(), key=_event_sort_key)
        figure = px.scatter(
            group,
            x="job_started_at",
            y="duration_min",
            color="job_conclusion",
            color_discrete_map=COLORS,
            facet_row="event",
            category_orders={"event": events},
            custom_data=["job_url", "job_name", "job_runner_name", "event"],
            title=f"Job durations of {workflow_file} per context (click a dot to open the job)",
            labels={
                "job_started_at": "started (UTC)",
                "duration_min": "duration [min]",
                "job_conclusion": "conclusion",
            },
            height=ROW_HEIGHT_PX * len(events) + EXTRA_HEIGHT_PX,
        )
        # one independent y scale per context; the x axis (time) stays shared
        figure.update_yaxes(matches=None, showticklabels=True)
        figure.for_each_annotation(lambda a: a.update(text=a.text.removeprefix("event=")))
        figure.update_traces(
            hovertemplate=(
                "%{customdata[1]}<br>%{y:.1f} min<br>runner: %{customdata[2]}<br>"
                "context: %{customdata[3]}<extra></extra>"
            ),
        )
        output_path = target_dir / f"{PurePosixPath(workflow_file).stem}.html"
        figure.write_html(output_path, include_plotlyjs="cdn", post_script=_CLICK_TO_OPEN_JOB_URL)
        logger.info(f"Wrote {output_path}")
