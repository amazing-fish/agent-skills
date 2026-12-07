import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import unittest
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = (
    ROOT
    / "skills"
    / "execute-github-issue-pr-workflow"
    / "scripts"
    / "resolve_review_timer.py"
)
CONTRACT_PATH = (
    ROOT
    / "skills"
    / "execute-github-issue-pr-workflow"
    / "references"
    / "review-timer-contract.json"
)
SCHEDULED_SURFACES = {
    "relative_one_shot",
    "heartbeat_rrule_only",
    "dtstart_or_count_rejected",
}
UNSCHEDULED_SURFACES = {
    "heartbeat_rrule_rejected",
    "created_timer",
}
EXPECTED_SCHEDULE_BY_CASE = {
    "native_relative_one_shot": (
        "relative_one_shot",
        "cycle_start_plus_stage_offset",
    ),
    "rrule_only_heartbeat": (
        "heartbeat_rrule_only",
        "target_at_utc",
    ),
    "relative_schedule_rejected": (
        "dtstart_or_count_rejected",
        "target_at_utc",
    ),
    "utc_heartbeat_rejected": (
        "heartbeat_rrule_rejected",
        "none",
    ),
    "next_run_out_of_tolerance": (
        "created_timer",
        "none",
    ),
    "next_run_unverifiable": (
        "created_timer",
        "none",
    ),
}


