# ruff: noqa: ANN001, ANN003, ANN202, CPY001, D100, D103, PLR2004

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from click.testing import CliRunner

from cimon.__main__ import main
from cimon.github_api import QuotaLimitReachedError
from cimon.workflows import merge_queue

if TYPE_CHECKING:
    from pathlib import Path


def _event(pr: int, event_type: str, at: str, *, reason: str | None = None, state: str = "MERGED") -> dict[str, Any]:
    return {
        "host": "h",
        "owner": "o",
        "repo": "r",
        "pr_number": pr,
        "pr_state": state,
        "base_branch": "main",
        "event_type": event_type,
        "event_at": f"2026-11-01T{at}Z",
        "reason": reason,
    }


def _node(kind: str, node_id: str, at: str, **extra: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"__typename": kind, "id": node_id, "createdAt": f"2026-11-01T{at}Z", **extra}


def test_queue_intervals_pairs_events_and_ignores_stays_without_known_end() -> None:
    rows = [
        _event(1, "added", "10:00:00"),
        _event(1, "removed", "11:00:00", reason="failed_checks"),
        _event(1, "added", "12:00:00"),  # no `removed` before the next `added`: ignored
        _event(1, "added", "13:00:00"),
        _event(1, "removed", "14:00:00", reason="merged"),
        _event(2, "added", "10:00:00", state="OPEN"),  # still queued
        _event(3, "added", "10:00:00", state="CLOSED"),  # end unknown: ignored
    ]

    intervals, ignored = merge_queue.queue_intervals(rows)

    assert [(i["pr_number"], i["start"][11:19], i["closed_by"], i["end"] is None) for i in intervals] == [
        (1, "10:00:00", "failed_checks", False),
        (1, "13:00:00", "merged", False),
        (2, "10:00:00", "open", True),
    ]
    assert ignored == 2


def test_queue_size_series_applies_removals_first_on_equal_timestamps() -> None:
    intervals = [
        {"base_branch": "main", "start": "2026-11-01T10:00:00Z", "end": "2026-11-01T11:00:00Z"},
        {"base_branch": "main", "start": "2026-11-01T11:00:00Z", "end": None},  # re-queued at the same second
    ]

    sizes = [point["queue_size"] for point in merge_queue.queue_size_series(intervals)]

    assert sizes == [1, 0, 1]


def _pr(number: int, updated_at: str, nodes: list[dict[str, Any]], *, has_next: bool = False) -> dict[str, Any]:
    return {
        "number": number,
        "updatedAt": f"2026-11-{updated_at}Z",
        "state": "MERGED",
        "baseRefName": "main",
        "headRefName": "feature/x",
        "timelineItems": {"pageInfo": {"hasNextPage": has_next, "endCursor": "c1"}, "nodes": nodes},
    }


