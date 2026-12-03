# Metrics

The `cimon metrics` subcommands evaluate the data cimon collects (the workflow-run cache `workflows.parquet`, job
logs, the merge-queue events) and turn it into numbers and charts. This page describes every metric: the question it
answers, how to call it, a few small use cases and how the numbers are calculated.

> **Note:** the metrics are **selected examples** of what can be evaluated from workflow-run data, not a fixed or
> complete list. Further evaluations (e.g. queue times per runner, flaky-job rates, failure statistics from a log
> pattern) can be added as additional `metrics` subcommands. They typically combine the existing building blocks:
> select rows with [`cimon query`](../../README.md#querying), optionally fetch logs with
> [`download-logs`](../../README.md#download-logs), and render results as described in
> [Adding a new visualization](../../README.md#adding-a-new-visualization).

| Command | Question it answers | Data source | Output |
|---|---|---|---|
| [`build-metrics`](#build-metrics) | How long do Bazel builds take and how well do the caches work, per runner? | job logs (downloaded with `gh`) | JSON/Markdown per job, HTML trends |
| [`workflow-job-durations`](#workflow-job-durations) | Where does the runtime of one run go? What does a job take on average? | `workflows.parquet` | HTML pages |
| [`example-viz`](#example-viz) | Which jobs took how long, per workflow file and context (`pull_request`, `merge_group`)? | `workflows.parquet` | one HTML page per workflow file |
| [`merge-queue`](#merge-queue) | How large was the merge queue over time? How long do PRs stay in it? | `merge_queue_events.parquet` | HTML pages + Parquet data |

All commands that read the workflow cache take `-i/--input` (default `~/.cache/cimon/workflows.parquet`) and
`-o/--output-dir`, so run [`cimon sync`](../../README.md#caching) first. The data a chart is drawn from is written
next to it as Parquet file, so it can be inspected or re-used.

## `build-metrics`

**Question:** how long do the Bazel builds in a job take, and how effective are the local and the shared remote cache?

`cimon metrics build-metrics` extracts Bazel build duration and cache-hit information from GitHub Actions job logs.
It accepts one of three input forms:

- a single GitHub Actions job URL;
- a JSON array containing `{"job": {"job_url": ...}}` entries;
- a Parquet file with a `job_url` column, typically produced by `cimon query`.

These three input forms are also accepted by `cimon download-logs` (see [Download logs](../../README.md#download-logs));
both commands use the same log downloader. To reuse logs between them, pass `download-logs`'s `OUTPUT_DIR/logs` as the
`build-metrics` output directory. Their JSON form differs though: `download-logs` only needs job URLs, so it takes a
plain array of URL strings instead of `build-metrics`' `{"job": {...}}` entries.

For Parquet input, an optional `job_runner_name` column is carried into the runner comparison chart. The command uses
`gh api`, so GitHub CLI must be installed. Credentials are selected for each URL's host: a matching `~/.netrc` (or
`$NETRC`) entry takes precedence over environment tokens; otherwise `gh`'s saved login can be used. The same applies
to `download-logs`.

```mermaid
flowchart LR
    A["job URL(s)<br>URL / JSON / Parquet"] --> B["download or reuse<br>job logs"]
    B --> C["find bazel build commands<br>and final INFO cache stats"]
    C --> D["per-job<br>JSON + Markdown"]
    C --> E["multi-job<br>HTML trends"]
```

For each `bazel build` invocation, cimon records its targets, Bazel configs, duration, and the raw Bazel
process-strategy counts (`action cache hit`, `remote cache hit`, `internal`, `processwrapper-sandbox`, `local`). From
those counts it derives three ratios (see [Cache-hit ratios](#cache-hit-ratios)) instead of a single "cache-hit
rate", because a combined local+remote rate cannot tell a specific runner's own cache health apart from the shared
remote cache.

### Use case: how did the build of one job perform?

```bash
uv run cimon metrics build-metrics \
  https://cariad.ghe.com/CAS/app-adas-src/actions/runs/281903722/job/1159770792 \
  out/build-metrics
```

A single URL writes the log, a JSON file and a Markdown table for that job, but no aggregate charts.

### Use case: is one runner's cache worse than the others?

First create a Parquet file containing the build jobs of interest, including `job_url` and optionally
`job_runner_name`. Then process all selected jobs:

```bash
uv run cimon query tests/example_specs/filter_build_jobs.yml \
  -i workflows.parquet \
  -o build_jobs.parquet \
  -c job_url \
  -c job_runner_name

uv run cimon metrics build-metrics build_jobs.parquet out/build-metrics
```

For non-empty Parquet or JSON input, the output is organized by workflow run and job ID with aggregate charts at the
output root. Missing runner names are grouped as `(unknown)`:

```text
out/build-metrics/
├── 281903722/
│   ├── 1159770792.log
│   ├── 1159770792.json
│   └── 1159770792.md
├── cache-hit-rate-trend.html
├── runner-cache-health.html
└── runner-cache-trend.html
```

- `<job_id>.log` is the downloaded GitHub Actions log.
- `<job_id>.json` contains the structured job and build metrics.
- `<job_id>.md` contains a readable per-build table with the source log lines.
- `cache-hit-rate-trend.html` plots hit rate and duration over time, one line per Bazel config (hover shows the
  targets built together in that invocation).
- `runner-cache-health.html` compares `local_cache_effectiveness`, `hit_rate`, and `executed_share` distributions
  between runners (see [Cache-hit ratios](#cache-hit-ratios)), plus a runner x time-bucket heatmap of
  `local_cache_effectiveness` below the box plots -- one row per runner, so it stays readable with many (often
  short-lived) runners, unlike a line-per-runner time series.
- `runner-cache-trend.html` shows the same three metrics over time, one color per runner. Click runner names in the
  legend to isolate specific runners. The top `local_cache_effectiveness` panel is the relevant view for
  runner-specific cache warming and degradation.

Use the same output directory on repeated calls to avoid downloading logs again. Existing non-empty logs are reused,
while new downloads are first written to a temporary `.log.part` file and only moved into place after a successful
download. JSON and Markdown are regenerated from the cached logs; Parquet or JSON input also generates aggregate
HTML. A single URL does not generate aggregate charts. If no output directory is given, it defaults to `/tmp`.

### Cache-hit ratios

Bazel reports each build's processes under one of five strategies: `action cache hit` (this runner's own
on-disk/incremental cache), `remote cache hit` (the shared remote cache), `internal` (bookkeeping, e.g. symlinks --
never a cache candidate), and `processwrapper-sandbox`/`local` (both: a real execution on this runner). Cimon derives
three ratios from these counts:

| Metric | Formula | What it tells you |
|---|---|---|
| `hit_rate` | `(action + remote) / (action + remote + internal + local + sandbox)` | Overall build-level cache effectiveness. **Not** a runner signal: `remote` is shared and `internal` dilutes it. |
| `local_cache_effectiveness` | `action / (action + local + sandbox)` | Of the processes *not* covered by the shared remote cache, the share this runner's own cache already had. This is the actual runner-quality signal. |
| `executed_share` | `(local + sandbox) / (action + remote + local + sandbox)` | Share of non-internal processes this runner genuinely executed; includes remote hits in the denominator. |

`local_cache_effectiveness` is `None` (shown as `n/a` in the per-build Markdown table) when there are no local hits
or executions, e.g. a build entirely resolved by the remote cache. `executed_share` is `None` only when there are no
non-internal processes; for a remote-cache-only build it is zero.

## `workflow-job-durations`

**Question:** where does the runtime go -- in one run, in a selection of runs, or on average in a time window?

The visualization has **no spec file**: it builds its filter spec in code from the parameters (`spec_for_run` in
[`run_timeline.py`](../../src/cimon/visualization/renderers/run_timeline.py)). The filtered rows are written to
`<output-dir>/workflow-job-durations.parquet` (overwritten per call) before they are rendered. Parameters other than
the dates are passed with `-p KEY=VALUE`: `run-url`, `run-urls-file`, `individual-html`, `tz` (time zone, default
`Europe/Berlin`) and `gap` (tolerance in seconds for the critical path, default 120).

It works in three modes, chosen by the arguments:

| Mode | Arguments | Result |
|---|---|---|
| [One run](#use-case-why-was-this-run-slow) | `-p run-url=...` | timeline, contribution per stage and critical path of that run |
| [Selected runs](#use-case-average-over-a-selection-of-runs) | `-p run-urls-file=...` | average job phases over the runs of a Parquet file |
| [Time window](#use-case-average-over-a-time-window) | `--from-date` and/or `--to-date` | average job phases over all cached runs created in the window |

### Use case: why was this run slow?

Pass a workflow-run URL as copied from the browser. The run has to be in the cache (see `cimon sync`); without
`/attempts/<n>` the latest cached attempt is used:

```bash
uv run cimon metrics workflow-job-durations -p 'run-url=https://<host>/<owner>/<repo>/actions/runs/<run_id>'
# a specific attempt:
uv run cimon metrics workflow-job-durations -p 'run-url=https://<host>/<owner>/<repo>/actions/runs/<run_id>/attempts/2'
```

End to end, starting from an empty cache:

```bash
uv run cimon sync --workflow pr.yml --from-date 2026-11-27 --to-date 2026-11-27 --cache-dir .
uv run cimon metrics workflow-job-durations -i workflows.parquet -o out/visualizations \
  -p 'run-url=https://cariad.ghe.com/CAS/app-adas-src/actions/runs/468454887'
```

The command filters the cache down to that run, logs the job tables on the console and writes
`out/visualizations/run-<run_id>-attempt-<n>.html` with

1. a **timeline**: one row per stage (first ` / `-separated part of the job name), one bar per job phase: orange
   while the job **waits for a runner** (`job_created_at` -> `job_started_at`), then coloured by status while it
   runs. Jobs that are still running or queued end at the cache snapshot (dashed line). Click a bar to open the job;
2. the **contribution per stage**: wall-clock time with at least one job waiting for a runner / running, and the
   summed running time (effort) -- stages run in parallel, so the shares add up to more than 100 %;
3. a **critical path** (heuristic): from the job that ended last, step back to the job that ended right before it was
   created, including each job's runner wait. The real `needs:` dependencies are not part of the cache. A long
   orange part on the path means the run was delayed by runner availability rather than by job runtime.

Waiting times need `job_created_at` in the cache. Runs cached before that column existed show no waiting time until
`cimon sync` refetches them (it does so once, for runs inside the synced `--from-date`/`--to-date` range). If a job's
creation timestamp is after its start, the timeline warns and labels its runner wait as unknown in the job hover
text. Its execution bar remains visible if it has an execution interval. Wall-clock and critical-path estimates for
the attempt may be affected; the cache is not changed. Skipped jobs are left out.

### Use case: average over a selection of runs

Pass `-p run-urls-file=<selection.parquet>` **instead of** `-p run-url=...` to analyze several runs. This file
supplies both the `workflow_run_url` values and the complete job data used for plotting. No default cache is accessed
and no additional `-i` is needed (combining it with `run-urls-file` is rejected). A URL-only file is insufficient.
For example, use `cimon query` to select the runs (say, of one branch) into a Parquet file first, keeping all job
columns rather than restricting the output to URLs.

```bash
# Average pages only, directly from the supplied job data:
uv run cimon metrics workflow-job-durations \
  -p run-urls-file=selected-runs.parquet \
  -p individual-html=false \
  -o out/averages

# Average pages plus the existing per-run pages (the default):
uv run cimon metrics workflow-job-durations \
  -p run-urls-file=selected-runs.parquet \
  -o out/averages
```

Each workflow gets one shared output directory:

```text
<workflow-file>-<identity-hash>/
  averages.html
  runs/
    run-123-attempt-1.html
    run-456-attempt-1.html
```

The identity hash is the first 12 SHA-256 characters of `host/owner/repo/workflow_file`. The averages and their
corresponding individual runs are therefore always grouped together.

Duplicate run references are removed. A URL with `/attempts/<n>` selects that attempt; otherwise the latest cached
attempt is selected. Overlapping base/attempt references do not count the same attempt twice. Mixed
workflows/repositories get separate summaries. URLs that do not match the job data are reported before HTML
generation; malformed, empty or missing files, missing required job columns and invalid `individual-html` values
also fail explicitly.

Optional individual pages use the same renderer as for one run and are saved under the same workflow directory in
`runs/run-<id>-attempt-<n>.html`, preventing collisions across workflows/repositories. `individual-html=false` does
not generate these pages and does not remove old output files.

### Use case: average over a time window

Give a time window with `--from-date` and/or `--to-date` to average **all runs in the cache** that were created in
it (`created_at`, like `cimon sync` and `prune-runs`), e.g. to see how the runner wait times of the last week
developed:

```bash
uv run cimon metrics workflow-job-durations --from-date 2026-11-25 --to-date 2026-11-30 -o out/averages
uv run cimon metrics workflow-job-durations --from-date 2026-11-25    # until today
```

- The statistics and pages are the same as for a selection (one `averages.html` per workflow, the latest cached
  attempt of every run). The runs in the window are filtered from the cache (`-i`, default
  `~/.cache/cimon/workflows.parquet`) into the intermediate `workflow-job-durations.parquet`, which stays
  inspectable. No separate file is needed.
- `--from-date`/`--to-date` accept `YYYY-MM-DD` or an ISO-8601 timestamp. A plain `--to-date` includes its whole day.
  Without `--to-date` the window ends today, without `--from-date` it has no start.
- As soon as one of them is given, `-p run-url=...` and `-p run-urls-file=...` are ignored (a warning is logged).
  `-p tz`, `-p gap` and `-p individual-html` still work.
- The per-run pages are off by default here (`individual-html=false`), since a window can hold thousands of runs;
  pass `-p individual-html=true` to write them anyway.
- A window without any run in the cache is reported as an error. The page titles show the window.

### How the averages are calculated

Bars show the average **runner waiting time** (job created -> started) and **execution time** (started ->
completed), grouped by the **full job name and outcome**. Successful, failed and cancelled executions are not mixed.
A diamond marks the mean total (created -> completed). Hover for the median and valid sample count of each metric.
One job execution in a run attempt is one observation; this is not a stage wall-clock or critical-path average. Per
run only the latest cached attempt counts (unless an explicit attempt is selected by URL).

Only completed, non-skipped jobs count towards statistics. Missing or invalid timestamps are excluded per metric,
never replaced with zero. Thus a job lacking `job_created_at` may still contribute execution time but not
waiting/total time. Phase means use their own valid samples, whereas the total uses paired samples, so the stacked
phase means may differ from the total marker. Duration arithmetic uses UTC to avoid daylight-saving distortions.
Running/queued jobs remain visible in the optional individual pages only. If no valid completed-job measurements
exist, the command reports an error.

## `example-viz`

**Question:** which jobs took how long, and did they run in a pull request or in the merge queue?

A deliberately simple visualization that also serves as a template for your own (see
[Adding a new visualization](../../README.md#adding-a-new-visualization)). Its spec,
[`example_viz.yml`](../../src/cimon/visualization/specs/example_viz.yml), keeps finished jobs (`success`/`failure`)
that started within a time window given with relative date placeholders (the committed spec uses the last 7 days via
`today-7d`, see [Querying](../../README.md#querying)). The renderer
[`example_viz.py`](../../src/cimon/visualization/renderers/example_viz.py) turns them into a Plotly scatter plot per
workflow file: one dot per job (x: start time, y: duration, colour: conclusion). Each context the run was triggered
in (its `event`, e.g. `pull_request` or `merge_group`) gets its own plot below the previous one, with a shared time
axis and its own duration scale. Hovering shows the job name, runner and context, and **clicking a dot opens the job
on GitHub** (via the `job_url` column).

### Use case: do jobs take longer in the merge queue than in the PR?

```bash
uv run cimon sync --workflow pr.yml --from-date 2026-11-23 --to-date 2026-11-30 --cache-dir .
uv run cimon metrics example-viz -i workflows.parquet -o out/visualizations
```

```text
INFO: Wrote <n> filtered row(s) to out/visualizations/example-viz.parquet
INFO: Wrote out/visualizations/example-viz/pr.html
```

Open `out/visualizations/example-viz/pr.html` in a browser: the upper plot shows the jobs of `pull_request` runs, the
one below those of `merge_group` runs. To change what is shown, edit the spec (e.g. another time window, or
`job_runner_labels` with `list_contains`); to change how it is drawn, edit the renderer.

## `merge-queue`

**Question:** how many PRs were in the merge queue over time, how long do they stay in it, and how long does it take
from entering the queue until the merge?

```bash
uv run cimon sync-queue --from-date 2026-08-01   # first: fetch the queue events
uv run cimon metrics merge-queue                  # queue size, time in queue, time to merge
```

It writes three pages (each with a Parquet file of the plotted data) for one target branch:
`queue-size.html`, `time-in-queue.html` and `time-to-merge.html`.

### Use case: how long does a PR wait in the queue?

Open `time-in-queue.html` for the time from entering the queue until the PR was merged or removed (failed checks,
merge conflict, ...), or `time-to-merge.html` for the stays that ended with the merge. The title shows the overall
mean and median, the lines the daily mean and median, and a click on a dot opens the PR.

### Use case: how busy was the queue?

Open `queue-size.html`: the step line is the number of PRs in the queue after each change, together with the daily
maximum and the time-weighted daily mean.

The details (options, how the queue size is derived, the file `merge_queue_events.parquet` and the limitation that
stays without a known end are ignored) are described in [Merge queue](merge-queue.md).