def _load_resolver():
    spec = importlib.util.spec_from_file_location(
        "execute_github_issue_pr_workflow_review_timer",
        SCRIPT_PATH,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load resolve_review_timer.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


resolver = _load_resolver()


def _scheduled_at_from_contract_basis(schedule_basis, resolution):
    if schedule_basis == "cycle_start_plus_stage_offset":
        return resolution.cycle_started_at_utc + timedelta(
            minutes=sum(resolver.REVIEW_WAIT_MINUTES[:resolution.review_stage])
        )
    if schedule_basis == "target_at_utc":
        return resolution.target_at_utc
    if schedule_basis == "local_wall_time":
        return resolution.target_at_local.replace(tzinfo=timezone.utc)
    if schedule_basis == "none":
        return None
    raise ValueError(f"Unknown schedule_basis: {schedule_basis}")


class ReviewTimerResolverTests(unittest.TestCase):
    def setUp(self):
        self.started_at = datetime(
            2026,
            7,
            27,
            1,
            32,
            30,
            tzinfo=ZoneInfo("Asia/Shanghai"),
        )
        self.now_utc = self.started_at.astimezone(timezone.utc)
        self.target_at_utc = self.now_utc + timedelta(minutes=3)

    def test_resolves_target_and_rrule_fields_from_real_zoneinfo(self):
        resolution = resolver.resolve_review_timer(
            now=self.started_at,
            user_timezone="Asia/Shanghai",
            resolved_next_run=self.target_at_utc,
            verification_time=self.now_utc,
        )

        self.assertEqual(
            datetime.fromisoformat("2026-07-26T17:35:30+00:00"),
            resolution.target_at_utc,
        )
        self.assertEqual(
            {
                "BYHOUR": 17,
                "BYMINUTE": 35,
                "BYSECOND": 30,
                "BYDAY": "SU",
            },
            resolution.rrule_fields,
        )
        self.assertEqual("Asia/Shanghai", resolution.target_at_local.tzinfo.key)
        self.assertEqual("accept", resolution.next_run.decision)

    def test_accepts_only_future_runs_within_inclusive_tolerance(self):
        for offset_seconds in (-60, 0, 60):
            with self.subTest(offset_seconds=offset_seconds):
                decision = resolver.verify_resolved_next_run(
                    target_at_utc=self.target_at_utc,
                    resolved_next_run=(
                        self.target_at_utc
                        + timedelta(seconds=offset_seconds)
                    ),
                    verification_time=self.now_utc,
                )
                self.assertEqual("accept", decision.decision)

        for resolved_next_run, reason in (
            (self.now_utc, "not_in_future"),
            (
                self.target_at_utc + timedelta(seconds=60, microseconds=1),
                "out_of_tolerance",
            ),
            (None, "unavailable"),
        ):
            with self.subTest(reason=reason):
                decision = resolver.verify_resolved_next_run(
                    target_at_utc=self.target_at_utc,
                    resolved_next_run=resolved_next_run,
                    verification_time=self.now_utc,
                )
                self.assertEqual("cleanup", decision.decision)
                self.assertEqual(reason, decision.reason)

    def test_compares_future_run_to_verification_time(self):
        decision = resolver.verify_resolved_next_run(
            target_at_utc=self.target_at_utc,
            resolved_next_run=self.target_at_utc,
            verification_time=self.target_at_utc + timedelta(seconds=1),
        )

        self.assertEqual("cleanup", decision.decision)
        self.assertEqual("not_in_future", decision.reason)

    def test_contract_cases_drive_next_run_decisions(self):
        cases = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
        resolved_by_evidence = {
            "resolved_next_run": self.target_at_utc,
            "resolved_or_persisted_first_occurrence": self.target_at_utc,
            "out_of_tolerance": self.target_at_utc + timedelta(seconds=61),
            "unavailable": None,
        }
        expected_by_outcome = {
            "create_and_verify": "accept",
            "cleanup_pending": "cleanup",
        }

        tested_case_ids = []
        for case in cases:
            if case["evidence"] not in resolved_by_evidence:
                continue
            self.assertIn(case["outcome"], expected_by_outcome)
            decision = resolver.verify_resolved_next_run(
                target_at_utc=self.target_at_utc,
                resolved_next_run=resolved_by_evidence[case["evidence"]],
                verification_time=self.now_utc,
            )
            self.assertEqual(
                expected_by_outcome[case["outcome"]],
                decision.decision,
                case["id"],
            )
            tested_case_ids.append(case["id"])

        self.assertEqual(4, len(tested_case_ids))

    def test_contract_schedule_basis_and_surface_match_resolver_behavior(self):
        cases = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
        resolution = resolver.resolve_review_timer(
            now=self.started_at,
            user_timezone="Asia/Shanghai",
            resolved_next_run=self.target_at_utc,
            verification_time=self.now_utc,
        )
        controlled_surfaces = SCHEDULED_SURFACES | UNSCHEDULED_SURFACES
        self.assertEqual(
            controlled_surfaces,
            {case["surface"] for case in cases},
        )
        self.assertEqual(
            set(EXPECTED_SCHEDULE_BY_CASE),
            {case["id"] for case in cases},
        )

        for case in cases:
            with self.subTest(case_id=case["id"]):
                self.assertEqual(
                    EXPECTED_SCHEDULE_BY_CASE[case["id"]],
                    (case["surface"], case["schedule_basis"]),
                )
                self.assertIn(case["surface"], controlled_surfaces)
                scheduled_at = _scheduled_at_from_contract_basis(
                    case["schedule_basis"],
                    resolution,
                )
                if case["surface"] in SCHEDULED_SURFACES:
                    self.assertEqual(
                        resolution.target_at_utc,
                        scheduled_at,
                        case["id"],
                    )
                    if case["surface"] != "relative_one_shot":
                        self.assertEqual(
                            resolution.rrule_fields,
                            resolver.derive_utc_rrule_fields(scheduled_at),
                            case["id"],
                        )
                else:
                    self.assertIsNone(scheduled_at, case["id"])

    def test_london_winter_and_summer_resolve_the_same_local_delay(self):
        cases = (
            (
                "winter",
                datetime(
                    2026,
                    1,
                    15,
                    12,
                    0,
                    tzinfo=ZoneInfo("Europe/London"),
                ),
                datetime.fromisoformat("2026-01-15T12:03:00+00:00"),
                12,
            ),
            (
                "summer",
                datetime(
                    2026,
                    7,
                    15,
                    12,
                    0,
                    tzinfo=ZoneInfo("Europe/London"),
                ),
                datetime.fromisoformat("2026-07-15T11:03:00+00:00"),
                11,
            ),
        )

        observed_offsets = []
        for season, started_at, expected_target_at_utc, expected_byhour in cases:
            with self.subTest(season=season):
                now_utc = started_at.astimezone(timezone.utc)
                resolution = resolver.resolve_review_timer(
                    now=started_at,
                    user_timezone="Europe/London",
                    resolved_next_run=expected_target_at_utc
                    + resolver.NEXT_RUN_TOLERANCE,
                    verification_time=now_utc,
                )
                self.assertEqual(
                    expected_target_at_utc,
                    resolution.target_at_utc,
                )
                self.assertEqual(
                    started_at + resolver.REVIEW_DELAY,
                    resolution.target_at_local,
                )
                self.assertEqual(
                    expected_byhour,
                    resolution.rrule_fields["BYHOUR"],
                )
                self.assertEqual(60, resolution.next_run.delta_seconds)
                self.assertEqual("accept", resolution.next_run.decision)
                observed_offsets.append(resolution.target_at_local.utcoffset())

        self.assertEqual(
            [timedelta(0), timedelta(hours=1)],
            observed_offsets,
        )

    def test_crosses_london_fall_back_on_the_absolute_timeline(self):
        started_at = datetime(
            2026,
            10,
            25,
            0,
            58,
            tzinfo=timezone.utc,
        ).astimezone(ZoneInfo("Europe/London"))
        expected_target_at_utc = datetime(
            2026,
            10,
            25,
            1,
            1,
            tzinfo=timezone.utc,
        )

        resolution = resolver.resolve_review_timer(
            now=started_at,
            user_timezone="Europe/London",
            resolved_next_run=expected_target_at_utc,
            verification_time=started_at.astimezone(timezone.utc),
        )

        self.assertEqual(timedelta(hours=1), started_at.utcoffset())
        self.assertEqual(expected_target_at_utc, resolution.target_at_utc)
        self.assertEqual(
            timedelta(minutes=3),
            resolution.target_at_utc - started_at.astimezone(timezone.utc),
        )
        self.assertEqual(timedelta(0), resolution.target_at_local.utcoffset())
        self.assertEqual(1, resolution.target_at_local.fold)
        self.assertEqual(
            {
                "BYHOUR": 1,
                "BYMINUTE": 1,
                "BYSECOND": 0,
                "BYDAY": "SU",
            },
            resolution.rrule_fields,
        )
        self.assertEqual("accept", resolution.next_run.decision)

    def test_cli_emits_machine_readable_zoneinfo_resolution(self):
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--timezone",
                "Asia/Shanghai",
                "--now",
                self.started_at.isoformat(),
                "--resolved-next-run",
                self.target_at_utc.isoformat(),
                "--verification-time",
                self.now_utc.isoformat(),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(0, completed.returncode, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(
            "2026-07-26T17:35:30+00:00",
            payload["target_at_utc"],
        )
        self.assertEqual("SU", payload["rrule_fields"]["BYDAY"])
        self.assertEqual("accept", payload["next_run"]["decision"])
        self.assertEqual(
            self.now_utc.isoformat(),
            payload["next_run"]["verified_at_utc"],
        )

    def test_rejects_naive_datetimes(self):
        with self.assertRaisesRegex(ValueError, "now must include a timezone"):
            resolver.compute_target_at_utc(
                now=datetime(2026, 7, 27, 1, 32, 30),
                user_timezone="Asia/Shanghai",
            )

    def test_all_stages_keep_the_original_cycle_start(self):
        for stage, now_minutes, deadline_minutes in (
            (1, 0, 3), (2, 3.5, 6), (3, 6.5, 10), (4, 10.5, 15),
        ):
            with self.subTest(stage=stage):
                now = self.now_utc + timedelta(minutes=now_minutes)
                target = self.now_utc + timedelta(minutes=deadline_minutes)
                resolution = resolver.resolve_review_timer(
                    now=now,
                    user_timezone="Asia/Shanghai",
                    review_stage=stage,
                    cycle_started_at=self.started_at,
                    resolved_next_run=target,
                    verification_time=now,
                )
                self.assertEqual(target, resolution.target_at_utc)
                self.assertEqual(self.now_utc, resolution.cycle_started_at_utc)
                self.assertEqual(stage, resolution.review_stage)
                self.assertEqual("accept", resolution.next_run.decision)

    def test_resume_cannot_reschedule_expired_stages(self):
        resumed_at = self.now_utc + timedelta(minutes=6, seconds=30)
        for stage in (1, 2):
            with self.subTest(stage=stage):
                with self.assertRaisesRegex(ValueError, "deadline has elapsed"):
                    resolver.resolve_review_timer(
                        now=resumed_at,
                        user_timezone="Asia/Shanghai",
                        review_stage=stage,
                        cycle_started_at=self.started_at,
                    )
        resolution = resolver.resolve_review_timer(
            now=resumed_at,
            user_timezone="Asia/Shanghai",
            review_stage=3,
            cycle_started_at=self.started_at,
        )
        self.assertEqual(
            self.now_utc + timedelta(minutes=10), resolution.target_at_utc
        )
        with self.assertRaisesRegex(ValueError, "deadline has elapsed"):
            resolver.resolve_review_timer(
                now=self.now_utc + timedelta(minutes=15),
                user_timezone="Asia/Shanghai",
                review_stage=4,
                cycle_started_at=self.started_at,
            )

    def test_invalid_stage_or_missing_cycle_does_not_restart_waiting(self):
        for stage in (0, 5, True, 1.5):
            with self.subTest(stage=stage):
                with self.assertRaisesRegex(ValueError, "review_stage must be"):
                    resolver.compute_target_at_utc(
                        now=self.started_at,
                        user_timezone="Asia/Shanghai",
                        review_stage=stage,
                    )
        with self.assertRaisesRegex(ValueError, "cycle_started_at is required"):
            resolver.compute_target_at_utc(
                now=self.started_at,
                user_timezone="Asia/Shanghai",
                review_stage=2,
            )
        with self.assertRaisesRegex(ValueError, "cannot be in the future"):
            resolver.compute_target_at_utc(
                now=self.started_at,
                user_timezone="Asia/Shanghai",
                cycle_started_at=self.started_at + timedelta(seconds=1),
            )

    def test_cli_preserves_cycle_and_stage_after_resume(self):
        now = self.now_utc + timedelta(minutes=11)
        target = self.now_utc + timedelta(minutes=15)
        completed = subprocess.run(
            [
                sys.executable, str(SCRIPT_PATH),
                "--timezone", "Asia/Shanghai",
                "--now", now.isoformat(),
                "--stage", "4",
                "--cycle-start", self.started_at.isoformat(),
                "--resolved-next-run", target.isoformat(),
                "--verification-time", now.isoformat(),
            ],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(4, payload["review_stage"])
        self.assertEqual(self.now_utc.isoformat(), payload["cycle_started_at_utc"])
        self.assertEqual(target.isoformat(), payload["target_at_utc"])
        self.assertEqual("accept", payload["next_run"]["decision"])

    def test_auto_stage_skips_elapsed_stages_and_stops_when_exhausted(self):
        self.assertEqual(
            1,
            resolver.select_next_stage(
                now=self.now_utc + timedelta(minutes=2),
                user_timezone="Asia/Shanghai",
                cycle_started_at=self.started_at,
            ),
        )
        self.assertEqual(
            3,
            resolver.select_next_stage(
                now=self.now_utc + timedelta(minutes=7),
                user_timezone="Asia/Shanghai",
                cycle_started_at=self.started_at,
            ),
        )
        self.assertIsNone(
            resolver.select_next_stage(
                now=self.now_utc + timedelta(minutes=15),
                user_timezone="Asia/Shanghai",
                cycle_started_at=self.started_at,
            )
        )

        completed_stage3 = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--timezone",
                "Asia/Shanghai",
                "--auto-stage",
                "--cycle-start",
                self.now_utc.isoformat(),
                "--now",
                (self.now_utc + timedelta(minutes=7)).isoformat(),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, completed_stage3.returncode, completed_stage3.stderr)
        payload3 = json.loads(completed_stage3.stdout)
        self.assertEqual(3, payload3["review_stage"])

        completed_exhausted = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--timezone",
                "Asia/Shanghai",
                "--auto-stage",
                "--cycle-start",
                self.now_utc.isoformat(),
                "--now",
                (self.now_utc + timedelta(minutes=16)).isoformat(),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, completed_exhausted.returncode, completed_exhausted.stderr)
        exhausted_payload = json.loads(completed_exhausted.stdout)
        self.assertTrue(exhausted_payload["exhausted"])
        self.assertEqual("stop_pending", exhausted_payload["recommended_action"])

    def test_cleanup_pending_successor_enforces_single_retry_and_distinct_reasons(self):
        for reason in ("out_of_tolerance", "unavailable"):
            with self.subTest(reason=reason):
                retry_once = resolver.evaluate_cleanup_successor(
                    reason=reason,
                    cleanup_succeeded=True,
                    retry_count=0,
                )
                self.assertEqual("retry_create_once", retry_once.action)
                self.assertTrue(retry_once.retry_allowed)
                self.assertEqual(1, retry_once.next_retry_count)
                self.assertIn(reason, retry_once.user_status)

                cap_reached = resolver.evaluate_cleanup_successor(
                    reason=reason,
                    cleanup_succeeded=True,
                    retry_count=1,
                )
                self.assertEqual("stop_pending", cap_reached.action)
                self.assertFalse(cap_reached.retry_allowed)
                self.assertIn(reason, cap_reached.user_status)

                cleanup_failed = resolver.evaluate_cleanup_successor(
                    reason=reason,
                    cleanup_succeeded=False,
                    retry_count=0,
                )
                self.assertEqual("stop_pending", cleanup_failed.action)
                self.assertFalse(cleanup_failed.retry_allowed)
                self.assertIn(reason, cleanup_failed.user_status)
                self.assertIn("cleanup failed", cleanup_failed.user_status)

        cli_cleanup = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--timezone",
                "Asia/Shanghai",
                "--now",
                self.started_at.isoformat(),
                "--cleanup-result",
                "ok",
                "--retry-count",
                "0",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, cli_cleanup.returncode, cli_cleanup.stderr)
        cli_payload = json.loads(cli_cleanup.stdout)
        self.assertEqual("cleanup", cli_payload["next_run"]["decision"])
        self.assertEqual("retry_create_once", cli_payload["cleanup_successor"]["action"])
        self.assertEqual("unavailable", cli_payload["cleanup_successor"]["reason"])

    def test_contract_mutation_removing_retry_cap_or_stop_pending_fails(self):
        base_contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))

        # Mutation 1: remove max_retries
        mutated_missing_cap = json.loads(json.dumps(base_contract))
        for case in mutated_missing_cap:
            if case["id"] == "next_run_out_of_tolerance":
                del case["max_retries"]
        with self.assertRaisesRegex(ValueError, "max_retries"):
            resolver.evaluate_cleanup_successor(
                reason="out_of_tolerance",
                cleanup_succeeded=True,
                retry_count=0,
                contract=mutated_missing_cap,
            )

        # Mutation 2: raise max_retries above bounded cap (1)
        mutated_raised_cap = json.loads(json.dumps(base_contract))
        for case in mutated_raised_cap:
            if case["id"] == "next_run_unverifiable":
                case["max_retries"] = 2
        with self.assertRaisesRegex(ValueError, "max_retries"):
            resolver.evaluate_cleanup_successor(
                reason="unavailable",
                cleanup_succeeded=True,
                retry_count=0,
                contract=mutated_raised_cap,
            )

        # Mutation 3: remove stop_pending successor on cleanup failure
        mutated_missing_stop = json.loads(json.dumps(base_contract))
        for case in mutated_missing_stop:
            if case["id"] == "next_run_out_of_tolerance":
                case["successor_on_cleanup_fail"] = "retry_forever"
        with self.assertRaisesRegex(ValueError, "stop_pending"):
            resolver.evaluate_cleanup_successor(
                reason="out_of_tolerance",
                cleanup_succeeded=False,
                retry_count=0,
                contract=mutated_missing_stop,
            )


if __name__ == "__main__":
    unittest.main()