def _page(prs: list[dict[str, Any]], *, has_next: bool = False) -> dict[str, Any]:
    return {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": has_next, "endCursor": "p1"}, "nodes": prs}}}


def test_fetch_timelines_pages_follows_up_and_stops_at_from_date(mocker) -> None:
    session = mocker.Mock(graphql_rate_limit={"remaining": 1000})
    responses = [
        _page(
            [
                _pr(5, "03T10:00:00", [_node("MergedEvent", "a", "10:00:00")], has_next=True),
                _pr(6, "03T09:00:00", []),  # never queued: not yielded
            ],
            has_next=True,
        ),
        {
            "repository": {
                "p5": {
                    "timelineItems": {
                        "pageInfo": {"hasNextPage": False},
                        "nodes": [_node("MergedEvent", "b", "11:00:00")],
                    },
                },
            },
        },
        _page([_pr(7, "02T09:00:00", [_node("MergedEvent", "c", "10:00:00")]), _pr(8, "01T09:00:00", [])]),
    ]
    post = mocker.patch("cimon.workflows.merge_queue.graphql_post", side_effect=responses)

    result = list(merge_queue.fetch_timelines(session, "url", "o", "r", "2026-11-02T12:00:00Z"))

    assert [(number, [n["id"] for n in entry["nodes"]]) for number, entry in result] == [(5, ["a", "b"])]
    assert 'after: "c1"' in post.call_args_list[1].args[2]  # timeline follow-up of PR 5
    assert 'after: "p1"' in post.call_args_list[2].args[2]  # next page of PRs


def test_fetch_timelines_stops_at_quota_limit(mocker) -> None:
    session = mocker.Mock(graphql_rate_limit={"remaining": 10})
    post = mocker.patch("cimon.workflows.merge_queue.graphql_post")

    with pytest.raises(QuotaLimitReachedError):
        list(merge_queue.fetch_timelines(session, "url", "o", "r", None, quota_limit=10))

    post.assert_not_called()


def test_sync_replaces_cached_rows_and_writes_partial_result_on_quota_abort(mocker, tmp_path: Path) -> None:
    def cached_rows(number: int, event_id: str) -> list[dict[str, Any]]:
        entry = {
            "state": "OPEN",
            "head": "feature/x",
            "base": "main",
            "nodes": [_node("AddedToMergeQueueEvent", event_id, "10:00:00")],
        }
        return merge_queue.timeline_rows(number, entry, "o", "r", "h", "t")

    # cache from before the schema changed: columns in another order and without head_branch
    old_columns = [name for name in merge_queue.MERGE_QUEUE_SCHEMA.names[::-1] if name != "head_branch"]
    pq.write_table(
        pa.Table.from_pylist(
            cached_rows(1, "old1") + cached_rows(2, "old2"),
            schema=merge_queue.MERGE_QUEUE_SCHEMA,
        ).select(old_columns),
        tmp_path / merge_queue.MERGE_QUEUE_PARQUET_FILE_NAME,
    )

    def fetch(_session, _url, _owner, _repo, _from_date, **_kwargs):
        yield (
            2,
            {
                "state": "MERGED",
                "head": "feature/y",
                "base": "main",
                "nodes": [_node("MergedEvent", "new2", "11:00:00")],
            },
        )
        msg = "limit"
        raise QuotaLimitReachedError(msg)

    mocker.patch("cimon.workflows.merge_queue.fetch_timelines", side_effect=fetch)
    mocker.patch(
        "cimon.workflows.merge_queue.fetch_quota",
        return_value={"limit": 5000, "remaining": 4000},
    )

    with pytest.raises(QuotaLimitReachedError):
        merge_queue.sync_merge_queue(mocker.Mock(graphql_rate_limit=None), "h", "o", "r", tmp_path)

    written = pq.read_table(tmp_path / merge_queue.MERGE_QUEUE_PARQUET_FILE_NAME)
    assert written.schema.names == merge_queue.MERGE_QUEUE_SCHEMA.names
    cached = written.to_pylist()
    assert sorted((row["pr_number"], row["event_id"], row["head_branch"]) for row in cached) == [
        (1, "old1", None),
        (2, "new2", "feature/y"),
    ]


def test_quota_json_includes_graphql(mocker, monkeypatch: pytest.MonkeyPatch) -> None:
    # main() keeps logs off stdout in JSON mode by looking at sys.argv
    monkeypatch.setattr("sys.argv", ["cimon", "quota", "--json"])
    mocker.patch("cimon.__main__.resolve_token", return_value="t")
    mocker.patch("cimon.__main__.create_session")
    mocker.patch(
        "cimon.__main__.fetch_quota",
        side_effect=lambda _s, _u, resource="core": {"limit": 1 if resource == "core" else 2},
    )

    result = CliRunner().invoke(main, ["--log-file", "/dev/null", "quota", "--host", "h", "--json"])

    assert json.loads(result.output) == {"limit": 1, "graphql": {"limit": 2}}
