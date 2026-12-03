# ruff: noqa: CPY001
"""Sync merge-queue events of pull requests (GraphQL timeline) and derive the queue size from them."""

from __future__ import annotations

import datetime as dt
import json
import logging
from itertools import pairwise
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from cimon.github_api import (
    RATE_LIMIT_SELECTION,
    QuotaLimitReachedError,
    fetch_quota,
    graphql_post,
    graphql_quota_reached,
    graphql_url,
    log_graphql_usage,
)
from cimon.parquet_io import write_table_atomic
from cimon.workflows.synch import DEFAULT_QUOTA_LIMIT_FRACTION

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from cimon.github_api import GitHubSession

logger = logging.getLogger(__name__)

MERGE_QUEUE_PARQUET_FILE_NAME = "merge_queue_events.parquet"
DEFAULT_PAGE_SIZE = 100
TIMELINE_PAGE_SIZE = 100

MERGE_QUEUE_SCHEMA = pa.schema(
    [
        ("event_at", pa.string()),
        ("owner", pa.string()),
        ("repo", pa.string()),
        ("host", pa.string()),
        ("pr_number", pa.int64()),
        ("pr_state", pa.string()),
        ("head_branch", pa.string()),
        ("base_branch", pa.string()),
        ("event_id", pa.string()),
        ("event_type", pa.string()),
        ("actor", pa.string()),
        ("reason", pa.string()),
        ("commit_sha", pa.string()),
        ("cache_updated_at", pa.string()),
    ],
)

EVENT_TYPES = {
    "AddedToMergeQueueEvent": "added",
    "RemovedFromMergeQueueEvent": "removed",
    "MergedEvent": "merged",
}

_TIMELINE_SELECTION = """
  state
  headRefName
  baseRefName
  timelineItems(first: %(page_size)d, after: %(after)s,
      itemTypes: [ADDED_TO_MERGE_QUEUE_EVENT, REMOVED_FROM_MERGE_QUEUE_EVENT, MERGED_EVENT]) {
    pageInfo { hasNextPage endCursor }
    nodes {
      __typename
      ... on AddedToMergeQueueEvent { id createdAt enqueuer { login } }
      ... on RemovedFromMergeQueueEvent { id createdAt reason enqueuer { login } beforeCommit { oid } }
      ... on MergedEvent { id createdAt actor { login } commit { oid } }
    }
  }
"""


def _pull_requests_query(owner: str, repo: str, page_size: int, cursor: str | None) -> str:
    """Build a query for one page of PRs (most recently updated first) with their first queue events."""
    selection = _TIMELINE_SELECTION % {"page_size": TIMELINE_PAGE_SIZE, "after": "null"}
    return (
        f"{{ repository(owner: {json.dumps(owner)}, name: {json.dumps(repo)}) {{ "
        f"pullRequests(first: {page_size}, after: {json.dumps(cursor)}, "
        "orderBy: {field: UPDATED_AT, direction: DESC}) { "
        f"pageInfo {{ hasNextPage endCursor }} nodes {{ number updatedAt {selection} }} }} }} "
        f"{RATE_LIMIT_SELECTION} }}"
    )


def _timeline_query(owner: str, repo: str, number: int, cursor: str) -> str:
    """Build a query for the next timeline page of one PR (aliased `p<number>`)."""
    selection = _TIMELINE_SELECTION % {"page_size": TIMELINE_PAGE_SIZE, "after": json.dumps(cursor)}
    return (
        f"{{ repository(owner: {json.dumps(owner)}, name: {json.dumps(repo)}) {{ "
        f"p{number}: pullRequest(number: {number}) {{ {selection} }} }} {RATE_LIMIT_SELECTION} }}"
    )


def _check_quota(session: GitHubSession, quota_limit: int | None) -> None:
    if graphql_quota_reached(session, quota_limit):
        remaining = session.graphql_rate_limit["remaining"]
        msg = f"GitHub GraphQL quota limit reached: {remaining} remaining <= configured limit {quota_limit}"
        raise QuotaLimitReachedError(msg)


