# Merge queue

`workflows.parquet` knows *that* a run belongs to the merge queue (`event ==
'merge_group'`, `head_branch` = `gh-readonly-queue/<target>/pr-<nr>-<sha>`),
but not when a PR entered or left the queue. That information comes from the
GraphQL timeline of the pull requests (`AddedToMergeQueueEvent`,
`RemovedFromMergeQueueEvent`, `MergedEvent`). `cimon sync-queue` stores it in
its own file, `merge_queue_events.parquet`, and `cimon queue-size` derives the
queue size from it. Both are independent of `cimon sync` and
`workflows.parquet`.

```bash
uv run cimon sync-queue --from-date 2026-11-01  # needs GH_HOST, GH_OWNER and GH_REPO like sync
uv run cimon queue-size -o queue_size.csv
```

## Syncing: `cimon sync-queue`

- Lists the PRs of the repository, most recently updated first, down to
  `--from-date` (default: today, like `sync`). A PR's `updatedAt` is never
  older than its last queue event, so no queue activity is missed.
- The queue events of every PR found replace that PR's cached rows. Repeated
  calls with the default therefore only refresh what changed today. For the
  first run, or after a gap, pass an earlier `--from-date`. PRs that were never
  queued don't produce rows.
- `--page-size` PRs (default and maximum 100, GitHub's limit per page) share
  one GraphQL request. A request costs about 1 point of the GraphQL quota,
  independent of the page size, so the default is the cheapest choice.
- The command logs the points it used and what is left. `--quota-limit`
  (default: 10% of the GraphQL limit) aborts like it does for `sync`, after
  saving what was fetched so far. PRs are fetched newest first, so repeat the
  run with the same `--from-date` after such an abort.
- `cimon quota` shows the REST and the GraphQL quota (GraphQL has its own
  budget, see [Quota](../../README.md#quota)).

## The file `merge_queue_events.parquet`

One row per event, in this column order:

| Column | Content |
|---|---|
| `event_at` | When the event happened (ISO-8601, UTC) |
| `owner`, `repo`, `host` | Repository the PR belongs to |
| `pr_number`, `pr_state` | PR and its state at the time of the sync (`OPEN`, `MERGED`, `CLOSED`) |
| `head_branch` | Source branch of the PR |
| `base_branch` | Target branch of the PR, i.e. the branch whose queue is meant |
| `event_id` | GraphQL node id of the event |
| `event_type` | `added`, `removed` or `merged` |
| `actor` | Who enqueued/removed/merged the PR |
| `reason` | Only for `removed`: `merged`, `failed_checks`, `merge_conflict`, ... |
| `commit_sha` | Only for `removed`/`merged`: the commit before the removal / the merge commit |
| `cache_updated_at` | When the row was fetched |

The name of the merge queue branch (`gh-readonly-queue/...`) is not part of
the file: GitHub's GraphQL API doesn't provide it. It only appears as the
`head_branch` of `merge_group` runs in `workflows.parquet`.

## Evaluating: `cimon queue-size`

Needs no API access. It pairs every `added` event with the `removed` event
that ended the stay in the queue and prints, per target branch, the maximum
queue size, its time-weighted mean and the share of time with an empty queue.
`--base-branch` restricts it to one target branch. `-o` writes the queue size
after every change (`base_branch`, `event_at`, `queue_size`) as `.csv` or
Parquet.

## Metrics over time: `cimon metrics merge-queue`

```bash
uv run cimon metrics merge-queue                  # reads ~/.cache/cimon/merge_queue_events.parquet
uv run cimon metrics merge-queue --base-branch release/x -o out/visualizations
```

Writes to `<output-dir>/merge-queue/` (default `./out/visualizations`), each
metric as an interactive Plotly page plus a Parquet file with the plotted data:

| Metric | Page / data | What it shows |
|---|---|---|
| Queue size | `queue-size.html`, `queue-size.parquet` | PRs in the queue after every change (step line), plus the daily maximum and the time-weighted daily mean |
| Time in the queue | `time-in-queue.html`, `time-in-queue.parquet` | For every stay that ended with a known end, merged or removed (`failed_checks`, `merge_conflict`, ...): hours from entering the queue to leaving it, plotted at the time it left (click a dot to open the PR, merged and removed in separate colours), plus the daily mean and median. The title shows the overall mean and median |
| Time to merge | `time-to-merge.html`, `time-to-merge.parquet` | The same, but only for stays that ended with the merge |

- Evaluated is one target branch: `--base-branch`, by default the one with the
  most stays in the queue. Times are shown in `--tz` (default `Europe/Berlin`).
- Time in the queue and time to merge are measured per stay, not per PR: a
  PR that was removed twice with `failed_checks` before it was merged has
  three stays, and the time to merge is only the length of the last one. The
  stays are not added up.
- All metrics cover only what is in the cache. The cache holds a PR only if
  it was fetched, so run `cimon sync-queue --from-date <start>` with the start
  of the period you want to look at, otherwise the first part of the series
  is missing or contains only PRs that were active recently.
- Unlike the visualizations of the workflows cache, this one reads
  `merge_queue_events.parquet` directly instead of going through a filter
  spec.

## Known limitation: stays without a known end

GitHub doesn't report a `removed` event for every stay in the queue. A PR can
leave the queue silently and be enqueued again later: `added`, `added`, ...,
`removed`. In a sample, every such case had new commits or a force-push on the
PR branch between the two `added` events, which seems to take the PR out of
the queue without an event. The real end of such a stay is not in the data;
the next `added` is only an upper bound.

These stays, and a trailing `added` of a PR that is no longer open, are
**ignored in all evaluations** (queue size, stay duration, ...), so the
results are lower bounds for the queue size. `cimon queue-size` logs how many
stays were ignored. When this was written, it was about one in ten stays.
A PR with such a stay is not ignored as a whole: its other stays, which end
with a `removed` event, are evaluated.
