#!/usr/bin/env python3
"""Resolve a UTC-safe one-shot review timer and verify its next run."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


REVIEW_WAIT_MINUTES = (3, 3, 4, 5)
REVIEW_DELAY = timedelta(minutes=REVIEW_WAIT_MINUTES[0])
NEXT_RUN_TOLERANCE = timedelta(seconds=60)
WEEKDAY_CODES = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
MAX_CLEANUP_RETRIES = 1
CONTRACT_PATH = (
    Path(__file__).resolve().parents[1]
    / "references"
    / "review-timer-contract.json"
)
CLEANUP_REASON_TO_CASE_ID = {
    "out_of_tolerance": "next_run_out_of_tolerance",
    "unavailable": "next_run_unverifiable",
    "not_in_future": "next_run_out_of_tolerance",
}


@dataclass(frozen=True)
class NextRunDecision:
    decision: str
    reason: str
    verified_at_utc: datetime
    resolved_next_run_utc: datetime | None
    delta_seconds: float | None


@dataclass(frozen=True)
class CleanupSuccessorDecision:
    reason: str
    cleanup_succeeded: bool
    retry_count: int
    max_retries: int
    action: str
    retry_allowed: bool
    next_retry_count: int
    user_status: str


@dataclass(frozen=True)
class ReviewTimerResolution:
    user_timezone: str
    now_utc: datetime
    review_stage: int
    cycle_started_at_utc: datetime
    target_at_utc: datetime
    target_at_local: datetime
    rrule_fields: dict[str, int | str]
    next_run: NextRunDecision


def _require_aware(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return value


def load_timer_contract(contract_path: Path = CONTRACT_PATH) -> list[dict[str, Any]]:
    """Load the normative review timer state-machine contract JSON."""
    payload = json.loads(contract_path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("review timer contract must be a JSON array")
    return [entry for entry in payload if isinstance(entry, dict)]


def evaluate_cleanup_successor(
    *,
    reason: str,
    cleanup_succeeded: bool,
    retry_count: int = 0,
    contract: list[dict[str, Any]] | None = None,
) -> CleanupSuccessorDecision:
    """Resolve the unique bounded successor after a cleanup_pending outcome."""
    if reason not in CLEANUP_REASON_TO_CASE_ID:
        raise ValueError(
            f"reason must be one of {sorted(CLEANUP_REASON_TO_CASE_ID)}, got {reason!r}"
        )
    if type(retry_count) is not int or retry_count < 0:
        raise ValueError(f"retry_count must be a non-negative integer, got {retry_count!r}")

    cases = load_timer_contract() if contract is None else contract
    case_id = CLEANUP_REASON_TO_CASE_ID[reason]
    matched = next((item for item in cases if item.get("id") == case_id), None)
    if matched is None or matched.get("outcome") != "cleanup_pending":
        raise ValueError(f"review timer contract is missing cleanup_pending case {case_id!r}")

    max_retries = matched.get("max_retries")
    if type(max_retries) is not int or not 0 <= max_retries <= MAX_CLEANUP_RETRIES:
        raise ValueError(
            f"contract max_retries for {case_id!r} must be an integer in [0, {MAX_CLEANUP_RETRIES}], "
            f"got {max_retries!r}"
        )
    if matched.get("successor_on_cleanup_ok") != "retry_create_once_then_stop_pending":
        raise ValueError(
            f"contract successor_on_cleanup_ok for {case_id!r} must specify single bounded retry"
        )
    if matched.get("successor_on_cleanup_fail") != "stop_pending":
        raise ValueError(
            f"contract successor_on_cleanup_fail for {case_id!r} must be 'stop_pending'"
        )

    if not cleanup_succeeded:
        return CleanupSuccessorDecision(
            reason=reason,
            cleanup_succeeded=False,
            retry_count=retry_count,
            max_retries=max_retries,
            action="stop_pending",
            retry_allowed=False,
            next_retry_count=retry_count,
            user_status=f"AI review pending ({reason}; cleanup failed, timer paused)",
        )

    if retry_count < max_retries:
        return CleanupSuccessorDecision(
            reason=reason,
            cleanup_succeeded=True,
            retry_count=retry_count,
            max_retries=max_retries,
            action="retry_create_once",
            retry_allowed=True,
            next_retry_count=retry_count + 1,
            user_status=f"Retry timer creation once ({reason})",
        )

    return CleanupSuccessorDecision(
        reason=reason,
        cleanup_succeeded=True,
        retry_count=retry_count,
        max_retries=max_retries,
        action="stop_pending",
        retry_allowed=False,
        next_retry_count=retry_count,
        user_status=f"AI review pending ({reason}; retry cap reached)",
    )


def select_next_stage(
    *,
    now: datetime,
    user_timezone: str,
    cycle_started_at: datetime,
) -> int | None:
    """Return the next unexpired wait stage (1..4) or None if the 15-min cycle is exhausted."""
    zone = ZoneInfo(user_timezone)
    now_utc = _require_aware(now, "now").astimezone(zone).astimezone(timezone.utc)
    cycle_start_utc = _require_aware(
        cycle_started_at, "cycle_started_at"
    ).astimezone(timezone.utc)
    if cycle_start_utc > now_utc:
        raise ValueError("cycle_started_at cannot be in the future")

    for stage in range(1, len(REVIEW_WAIT_MINUTES) + 1):
        deadline_utc = cycle_start_utc + timedelta(minutes=sum(REVIEW_WAIT_MINUTES[:stage]))
        if deadline_utc > now_utc:
            return stage
    return None


def compute_target_at_utc(
    *,
    now: datetime,
    user_timezone: str,
    review_stage: int = 1,
    cycle_started_at: datetime | None = None,
) -> datetime:
    zone = ZoneInfo(user_timezone)
    now_in_user_timezone = _require_aware(now, "now").astimezone(zone)
    if type(review_stage) is not int or not 1 <= review_stage <= len(REVIEW_WAIT_MINUTES):
        raise ValueError("review_stage must be between 1 and 4; do not restart an exhausted cycle")
    if cycle_started_at is None:
        if review_stage != 1:
            raise ValueError("cycle_started_at is required after the first stage")
        cycle_start_utc = now_in_user_timezone.astimezone(timezone.utc)
    else:
        cycle_start_utc = _require_aware(
            cycle_started_at, "cycle_started_at"
        ).astimezone(timezone.utc)
        if cycle_start_utc > now_in_user_timezone.astimezone(timezone.utc):
            raise ValueError("cycle_started_at cannot be in the future")
    return cycle_start_utc + timedelta(minutes=sum(REVIEW_WAIT_MINUTES[:review_stage]))


def derive_utc_rrule_fields(target_at_utc: datetime) -> dict[str, int | str]:
    target = _require_aware(
        target_at_utc,
        "target_at_utc",
    ).astimezone(timezone.utc)
    return {
        "BYHOUR": target.hour,
        "BYMINUTE": target.minute,
        "BYSECOND": target.second,
        "BYDAY": WEEKDAY_CODES[target.weekday()],
    }


def verify_resolved_next_run(
    *,
    target_at_utc: datetime,
    resolved_next_run: datetime | None,
    verification_time: datetime | None = None,
) -> NextRunDecision:
    verified_at_utc = (
        datetime.now(timezone.utc)
        if verification_time is None
        else _require_aware(
            verification_time,
            "verification_time",
        ).astimezone(timezone.utc)
    )
    target = _require_aware(
        target_at_utc,
        "target_at_utc",
    ).astimezone(timezone.utc)

    if resolved_next_run is None:
        return NextRunDecision(
            decision="cleanup",
            reason="unavailable",
            verified_at_utc=verified_at_utc,
            resolved_next_run_utc=None,
            delta_seconds=None,
        )

    resolved = _require_aware(
        resolved_next_run,
        "resolved_next_run",
    ).astimezone(timezone.utc)
    delta_seconds = abs((resolved - target).total_seconds())
    if resolved <= verified_at_utc:
        return NextRunDecision(
            decision="cleanup",
            reason="not_in_future",
            verified_at_utc=verified_at_utc,
            resolved_next_run_utc=resolved,
            delta_seconds=delta_seconds,
        )
    if delta_seconds > NEXT_RUN_TOLERANCE.total_seconds():
        return NextRunDecision(
            decision="cleanup",
            reason="out_of_tolerance",
            verified_at_utc=verified_at_utc,
            resolved_next_run_utc=resolved,
            delta_seconds=delta_seconds,
        )
    return NextRunDecision(
        decision="accept",
        reason="within_tolerance",
        verified_at_utc=verified_at_utc,
        resolved_next_run_utc=resolved,
        delta_seconds=delta_seconds,
    )


def resolve_review_timer(
    *,
    now: datetime,
    user_timezone: str,
    resolved_next_run: datetime | None = None,
    verification_time: datetime | None = None,
    review_stage: int = 1,
    cycle_started_at: datetime | None = None,
) -> ReviewTimerResolution:
    zone = ZoneInfo(user_timezone)
    now_utc = _require_aware(now, "now").astimezone(zone).astimezone(timezone.utc)
    target_at_utc = compute_target_at_utc(
        now=now,
        user_timezone=user_timezone,
        review_stage=review_stage,
        cycle_started_at=cycle_started_at,
    )
    if target_at_utc <= now_utc:
        raise ValueError("review stage deadline has elapsed; refresh once and skip elapsed stages")
    return ReviewTimerResolution(
        user_timezone=user_timezone,
        now_utc=now_utc,
        review_stage=review_stage,
        cycle_started_at_utc=(
            _require_aware(cycle_started_at, "cycle_started_at").astimezone(timezone.utc)
            if cycle_started_at is not None else now_utc
        ),
        target_at_utc=target_at_utc,
        target_at_local=target_at_utc.astimezone(zone),
        rrule_fields=derive_utc_rrule_fields(target_at_utc),
        next_run=verify_resolved_next_run(
            target_at_utc=target_at_utc,
            resolved_next_run=resolved_next_run,
            verification_time=verification_time,
        ),
    )


def _parse_datetime(value: str, name: str) -> datetime:
    normalized = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"{name} must be an ISO 8601 datetime") from exc
    return _require_aware(parsed, name)


def _to_payload(
    resolution: ReviewTimerResolution,
    *,
    cleanup_successor: CleanupSuccessorDecision | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "user_timezone": resolution.user_timezone,
        "now_utc": resolution.now_utc.isoformat(),
        "review_stage": resolution.review_stage,
        "cycle_started_at_utc": resolution.cycle_started_at_utc.isoformat(),
        "target_at_utc": resolution.target_at_utc.isoformat(),
        "target_at_local": resolution.target_at_local.isoformat(),
        "rrule_fields": resolution.rrule_fields,
        "next_run": {
            "decision": resolution.next_run.decision,
            "reason": resolution.next_run.reason,
            "verified_at_utc": resolution.next_run.verified_at_utc.isoformat(),
            "resolved_next_run_utc": (
                resolution.next_run.resolved_next_run_utc.isoformat()
                if resolution.next_run.resolved_next_run_utc is not None
                else None
            ),
            "delta_seconds": resolution.next_run.delta_seconds,
        },
    }
    if cleanup_successor is not None:
        payload["cleanup_successor"] = {
            "reason": cleanup_successor.reason,
            "cleanup_succeeded": cleanup_successor.cleanup_succeeded,
            "retry_count": cleanup_successor.retry_count,
            "max_retries": cleanup_successor.max_retries,
            "action": cleanup_successor.action,
            "retry_allowed": cleanup_successor.retry_allowed,
            "next_retry_count": cleanup_successor.next_retry_count,
            "user_status": cleanup_successor.user_status,
        }
    return payload


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timezone", required=True, dest="user_timezone")
    parser.add_argument("--stage", type=int, choices=range(1, 5), default=1, dest="review_stage")
    parser.add_argument(
        "--auto-stage",
        action="store_true",
        help="Automatically select the next unexpired wait stage or report exhausted cycle",
    )
    parser.add_argument(
        "--cycle-start",
        help="Timezone-aware ISO 8601 cycle start; required for stages 2 through 4",
    )
    parser.add_argument(
        "--now",
        help="Timezone-aware ISO 8601 current time; defaults to the current user-zone time",
    )
    parser.add_argument(
        "--resolved-next-run",
        help="Timezone-aware ISO 8601 resolved next run; omit when unavailable",
    )
    parser.add_argument(
        "--verification-time",
        help="Timezone-aware ISO 8601 verification time; defaults to the current UTC time",
    )
    parser.add_argument(
        "--cleanup-result",
        choices=("ok", "failed"),
        help="Cleanup outcome after a 'cleanup' decision to resolve the bounded successor",
    )
    parser.add_argument(
        "--retry-count",
        type=int,
        default=0,
        help="Number of timer-creation retries already attempted in this stage (default: 0)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        zone = ZoneInfo(args.user_timezone)
        now = (
            _parse_datetime(args.now, "now")
            if args.now
            else datetime.now(zone)
        )
        cycle_started_at = (
            _parse_datetime(args.cycle_start, "cycle_started_at")
            if args.cycle_start
            else None
        )
        review_stage = args.review_stage
        if args.auto_stage:
            effective_start = cycle_started_at if cycle_started_at is not None else now
            selected_stage = select_next_stage(
                now=now,
                user_timezone=args.user_timezone,
                cycle_started_at=effective_start,
            )
            if selected_stage is None:
                now_utc = _require_aware(now, "now").astimezone(zone).astimezone(timezone.utc)
                start_utc = _require_aware(
                    effective_start, "cycle_started_at"
                ).astimezone(timezone.utc)
                print(
                    json.dumps(
                        {
                            "user_timezone": args.user_timezone,
                            "now_utc": now_utc.isoformat(),
                            "cycle_started_at_utc": start_utc.isoformat(),
                            "exhausted": True,
                            "recommended_action": "stop_pending",
                            "user_status": "AI review pending (wait sequence exhausted at 15 minutes)",
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
                return 0
            review_stage = selected_stage

        resolved_next_run = (
            _parse_datetime(args.resolved_next_run, "resolved_next_run")
            if args.resolved_next_run
            else None
        )
        verification_time = (
            _parse_datetime(args.verification_time, "verification_time")
            if args.verification_time
            else None
        )
        resolution = resolve_review_timer(
            now=now,
            user_timezone=args.user_timezone,
            resolved_next_run=resolved_next_run,
            verification_time=verification_time,
            review_stage=review_stage,
            cycle_started_at=cycle_started_at,
        )
        cleanup_successor: CleanupSuccessorDecision | None = None
        if args.cleanup_result is not None and resolution.next_run.decision == "cleanup":
            cleanup_successor = evaluate_cleanup_successor(
                reason=resolution.next_run.reason,
                cleanup_succeeded=(args.cleanup_result == "ok"),
                retry_count=args.retry_count,
            )
    except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
        print(f"invalid review timer input: {exc}", file=sys.stderr)
        return 2

    print(
        json.dumps(
            _to_payload(resolution, cleanup_successor=cleanup_successor),
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