def fetch_timelines(
    session: GitHubSession,
    url: str,
    owner: str,
    repo: str,
    from_date: str | None,
    *,
    page_size: int = DEFAULT_PAGE_SIZE,
    quota_limit: int | None = None,
) -> Iterator[tuple[int, dict[str, Any]]]:
    """
    Yield `(pr_number, {"state", "head", "base", "nodes"})` for every PR updated at/after `from_date` with queue events.

    PRs are listed most recently updated first, so paging stops at the first PR
    older than `from_date`. A PR with more than `TIMELINE_PAGE_SIZE` events is
    followed up page by page. Raises `QuotaLimitReachedError` before a request
    that would go below `quota_limit`.
    """
    cursor = None
    while True:
        _check_quota(session, quota_limit)
        data = graphql_post(session, url, _pull_requests_query(owner, repo, page_size, cursor))
        connection = data["repository"]["pullRequests"]

        for pull_request in connection["nodes"]:
            if from_date and pull_request["updatedAt"] < from_date:
                return

            number = pull_request["number"]
            timeline = pull_request["timelineItems"]
            nodes = list(timeline["nodes"])
            while timeline["pageInfo"]["hasNextPage"]:
                _check_quota(session, quota_limit)
                query = _timeline_query(owner, repo, number, timeline["pageInfo"]["endCursor"])
                timeline = graphql_post(session, url, query)["repository"][f"p{number}"]["timelineItems"]
                nodes += timeline["nodes"]
            if nodes:
                yield (
                    number,
                    {
                        "state": pull_request["state"],
                        "head": pull_request["headRefName"],
                        "base": pull_request["baseRefName"],
                        "nodes": nodes,
                    },
                )

        if not connection["pageInfo"]["hasNextPage"]:
            return
        cursor = connection["pageInfo"]["endCursor"]


def _login(user: dict[str, Any] | None) -> str | None:
    return user["login"] if user else None


def timeline_rows(
    number: int,
    entry: dict[str, Any],
    owner: str,
    repo: str,
    host: str,
    cache_updated_at: str,
) -> list[dict[str, Any]]:
    """Flatten one PR's timeline into `MERGE_QUEUE_SCHEMA` rows, keeping the API's chronological order."""
    rows = []
    for node in entry["nodes"]:
        commit = node.get("beforeCommit") or node.get("commit")
        rows.append(
            {
                "owner": owner,
                "repo": repo,
                "host": host,
                "pr_number": number,
                "pr_state": entry["state"],
                "head_branch": entry["head"],
                "base_branch": entry["base"],
                "event_id": node["id"],
                "event_type": EVENT_TYPES[node["__typename"]],
                "event_at": node["createdAt"],
                "actor": _login(node.get("enqueuer") or node.get("actor")),
                "reason": node.get("reason"),
                "commit_sha": commit["oid"] if commit else None,
                "cache_updated_at": cache_updated_at,
            },
        )
    return rows


def _read_cache(cache_path: Path) -> pa.Table:
    """Read the cache, bringing a file written with an older schema (columns missing/reordered) up to date."""
    if not cache_path.exists():
        return MERGE_QUEUE_SCHEMA.empty_table()

    table = pq.read_table(cache_path)
    for field in MERGE_QUEUE_SCHEMA:
        if field.name not in table.schema.names:
            table = table.append_column(field, pa.nulls(table.num_rows, field.type))
    return table.select(MERGE_QUEUE_SCHEMA.names)


