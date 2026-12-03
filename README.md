# cimon

[![Python](https://img.shields.io/badge/python-%3E%3D3.10%2C%20%3C3.14-blue?logo=python)](./pyproject.toml)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Pyrefly](https://img.shields.io/badge/types-Pyrefly-blue)](https://pyrefly.org/)
[![Poe the Poet](https://img.shields.io/badge/tasks-Poe%20the%20Poet-blue)](https://poethepoet.natn.io/)
[![Commitizen](https://img.shields.io/badge/commitizen-friendly-brightgreen.svg)](https://commitizen-tools.github.io/commitizen/)
[![prek](https://img.shields.io/badge/hooks-prek-brightgreen)](https://prek.j178.dev/)
[![actionlint](https://img.shields.io/badge/actionlint-GitHub%20Actions-blue?logo=githubactions)](https://github.com/rhysd/actionlint)

[![Bug Report](https://img.shields.io/badge/Bug%20Report-blue?style=flat&logo=github&labelColor=000)](https://github.com/efendi54/cimon/issues/new?assignees=&labels=bug%2Cunconfirmed%2CJira+Ticket+pending&projects=&template=bug-report.yml)
[![Feature Request](https://img.shields.io/badge/Feature%20Request-blue?style=flat&logo=github&labelColor=000)](https://github.com/efendi54/cimon/issues/new?assignees=&labels=enhancement%2CJira+Ticket+pending&projects=&template=feature-request.yml)

Small CLI tool for tracking github action workflow runs related data.

For contributing, testing and releases, see [CONTRIBUTING.md](./CONTRIBUTING.md).

## Prerequisites

- [Python 3.10 through 3.13](./pyproject.toml) and [uv](https://docs.astral.sh/uv/) for the examples below.
- For `sync`, `sync-queue`, `quota` and `runners`: `GH_HOST` (or `--host`) and a matching
  `.netrc` / `$NETRC` entry or `GH_TOKEN` / `GITHUB_TOKEN` (or `--token`).
  `sync` and `sync-queue` additionally need the repository: `GH_OWNER` and `GH_REPO` (or
  `--owner` and `--repo`). Nothing is hard-coded, so `cimon` works with any
  GitHub / GitHub Enterprise host and repository.
- For downloading logs and extracting build metrics: the GitHub CLI `gh` and
  credentials for the job URL's host.
- SQL queries additionally require the optional `viz` dependency, e.g.
  `uv run --extra viz cimon query ...`. The Plotly visualizations themselves
  use standard dependencies.

The [DuckDB Sidekick](https://marketplace.visualstudio.com/items?itemName=PrasertKana.duckdb-sidekick&utm_source=chatgpt.com)
VS Code extension is optional and useful for inspecting Parquet files.

### Dependency Resolution

The project prioritizes [PyPI](https://pypi.org/simple) for dependency
resolution, and `uv.lock` records the resolved package sources. uv also merges
user and system configuration: additional indexes configured there can still
be consulted as fallbacks. Environment variables and command-line options can
override project settings.

To prefer a JFrog index configured in your user or system uv configuration,
comment out the entire `[[tool.uv.index]]` PyPI block in `pyproject.toml`.
To switch back, uncomment it. This changes resolution priority, but existing
`uv.lock` entries still point to their original sources. To update the
lockfile, run `uv lock --upgrade`, then review the resulting source and version
changes: this can also upgrade dependencies. The changed lockfile applies to
everyone using the repository; JFrog must be configured and reachable where
it is used.

## Purpose

The purpose of `cimon` is to **collect, filter and evaluate workflow-run related data** (workflow runs, jobs,
runners, job logs) **better** than the GitHub Actions UI allows. Rather than clicking through the UI run by run,
it collects workflow-run and job history into a local, queryable cache and builds tooling on top of it:

- **Caching** -- incrementally sync workflow runs and jobs from the GitHub
  API into a local Parquet cache, without re-fetching data that hasn't
  changed.
- **Querying** -- filter that cache declaratively (Python API, YAML/JSON spec
  files, SQL, or the `query` CLI command) to answer questions like "which jobs
  failed in the last week" or "which runners are currently busy".
- **Evaluating** -- process job logs (`download-logs`, `metrics build-metrics`)
  and derive metrics from them; further evaluations of workflow runs can be
  added as new `metrics` subcommands (see [Metrics](./docs/features/metrics.md)).
- **Visualizing** -- turn filtered cache data into charts (workflow-run job
  durations) through a small, pluggable rendering pipeline. Build metrics and
  live runner status also have separate HTML visualizations.

The workflow-duration visualization filters the cache and writes both a
Parquet subset and HTML charts. Other commands can query the cache, process
job logs, or fetch live runner status independently:

```mermaid
flowchart LR
    A["GitHub Actions<br>REST API"] -->|"sync"| B[("workflows.parquet<br>local cache")]
    B -->|"metrics workflow-job-durations"| C[("filtered<br>Parquet")]
    C --> D["charts<br>*.html"]
    B -->|"query"| E[("query result<br>Parquet")]
```

### Caching

`cimon sync` fetches GitHub Actions workflow-run and job data via the GitHub
REST API and persists it into a local, append/merge-able Parquet cache
(`workflows.parquet`, one row per run **and** job -- see
[Querying the workflows cache](docs/references/workflow-query.md) for the
row layout). Every other feature that works with workflow-run data (`query`,
`metrics`, `cache-info`) reads from this cache, not the API directly.

```mermaid
flowchart LR
    A["GitHub Actions REST API"]
    A -- "runs in --from-date..--to-date<br>+ active-run scan" --> B["new / non-completed runs"]
    B -- "fetch jobs (concurrent)" --> C["job snapshots"]
    D["completed runs with reusable<br>cached job snapshots"] -. "reuse jobs" .-> E
    C --> E[("merge into<br>workflows.parquet")]
    D --> E
    F[("etag_cache.json")] -. "conditional requests<br>(avoid re-fetching unchanged data)" .-> A
```

To keep repeated syncs fast and light on the API quota:

- Completed runs with terminal cached jobs, creation timestamps and a cached
  snapshot for the current attempt are reused without re-fetching their jobs.
  New or active runs and incomplete or outdated job snapshots are fetched.
- An **ETag cache** (`etag_cache.json`) makes conditional GET requests, so
  unchanged pages return `304 Not Modified` instead of a full payload.
- A separate **active-run scan** (independent of `--from-date`/`--to-date`)
  discovers active runs outside the requested date range, subject to API
  pagination limits. Cached active runs missed by both scans are also
  reconciled individually.
- When reconciling a previously active run returns HTTP 404, its cached active
  workflow status is marked `unavailable` and its job data is preserved. The
  run may have been deleted or may no longer be accessible to the credentials.
  A later listing can refresh it if it becomes visible again.

Everything above is merged into `workflows.parquet` under `--cache-dir`
(default `~/.cache/cimon`), alongside `response.json` (a snapshot of just the
last sync request, not the cumulative cache) and `etag_cache.json`.

#### Example: updating the cache

```bash
uv run cimon sync --workflow pr.yml --from-date 2026-08-01 --to-date 2026-08-31 --cache-dir .
```

`sync` has no built-in repository: set `GH_HOST`, `GH_OWNER` and `GH_REPO` (or
pass `--host`, `--owner` and `--repo`), e.g.

```bash
export GH_HOST=github.example.com GH_OWNER=my-org GH_REPO=my-repo
```

`--from-date` and `--to-date` default to today's UTC date.

Repeat `--workflow` to sync several workflow files in one invocation:

```bash
uv run cimon sync --workflow pr.yml --workflow cas_nightly_and_release.yml
```

Workflows are processed sequentially and merged into the same Parquet cache.
They share the API session, quota limit and ETag cache. `response.json` remains
a snapshot of the last processed workflow, not a combined response. If the quota
limit is reached, fetched data is saved and remaining workflows are not processed.

```bash
Fetching workflow runs ... done (303 runs found)
Workflow runs requiring job update: 12
Cache update completed.
ETag cache:   etag_cache.json (4.1 KB)
GH Response:  response.json (128.4 KB)
    Runs:     303 (2 new, 301 known)
Cache:        workflows.parquet (598.0 KB)
```

Inspect the resulting cache without re-fetching anything:

```bash
uv run cimon cache-info --cache-dir .
```

```bash
Parquet cache: workflows.parquet (598.0 KB)
      .github/workflows/pr.yml (303 RUNS)
      .github/workflows/gitlint.yml (331 RUNS)
      .github/workflows/qg_cas_build_and_test.yml (645 RUNS)
      ...
```

To keep every workflow that's actually triggered on pull requests up to
date in one go, see
[`scripts/sync.sh`](scripts/sync.sh), which
loops `cimon sync` over every workflow file referencing `pull_request`/
`merge_group` and defaults to today's date. It waits for a keypress on exit.
The helper scripts take host, owner, repository, local checkout
(`WORKSPACE_FOLDER`) and the workflow list of
[`sync_static_runner_workflows.sh`](scripts/sync_static_runner_workflows.sh) from the
environment or from `scripts/cimon.env` (git-ignored); copy
[`scripts/cimon.env.example`](scripts/cimon.env.example) and adapt it.

#### Edge case: negative `job_duration_sec`

For jobs that never actually ran (mostly `skipped`, occasionally
`cancelled`), GitHub's API can report `completed_at` a few seconds *before*
`started_at`, which would otherwise yield a negative `job_duration_sec`.
`cimon` clamps this to `None` instead. Because "completed runs whose jobs
are already cached are reused" (see above), a run whose jobs were synced
before this clamp existed keeps a stale, wrong value in
`workflows.parquet` until that run's jobs are rebuilt from their cached
`started_at`/`completed_at` -- which happens automatically the next time the
run is synced (no extra API calls needed), but only for runs within the
sync's requested date range / active-run scan.

To fix already-cached, out-of-range history in one go without touching the
GitHub API, run:

```bash
uv run cimon repair-cache --cache-dir .
```

To remove a created-at range from a cache before re-syncing, preview it first
with `prune-runs --dry-run`. Without `--dry-run`, matching rows are removed
from the specified Parquet file in place:

```bash
uv run cimon prune-runs workflows.parquet --from-date 2026-08-01 --to-date 2026-08-31 --dry-run
```

`--to-date` is required; omitted `--from-date` defaults to `0001-01-01`.
Both boundaries are inclusive and also accept ISO-8601 timestamps.

#### Quota

Since every sync consumes GitHub API quota, check how much is left (reads
`GH_TOKEN`/`GITHUB_TOKEN` and `GH_HOST` from the environment, same as `sync`
(a matching `~/.netrc` entry for the host takes precedence over the token)):

```bash
uv run cimon quota
```

Use `uv run cimon quota --json` for a machine-readable object with `limit`,
`used`, `remaining` and `reset` (Unix timestamp) of the REST API, and the same
keys for GraphQL under `graphql`.

```bash
GitHub API quota:
  Limit:     15000
  Used:      342
  Remaining: 14658
  Reset:     2026-08-31 16:00:00+00:00
GitHub GraphQL quota:
  Limit:     5000
  Used:      26
  Remaining: 4974
  Reset:     2026-08-31 16:00:00+00:00
```

GraphQL has its own budget, separate from REST. Commands using it (currently
`sync-queue`) also log the points they consumed.

#### Aborting a sync before quota runs out

The same token is often shared with other tools/scripts (e.g. other CI jobs,
or someone using the GitHub web UI), and GitHub also enforces secondary/abuse
rate limits independent of the plain remaining-count. Running a sync all the
way down to 0 remaining requests is therefore riskier than necessary, and
what quota is "safe" to leave as a buffer differs per environment (GitHub
Enterprise Server instances can configure their own, often lower, limits).

`cimon sync` accepts `--quota-limit N` to stop once the remaining quota
drops to/below `N`, instead of running until the API itself starts rejecting
requests:

```bash
uv run cimon sync --workflow pr.yml --from-date 2026-08-01 --quota-limit 200
```

If `--quota-limit` isn't given, it defaults to 10% of the token's actual rate
limit ceiling (e.g. `500` for a `5000`-limit token, `1500` for `15000`) --
picked up automatically from `/rate_limit`, so every sync stays protected
without requiring opt-in. Pass an absolute `--quota-limit` to override this.

This is checked twice:

```mermaid
flowchart TD
    S["cimon sync"] --> P{"Preflight check<br>(free /rate_limit call)"}
    P -- "already at/below limit" --> X["abort immediately,<br>no work done"]
    P -- "above limit" --> F["fetch runs + jobs"]
    F --> Q{"quota <= --quota-limit<br>on any response?"}
    Q -- "yes" --> SAVE["save everything fetched<br>so far"] --> AB["abort sync"]
    Q -- "no, more to do" --> F
    F -- "nothing left to fetch" --> DONE["Cache update completed"]
```

- **Before** any work starts (a free `/rate_limit` check that doesn't itself
  consume quota), so a sync that's already doomed fails fast instead of
  fetching workflow runs first.
- **During** the sync, after every API response -- since a single sync can
  consume far more quota than expected (e.g. an unusually busy day). Runs and
  jobs already fetched at that point are still saved to the cache before the
  sync aborts, so nothing already fetched is wasted -- the next sync picks up
  where this one left off (any run left without jobs is simply re-fetched,
  since it isn't recognized as "complete" yet).

### Merge queue

`cimon sync-queue`, `cimon queue-size` and `cimon metrics merge-queue` sync the
merge-queue events of the PRs (when a PR entered and left the queue and why)
into their own Parquet file, independent of `cimon sync`, and derive the queue
size, the time PRs spend in the queue and the time until the merge over time
(with Plotly pages). See [Merge queue](./docs/features/merge-queue.md) for the
commands, the file layout and a known limitation (stays without a known end
are ignored).

### Querying

Once `workflows.parquet` is populated, filter it down to answer questions
like "which jobs failed in the last week" or "which runners are currently
busy". Filters can be expressed as Python, YAML/JSON, or CLI spec files;
these compile to `pyarrow.dataset` expressions. The CLI also supports a
separate DuckDB SQL mode.

```mermaid
flowchart LR
    A["Python builder<br>(WorkflowQuery)"] --> D["pyarrow.dataset<br>expression"]
    B["YAML / JSON<br>spec file"] --> D
    C["cimon query<br>CLI command"] --> D
    D --> E[("filtered rows")]
```

- a fluent Python builder (`WorkflowQuery`), for ad-hoc use in scripts/notebooks;
- a declarative YAML/JSON **spec file** for a saved or dynamically supplied
  filter. The spec syntax (structure, operators, relative date placeholders) is
  documented in
  [Querying the workflows cache -- Declarative spec](docs/references/workflow-query.md#declarative-spec-yamljson);
- the `cimon query` CLI command, which applies one or more spec files to a
  Parquet cache and writes the filtered rows to a new Parquet file. Multiple
  specs are AND-combined;
- the `cimon query --sql-file` mode, for aggregations, calculated columns and
  sorting with DuckDB SQL.

All examples below use the spec/SQL files in
[`tests/example_specs/`](tests/example_specs/), which can be copied as a
starting point.

#### Example: filtering with a spec file

```yaml
# tests/example_specs/filter_by_job_name.yml
all:
  - column: job_conclusion
    op: eq
    value: success
  - column: job_name
    op: contains
    value: "Disk Cleanup"
  - column: job_started_at
    op: gt
    value: "2026-09-18"
```

```bash
uv run cimon query tests/example_specs/filter_by_job_name.yml -i workflows.parquet -o out/filtered.parquet
```

```text
Wrote <count> filtered row(s) to out/filtered.parquet
```

Add `-c/--column` (repeatable) to restrict the output to specific columns,
e.g. `-c run_id -c job_name -c job_duration_sec`.

#### Example: list column and `list_contains`

`list_contains` matches one exact entry of a list column such as
`job_runner_labels` (not just a substring). Still-running jobs on runners with
the label `app-adas-src`:

```yaml
# tests/example_specs/filter_active_jobs.yml
all:
  - column: job_status
    op: eq
    value: "in_progress"
  - column: job_runner_labels
    op: list_contains
    value: "app-adas-src"
```

```bash
uv run cimon query tests/example_specs/filter_active_jobs.yml -i workflows.parquet -o out/active-jobs.parquet \
  -c run_id -c job_name -c job_runner_name
```

#### Example: `starts_with` and `between`

Jobs that ran on a runner of one VM scale set within a time window:

```yaml
# tests/example_specs/filter_runner_lifetime_window.yml
all:
  - column: job_runner_name
    op: starts_with
    value: "vmss-cas-runner-app-adas-src"
  - column: job_started_at
    op: between
    value: ["2026-10-13T00:00:00Z", "2026-10-20T23:59:59Z"]
```

```bash
uv run cimon query tests/example_specs/filter_runner_lifetime_window.yml \
  -i workflows.parquet -o out/runner-window.parquet
```

#### Example: relative dates

`today`, `today_end` and `today-<N>d` placeholders are resolved when the spec
is loaded, so a saved spec never goes stale (see
[Relative date placeholders](docs/references/workflow-query.md#relative-date-placeholders)):

```yaml
# tests/example_specs/filter_today.yml
column: job_started_at
op: between
value: ["today", "today_end"]
```

```bash
uv run cimon query tests/example_specs/filter_today.yml -i workflows.parquet -o out/today.parquet
```

The same works for "the last four days" with `value: ["today-4d", "today_end"]`.

#### Example: nested conditions (`all` / `any` / `not`)

Groups can be nested arbitrarily. Completed runs that have a cancelled job
**or** a job longer than 10 minutes, but no `skipped` job row:

```yaml
# spec.yml
all:
  - column: workflow_status
    op: eq
    value: completed
  - any:
      - column: job_conclusion
        op: eq
        value: cancelled
      - column: job_duration_sec
        op: gt
        value: 600
  - not:
      column: job_conclusion
      op: eq
      value: skipped
```

```bash
uv run cimon query spec.yml -i workflows.parquet -o out/long-or-cancelled.parquet
```

Further operators (`ne`, `ge`, `lt`, `le`, `in`, `is_null`, `is_not_null`) are
listed in
[Supported operators](docs/references/workflow-query.md#supported-operators).

#### Example: combining several spec files

Several specs given on the command line are AND-combined, so small reusable
filters (a time window, a job-name filter, ...) can be mixed freely. Failed
jobs that started today:

```bash
uv run cimon query tests/example_specs/filter_today.yml tests/example_specs/filter_failed_jobs.yml \
  -i workflows.parquet -o out/failed-today.parquet
```

A spec file can also be written as JSON; the structure is identical.

#### Example: querying with SQL

SQL mode requires DuckDB (the `viz` extra). The file must contain exactly
one SELECT statement, with the input Parquet exposed as `source`. A plain
row filter with sorting:

```sql
-- tests/example_specs/filter_build_workflows.sql
SELECT *
FROM source WHERE
workflow_file like '%pr.yml%' or workflow_file like '%qg_cas_build_and_test.yml%'
order by job_started_at
```

```bash
uv run --extra viz cimon query \
  --sql-file tests/example_specs/filter_build_workflows.sql \
  -i workflows.parquet -o out/build-workflows.parquet
```

An aggregation: failed merge-group jobs per job name, with their average
duration, most frequent first:

```sql
-- tests/example_specs/filter_merge_group_failues.sql
SELECT
    job_name,
    COUNT(*) AS failure_count,
    ROUND(AVG(job_duration_sec), 2) AS avg_duration_sec
FROM source
WHERE
    event = 'merge_group'
    AND job_conclusion = 'failure'
    AND workflow_conclusion = 'failure'
GROUP BY job_name
ORDER BY failure_count DESC;
```

```bash
uv run --extra viz cimon query \
  --sql-file tests/example_specs/filter_merge_group_failues.sql \
  -i workflows.parquet -o out/merge-group-failures.parquet
```

SQL mode cannot be combined with spec files or `--column`, and the input and
output paths must differ.

#### Example: filtering from Python

```python
from cimon.workflows.query import WorkflowQuery

rows = (
    WorkflowQuery("workflows.parquet")
    .job_status("in_progress")
    .runner_label("app-adas-src")
    .columns("run_id", "job_name", "job_runner_labels")
    .to_pylist()
)
```

The other building blocks chain the same way. Every filter is AND-combined
with the previous ones:

```python
table = (
    WorkflowQuery("workflows.parquet")
    .event("pull_request", "merge_group")          # shortcut: any of several values
    .job_conclusion("failure")
    .created_between("2026-08-01T00:00:00Z", "2026-08-31T23:59:59Z")
    .isin("workflow_file", [".github/workflows/pr.yml"])   # generic: column is one of ...
    .between("job_duration_sec", 600, 3600)                 # generic: low <= column <= high
    .not_null("pr_number")                                  # generic: column is set
    .filter_spec({"column": "job_name", "op": "contains", "value": "Build"})  # a spec as dict
    .to_table()                                             # pyarrow.Table
)
```

For anything not covered, `.filter(expr)` accepts an arbitrary
`pyarrow.dataset` expression (`import pyarrow.dataset as ds`;
`.filter(ds.field("job_duration_sec") > 600)`).

#### Example: using query results in other commands

The Parquet output of `cimon query` is the input of the evaluation and
visualization commands, e.g. to download and search the logs of all failed
jobs in the cache:

```bash
uv run cimon query tests/example_specs/filter_failed_jobs.yml -i workflows.parquet \
  -o failed_jobs.parquet -c job_url -c job_runner_name
uv run cimon download-logs -i failed_jobs.parquet -p "ERROR:" -o out/logs
```

See [Metrics](./docs/features/metrics.md), [Download logs](#download-logs) and
[Visualizations](#visualizations) for the individual commands.
Each row normally represents one **job** belonging to one **run** (run-level columns like
`run_id`/`workflow_status`/`created_at` repeat across every job row of that
run). A run with no cached jobs has a row with null job fields. See
[Querying the workflows cache](docs/references/workflow-query.md) for the
full row layout, the complete list of supported operators (`eq`, `between`,
`contains`, `list_contains`, ...), and more `WorkflowQuery` examples.

## Features

Features that need more than a few lines are documented in their own file
under [docs/features/](./docs/features/) and only linked from here:

- [Merge queue](./docs/features/merge-queue.md): sync, evaluate and plot the
  merge queue events of the PRs (`sync-queue`, `queue-size`, `metrics merge-queue`).
- [Metrics](./docs/features/metrics.md): every `cimon metrics` subcommand
  (`build-metrics`, `workflow-job-durations`, `example-viz`, `merge-queue`) with
  its question, usage, small use cases and how the numbers are calculated.

### Metrics

`cimon metrics <name>` evaluates the cache and the job logs and renders charts. These are selected examples, not a
complete list; see [Metrics](./docs/features/metrics.md) for details and use cases:

| Command | Question it answers |
|---|---|
| `build-metrics` | How long do Bazel builds take, how well do the local and the remote cache work per runner? |
| `workflow-job-durations` | Where does the runtime of one run go, or what does a job take on average (selected runs, time window)? |
| `example-viz` | Which jobs took how long, per workflow file and context (`pull_request`, `merge_group`)? |
| `merge-queue` | How large was the merge queue over time, how long do PRs stay in it? |

For the visualizations built on the filter-spec pipeline (all but `build-metrics`), see
[Visualizations](#visualizations) below and
[Adding a new visualization](#adding-a-new-visualization).

### Download logs

`cimon download-logs` downloads job log(s) into
`OUTPUT_DIR/logs/<run_id>/<job_id>.log`, accepting the same three input forms as
`cimon metrics build-metrics` (a job URL, a JSON array, or a Parquet file with a
`job_url` column) and reusing the same download routine, including skipping
already-downloaded, non-empty logs:

```bash
uv run cimon download-logs -i build_jobs.parquet -o out/logs
```

The JSON array form is simply a list of job-url strings:

```json
[
  "https://cariad.ghe.com/CAS/app-adas-src/actions/runs/281903722/job/1159770792",
  "https://cariad.ghe.com/CAS/app-adas-src/actions/runs/281903722/job/1159770793"
]
```

Pass `-p/--pattern` (a regular expression) to additionally keep only the
jobs whose downloaded log matches it, writing those to `log-match.parquet`
in `OUTPUT_DIR` (keeping all original columns for Parquet input; URL/JSON
input only produces a `job_url` column). If nothing matches, a warning is
logged and no new result file is written; an existing result file is not
removed. Without `--pattern`, logs are simply downloaded and no result file
is written:

```bash
uv run cimon download-logs -i build_jobs.parquet -p "ERROR:" -o out/logs
```

Downloaded logs always go into, and stay in, `OUTPUT_DIR/logs`, persisted
across runs, so a later call over the same (or an overlapping) input can
skip logs it already downloaded without consuming GitHub API quota again.
Pass `--clear-logs` together with `-p/--pattern` to delete the logs of
non-matching jobs again once the analysis is done, keeping only the logs of
matching jobs on disk.

### Runner status

`cimon runners` fetches live self-hosted runner status for an organization or
repository and prints online/offline and busy counts. Each call also appends a
snapshot to `runner_status.parquet` and writes a timestamped JSON snapshot
under `runner_status_snapshots/` in `--cache-dir` (default `~/.cache/cimon`).
Optionally, `-o` writes an HTML treemap of runner labels and names by status:

```bash
mkdir -p out
uv run cimon runners --org <org> -o out/runner-status.html
# Or use --owner <owner> --repo <repo> instead of --org.
```

### Visualizations

`cimon` can turn the `workflows.parquet` cache into charts through a small,
pluggable visualization pipeline: a declarative filter **spec** narrows the
cache down to the rows one visualization cares about, the filtered rows are
persisted as their own Parquet file, and a registered **render** function
turns that Parquet data into an actual chart.

The spec is normally a static YAML file. Visualizations that depend on a parameter (e.g. one specific workflow run,
see [`workflow-job-durations`](./docs/features/metrics.md#workflow-job-durations)) have **no spec file**: they build
the same kind of filter spec in code at runtime from the `-p KEY=VALUE` parameters.

```mermaid
flowchart LR
    A[("workflows.parquet<br>(full cache)")] --> B["filter spec (YAML,<br>or built from -p parameters)"]
    B --> C[("filtered subset<br>out/visualizations/&lt;name&gt;.parquet")]
    C --> D["render(table, output_dir)"]
    D --> E["chart(s)<br>*.html"]
```

Each visualization is registered under a short name in
[`cimon.visualization.registry`](src/cimon/visualization/registry.py), and exposed as its own
`cimon metrics` subcommand:

```bash
uv run cimon metrics workflow-job-durations -i workflows.parquet -o out/visualizations -p 'run-url=https://<host>/<owner>/<repo>/actions/runs/<run_id>'
```

Pandas and Plotly are standard dependencies, required by both `cimon metrics build-metrics` and
`cimon metrics workflow-job-durations`.

Currently registered:

| Name | Spec | What it shows |
|---|---|---|
| `example-viz` | [`example_viz.yml`](src/cimon/visualization/specs/example_viz.yml) | simple template: duration of the finished jobs of a recent time window, one clickable page per workflow file with a plot per context, see [`example-viz`](./docs/features/metrics.md#example-viz) |
| `workflow-job-durations` | none (spec built from `run-url`, `run-urls-file` or `--from-date`/`--to-date`) | single-run timeline and contribution, or average job phases across selected runs or a time window, see [`workflow-job-durations`](./docs/features/metrics.md#workflow-job-durations) |

There is no `cimon visualize` command: every registered visualization is a
`cimon metrics <name>` subcommand.

All metrics, with their use cases, are described in [Metrics](./docs/features/metrics.md).

### Adding a new visualization

A visualization is three small pieces: a filter spec, a render function, and
one line registering them together, plus a `cimon metrics` subcommand to expose it on the CLI
(the registry itself does not auto-generate one). (If it depends on parameters, the "spec" is
a `spec_builder` function instead of a YAML file, see
[`workflow-job-durations`](./docs/features/metrics.md#workflow-job-durations).) The steps below are
exactly how the real [`example-viz`](./docs/features/metrics.md#example-viz) is built.

```mermaid
flowchart LR
    A["1. filter spec<br>(YAML)"] --> C["register()"]
    B["2. render(table,<br>output_dir)"] --> C
    C --> D["3. cimon metrics &lt;name&gt;<br>(wired in __main__.py)"]
```

**1. Write a filter spec** -- a YAML file describing which rows to keep (see
[Declarative spec](docs/references/workflow-query.md#declarative-spec-yamljson) for the
full spec syntax). Create the `specs` directory if it does not exist:

```yaml
# src/cimon/visualization/specs/example_viz.yml
all:
  - column: job_conclusion
    op: in
    value: [success, failure]
  - column: job_started_at
    op: between
    value: ["today-7d", "today_end"]
```

**2. Write a render function** -- it takes the already-filtered `pa.Table`
and an output directory, and produces whatever chart(s) you want (Plotly, matplotlib,
Textual, ...). Abbreviated from
[`example_viz.py`](src/cimon/visualization/renderers/example_viz.py); `custom_data` plus the
`plotly_click` script make a dot open its job:

```python
# src/cimon/visualization/renderers/example_viz.py
def render(table: pa.Table, output_dir: Path) -> None:
    frame = table.to_pandas()
    ...
    for workflow_file, group in frame.groupby("workflow_file"):
        figure = px.scatter(
            group, x="job_started_at", y="duration_min", color="job_conclusion",
            custom_data=["job_url", "job_name", "job_runner_name"],
        )
        figure.write_html(target_dir / f"{PurePosixPath(workflow_file).stem}.html",
                          post_script=_CLICK_TO_OPEN_JOB_URL)
```

**3. Register it** in
[`cimon.visualization.registry`](src/cimon/visualization/registry.py):

```python
def _render_example_viz(table: pa.Table, output_dir: Path) -> None:
    from cimon.visualization.renderers.example_viz import render

    render(table, output_dir)


register(
    Visualization(
        name="example-viz",
        spec_path=SPECS_DIR / "example_viz.yml",
        render=_render_example_viz,
    ),
)
```

**4. Wire a `cimon metrics` subcommand** in [`cimon.__main__`](src/cimon/__main__.py), following
the `example-viz` command as a template -- it just needs to call
`pipeline.run("example-viz", input_path, output_dir)` (plus `params` for a parametrized
visualization).

That's it:

```bash
uv run cimon metrics example-viz -i workflows.parquet -o out/visualizations
```

filters the cache and writes one chart per workflow file. Add a test next to
[`test_example_viz.py`](tests/visualization/test_example_viz.py).

Parametrized visualizations (see [`workflow-job-durations`](./docs/features/metrics.md#workflow-job-durations)) are
registered like the others, but instead of a static `spec_path` (YAML file) they
provide a `spec_builder(params)` that builds the filter spec in code from the `-p` parameters, declare their accepted
`params`, and their `render` receives the parameters as a third argument (see
`cimon.visualization.registry.Visualization`). The accepted `-p` parameters are listed in the `--help` output of
the corresponding `cimon metrics` subcommand.