def sync_merge_queue(
    session: GitHubSession,
    host: str,
    owner: str,
    repo: str,
    cache_dir: Path,
    *,
    from_date: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    quota_limit: int | None = None,
) -> int:
    """
    Fetch the merge-queue timeline of every PR updated at/after `from_date` and merge it into the cache.

    The rows of each fetched PR replace its cached rows. What was fetched is
    written to the cache even if the quota limit aborts the run (PRs are
    fetched newest first, so repeat the run with the same `from_date`).
    Returns the number of PRs with queue events that were fetched.
    """
    cache_path = cache_dir / MERGE_QUEUE_PARQUET_FILE_NAME
    cached = _read_cache(cache_path)

    graphql_quota = fetch_quota(session, f"https://{host}/api/v3", "graphql")
    if quota_limit is None:
        quota_limit = round(graphql_quota["limit"] * DEFAULT_QUOTA_LIMIT_FRACTION)
        logger.info(
            f"No --quota-limit given; defaulting to {quota_limit} "
            f"({DEFAULT_QUOTA_LIMIT_FRACTION:.0%} of the {graphql_quota['limit']} GraphQL quota limit)",
        )
    if graphql_quota["remaining"] <= quota_limit:
        msg = (
            f"GitHub GraphQL quota limit reached: {graphql_quota['remaining']} remaining "
            f"<= configured limit {quota_limit}"
        )
        raise QuotaLimitReachedError(msg)

    now = dt.datetime.now(tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    fetched: dict[int, list[dict[str, Any]]] = {}
    try:
        for number, entry in fetch_timelines(
            session,
            graphql_url(host),
            owner,
            repo,
            from_date,
            page_size=page_size,
            quota_limit=quota_limit,
        ):
            fetched[number] = timeline_rows(number, entry, owner, repo, host, now)
    finally:
        if fetched:
            # PyArrow registers these compute functions dynamically.
            kept = cached.filter(
                pc.invert(  # pyrefly: ignore[missing-attribute]
                    pc.is_in(cached["pr_number"], pa.array(list(fetched), pa.int64())),  # pyrefly: ignore[missing-attribute]
                ),
            )
            new_rows = [row for rows in fetched.values() for row in rows]
            merged = pa.concat_tables([kept, pa.Table.from_pylist(new_rows, schema=MERGE_QUEUE_SCHEMA)])
            write_table_atomic(merged, cache_path)
            logger.info(f"Wrote {len(new_rows)} event(s) of {len(fetched)} PR(s) to {cache_path}")
        log_graphql_usage(session)

    return len(fetched)


def _parse_time(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def queue_intervals(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """
    Pair each PR's `added` events with the `removed` event that ended the stay in the queue.

    `closed_by` is the `removed` event's reason (merged, failed_checks, ...) or
    "open" for a PR still in the queue (`end` is None).

    Stays whose end is unknown are ignored and only counted (second return
    value): an `added` followed by another `added` without a `removed` in
    between (GitHub doesn't report every dequeue, e.g. none when new commits
    are pushed to the PR), and a trailing `added` of a PR that isn't open any more.
    """
    by_pr: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_pr.setdefault(row["pr_number"], []).append(row)

    intervals = []
    ignored = 0
    for number, events in by_pr.items():
        start = None
        for event in sorted(events, key=lambda e: e["event_at"]):  # stable: keeps API order on ties
            if event["event_type"] == "added":
                ignored += bool(start)
                start = event["event_at"]
            elif event["event_type"] == "removed" and start:
                intervals.append(_interval(number, event, start, event["event_at"], event["reason"]))
                start = None
        if start and events[-1]["pr_state"] == "OPEN":
            intervals.append(_interval(number, events[-1], start, None, "open"))
        else:
            ignored += bool(start)
    return intervals, ignored


def _interval(number: int, event: dict[str, Any], start: str, end: str | None, closed_by: str) -> dict[str, Any]:
    return {
        "pr_number": number,
        "pr_url": f"https://{event['host']}/{event['owner']}/{event['repo']}/pull/{number}",
        "base_branch": event["base_branch"],
        "start": start,
        "end": end,
        "closed_by": closed_by,
    }


def queue_size_series(intervals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the queue size per base branch after every change (`base_branch`, `event_at`, `queue_size`)."""
    changes: dict[str, list[tuple[str, int]]] = {}
    for interval in intervals:
        branch_changes = changes.setdefault(interval["base_branch"], [])
        branch_changes.append((interval["start"], 1))
        if interval["end"]:
            branch_changes.append((interval["end"], -1))

    series = []
    for branch, branch_changes in sorted(changes.items()):
        size = 0
        # removals first, so a re-queue within the same second doesn't show a spike
        for event_at, delta in sorted(branch_changes):
            size += delta
            series.append({"base_branch": branch, "event_at": event_at, "queue_size": size})
    return series


def summarize_series(series: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Per base branch: max queue size, time-weighted mean size and share of time with an empty queue."""
    by_branch: dict[str, list[dict[str, Any]]] = {}
    for point in series:
        by_branch.setdefault(point["base_branch"], []).append(point)

    summary = {}
    for branch, points in by_branch.items():
        total = weighted = empty = 0.0
        for current, following in pairwise(points):
            seconds = (_parse_time(following["event_at"]) - _parse_time(current["event_at"])).total_seconds()
            total += seconds
            weighted += seconds * current["queue_size"]
            empty += seconds if current["queue_size"] == 0 else 0
        summary[branch] = {
            "max": max(p["queue_size"] for p in points),
            "mean": weighted / total if total else 0.0,
            "empty_share": empty / total if total else 0.0,
        }
    return summary
