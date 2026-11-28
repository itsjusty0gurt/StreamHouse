from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import Mock, patch

from products.hub.automation.variable_providers import AdsVariableProvider
from products.hub.automation.variable_registry import VariableRegistry
from products.hub.twitch.ads import AdsService, AdWriteRejected
from products.hub.twitch.auth import TwitchToken
from products.hub.twitch.service import TwitchService


class FakeTwitchAdsClient:
    def __init__(self) -> None:
        self.commercial_calls: list[int] = []
        self.snooze_result: dict[str, object] = {}
        self.snooze_error: Exception | None = None

    def run_commercial(self, length: int, *, expected_broadcaster_id: str) -> dict:
        self.commercial_calls.append(length)
        return {"length": length, "retry_after": 45, "message": "Started"}

    def snooze_next_ad(self, *, expected_broadcaster_id: str) -> dict:
        if self.snooze_error is not None:
            raise self.snooze_error
        return dict(self.snooze_result)


class AdsServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 8, 22, 18, 0, tzinfo=timezone.utc)
        self.client = FakeTwitchAdsClient()
        self.service = AdsService(self.client)
        self.service.set_channel_live(True)

    def schedule(self, *, seconds: int = 600) -> dict[str, object]:
        return {
            "next_ad_at": (self.now + timedelta(seconds=seconds)).isoformat(),
            "last_ad_at": (self.now - timedelta(minutes=20)).isoformat(),
            "duration": 90,
            "preroll_free_time": 120,
            "snooze_count": 2,
            "snooze_refresh_at": (self.now + timedelta(minutes=15)).isoformat(),
        }

    def test_schedule_parses_countdowns_and_global_values(self) -> None:
        self.service.apply_schedule(self.schedule(), now=self.now)

        values = self.service.state.values(self.now)

        self.assertEqual(values["next_in"], 600)
        self.assertEqual(values["next_duration"], 90)
        self.assertEqual(values["preroll_free_time"], 120)
        self.assertEqual(values["snooze_count"], 2)
        self.assertFalse(values["in_progress"])

    def test_live_helix_unix_timestamps_drive_countdowns_not_cooldown(self) -> None:
        source = self.schedule(seconds=301)
        source["last_ad_at"] = (self.now - timedelta(minutes=2)).isoformat()
        for encode in (int, str):
            with self.subTest(encoding=encode):
                schedule = dict(source)
                for name in ("next_ad_at", "last_ad_at", "snooze_refresh_at"):
                    schedule[name] = encode(int(datetime.fromisoformat(schedule[name]).timestamp()))
                self.service.apply_schedule(schedule, now=self.now)
                values = self.service.state.values(self.now)
                self.assertEqual(values["next_in"], 301)
                self.assertEqual(values["snooze_refresh_in"], 900)
                self.assertIsNone(values["manual_retry_after"])
        events = self.service.tick(self.now + timedelta(seconds=1))
        self.assertEqual([event.event_type for event in events], ["ads.warning.5_minutes"])

    def test_unix_snooze_response_reschedules_warning(self) -> None:
        self.service.apply_schedule(self.schedule(seconds=301), now=self.now)
        self.service.tick(self.now + timedelta(seconds=1))
        self.client.snooze_result = {
            "next_ad_at": int((self.now + timedelta(seconds=601)).timestamp()),
            "snooze_refresh_at": int((self.now + timedelta(minutes=30)).timestamp()),
            "snooze_count": 1,
        }
        self.service.snooze(now=self.now + timedelta(seconds=2))
        self.assertEqual(self.service.state.values(self.now)["next_in"], 601)
        events = self.service.tick(self.now + timedelta(seconds=301))
        self.assertEqual([event.event_type for event in events], ["ads.warning.5_minutes"])

    def test_missing_and_invalid_ad_times_are_unavailable_not_epoch_dates(self) -> None:
        for value in (0, "0", -1, "-1", None, "", "invalid", 10**30, True):
            with self.subTest(value=value):
                self.service.apply_schedule({
                    "next_ad_at": value,
                    "last_ad_at": value,
                    "snooze_refresh_at": value,
                    "snooze_count": 1,
                }, now=self.now)
                self.assertIsNone(self.service.state.next_at)
                self.assertIsNone(self.service.state.last_at)
                self.assertIsNone(self.service.state.snooze_refresh_at)

    def test_warnings_fire_once_and_reset_for_a_snoozed_schedule(self) -> None:
        self.service.apply_schedule(self.schedule(seconds=301), now=self.now)

        first = self.service.tick(self.now + timedelta(seconds=1))
        repeated = self.service.tick(self.now + timedelta(seconds=2))

        self.assertEqual([item.event_type for item in first], ["ads.warning.5_minutes"])
        self.assertEqual(repeated, ())

        self.client.snooze_result = self.schedule(seconds=601)
        self.service.snooze(now=self.now + timedelta(seconds=2))
        rescheduled = self.service.tick(self.now + timedelta(seconds=303))

        self.assertEqual(
            [item.event_type for item in rescheduled],
            ["ads.warning.5_minutes"],
        )

    def test_each_warning_threshold_fires_as_the_schedule_crosses_it(self) -> None:
        self.service.apply_schedule(self.schedule(seconds=301), now=self.now)

        events = []
        for elapsed in (1, 121, 181, 241):
            events.extend(self.service.tick(self.now + timedelta(seconds=elapsed)))

        self.assertEqual(
            [item.event_type for item in events],
            [
                "ads.warning.5_minutes",
                "ads.warning.3_minutes",
                "ads.warning.2_minutes",
                "ads.warning.1_minute",
            ],
        )

    def test_ad_begin_and_calculated_end_keep_event_context(self) -> None:
        started = self.service.observe_ad_break(
            {
                "started_at": self.now.isoformat(),
                "duration_seconds": 90,
                "is_automatic": False,
                "requester_user_id": "42",
                "requester_user_name": "Streamer",
            },
            received_at=self.now,
        )

        self.assertEqual(started.event_type, "ads.started")
        self.assertEqual(started.context["ads.requester.id"], "42")
        self.assertEqual(started.context["ads.remaining"], "90")
        self.assertTrue(self.service.state.in_progress)

        self.assertEqual(self.service.tick(self.now + timedelta(seconds=89)), ())
        ended = self.service.tick(self.now + timedelta(seconds=90))

        self.assertEqual([item.event_type for item in ended], ["ads.ended"])
        self.assertEqual(ended[0].context["ads.duration"], "90")
        self.assertFalse(self.service.state.in_progress)

    def test_commercial_cooldown_blocks_repeat_api_requests(self) -> None:
        result = self.service.run_commercial(180, now=self.now)
        schedule = {**self.schedule(), "last_ad_at": self.now.isoformat()}
        self.service.apply_schedule(schedule, now=self.now)

        self.assertEqual(result["retry_after"], 45)
        self.assertEqual(self.client.commercial_calls, [180])
        with self.assertRaisesRegex(ValueError, "45 seconds"):
            self.service.run_commercial(60, now=self.now)
        self.assertEqual(self.client.commercial_calls, [180])
        self.service.run_commercial(60, now=self.now + timedelta(seconds=45))
        self.assertEqual(self.client.commercial_calls, [180, 60])

    def test_malformed_commercial_success_cannot_allow_a_second_helix_post(self) -> None:
        token = TwitchToken("fixture", "fixture", 0, ["channel:edit:commercial"], user_id="42")
        client = TwitchService(auth=Mock(token=token))
        schedule = {**self.schedule(), "last_ad_at": 0}
        for invalid in (2**63 - 1, -1, True):
            with self.subTest(retry_after=invalid):
                ads = AdsService(client)
                ads.select_broadcaster("42")
                ads.set_channel_live(True, session="current-live")
                ads.apply_schedule(schedule, now=self.now)
                response = BytesIO(json.dumps({"data": [{
                    "length": 60, "message": "Starting commercial", "retry_after": invalid,
                }]}).encode())
                with patch("products.hub.twitch.live.urlopen", return_value=response) as post:
                    with self.assertRaisesRegex(ValueError, "acknowledged Run Ads.*usable cooldown"):
                        ads.run_commercial(60, now=self.now)
                    self.assertTrue(ads.state.write_failure.unknown)
                    self.assertTrue(ads.state.commercial_cooldown_unknown)
                    self.assertFalse(ads.state.schedule_available)
                    self.assertIsNone(ads.state.manual_retry_until)
                    with self.assertRaisesRegex(ValueError, "acknowledged Run Ads"):
                        ads.run_commercial(60, now=self.now)
                    self.assertTrue(ads.apply_schedule(
                        schedule, now=self.now, expected_revision=ads.schedule_revision,
                    ))
                    with self.assertRaisesRegex(ValueError, "Commercial cooldown is unknown"):
                        ads.run_commercial(60, now=self.now)
                    post.assert_called_once()
                    self.assertEqual(post.call_args.args[0].get_method(), "POST")

    def test_malformed_reconciliation_cannot_clear_snooze_write_uncertainty(self) -> None:
        schedule = self.schedule()
        self.service.apply_schedule(schedule, now=self.now)
        old_revision = self.service.schedule_revision
        self.client.snooze_next_ad = Mock(side_effect=[TimeoutError(), schedule])
        with self.assertRaisesRegex(ValueError, "Snooze outcome unknown"):
            self.service.snooze(now=self.now)
        issue = self.service.state.write_failure
        revision = self.service.schedule_revision
        self.assertFalse(self.service.apply_schedule(
            {**schedule, "preroll_free_time": 2**63 - 1},
            now=self.now, expected_revision=revision,
        ))
        self.assertIs(self.service.state.write_failure, issue)
        self.assertFalse(self.service.state.schedule_available)
        self.assertIsNone(self.service.state.next_at)
        self.assertFalse(self.service.apply_schedule(
            schedule, now=self.now, expected_revision=old_revision,
        ))
        with self.assertRaisesRegex(ValueError, "Snooze outcome unknown"):
            self.service.snooze(now=self.now)
        self.client.snooze_next_ad.assert_called_once()
        self.assertTrue(self.service.apply_schedule(
            schedule, now=self.now, expected_revision=revision,
        ))
        self.assertIsNone(self.service.state.write_failure)
        self.assertEqual(self.service.snooze(now=self.now), schedule)
        self.assertEqual(self.client.snooze_next_ad.call_count, 2)

    def test_pending_action_rejects_another_write_without_blocking(self) -> None:
        for action in ("commercial", "snooze"):
            with self.subTest(action=action):
                self.client = FakeTwitchAdsClient()
                self.service = AdsService(self.client)
                self.service.set_channel_live(True)
                self.service.apply_schedule(self.schedule(), now=self.now)

                def pending(*_args, **_kwargs) -> dict:
                    self.assertTrue(self.service.write_pending)
                    self.assertFalse(self.service.apply_schedule(None, error="refresh failed"))
                    for another in (self.service.snooze, lambda: self.service.run_commercial(60)):
                        with self.assertRaisesRegex(ValueError, "already in progress"):
                            another()
                    return self.schedule() if action == "snooze" else {"retry_after": 45}

                if action == "snooze":
                    self.client.snooze_next_ad = Mock(side_effect=pending)
                    self.service.snooze(now=self.now)
                    self.client.snooze_next_ad.assert_called_once()
                    self.assertEqual(self.client.commercial_calls, [])
                else:
                    self.client.run_commercial = Mock(side_effect=pending)
                    self.service.run_commercial(60, now=self.now)
                    self.client.run_commercial.assert_called_once_with(60, expected_broadcaster_id="")
                self.assertFalse(self.service.write_pending)

    def test_offline_state_has_no_schedule_warnings(self) -> None:
        self.service.apply_schedule(self.schedule(seconds=301), now=self.now)
        self.service.observe_ad_break(
            {"started_at": self.now.isoformat(), "duration_seconds": 60},
            received_at=self.now,
        )
        self.service.set_channel_live(False)

        self.assertFalse(self.service.state.in_progress)
        self.assertFalse(self.service.state.schedule_available)
        self.assertEqual(self.service.tick(self.now + timedelta(seconds=61)), ())

    def test_a_past_schedule_does_not_emit_late_warnings(self) -> None:
        self.service.apply_schedule(self.schedule(seconds=301), now=self.now)
        self.assertEqual(self.service.tick(self.now + timedelta(seconds=302)), ())

    def test_account_reset_drops_a_pending_snooze_response(self) -> None:
        self.service.apply_schedule(self.schedule(), now=self.now)
        def snooze(**_kwargs) -> dict:
            self.service.select_broadcaster("new-broadcaster")
            return self.schedule()

        self.client.snooze_next_ad = Mock(side_effect=snooze)
        self.service.snooze(now=self.now)
        self.assertFalse(self.service.state.schedule_available)
        self.assertIsNone(self.service.state.next_at)

    def test_snooze_invalidates_earlier_schedule_responses(self) -> None:
        old = self.schedule()
        new = self.schedule(seconds=900)
        revision = self.service.schedule_revision
        self.service.apply_schedule(old, now=self.now, expected_revision=revision)
        self.client.snooze_result = new
        self.service.snooze(now=self.now)
        self.assertFalse(self.service.apply_schedule(old, now=self.now, expected_revision=revision))
        self.assertEqual(self.service.state.values(self.now)["next_in"], 900)
        self.assertTrue(self.service.apply_schedule(
            new, now=self.now, expected_revision=self.service.schedule_revision
        ))

    def test_schedule_unavailable_then_restored_does_not_repeat_a_warning(self) -> None:
        schedule = self.schedule(seconds=301)
        self.service.apply_schedule(schedule, now=self.now)
        self.assertEqual(len(self.service.tick(self.now + timedelta(seconds=1))), 1)
        self.service.apply_schedule(None, error="Twitch timed out")
        self.assertFalse(self.service.state.schedule_available)
        self.service.apply_schedule(schedule, now=self.now + timedelta(seconds=3))
        self.assertEqual(self.service.tick(self.now + timedelta(seconds=4)), ())

    def test_uncertain_snooze_blocks_service_writes_and_preserves_confirmed_read_only_state(self) -> None:
        self.service.run_commercial(60, now=self.now)
        self.service.apply_schedule(self.schedule(), now=self.now)
        revision = self.service.schedule_revision

        def lose_response_during_ad(**_kwargs) -> dict:
            self.service.observe_ad_break(
                {"started_at": self.now.isoformat(), "duration_seconds": 60},
                received_at=self.now,
            )
            raise TimeoutError("response lost")

        self.client.snooze_next_ad = Mock(side_effect=lose_response_during_ad)
        for write in (self.service.snooze, self.service.snooze,
                      lambda **kwargs: self.service.run_commercial(60, **kwargs)):
            with self.assertRaisesRegex(ValueError, "Snooze outcome unknown"):
                write(now=self.now)
        self.client.snooze_next_ad.assert_called_once()
        self.assertTrue(self.service.state.write_failure.unknown)
        self.assertIsNone(self.service.state.next_at)
        self.assertIsNone(self.service.state.values(self.now)["snooze_count"])
        self.assertTrue(self.service.state.in_progress)
        self.assertEqual(self.service.state.values(self.now)["manual_retry_after"], 45)
        self.assertFalse(self.service.apply_schedule(self.schedule(), expected_revision=revision))

    def test_definitive_snooze_rejection_invalidates_schedule_without_claiming_uncertainty(self) -> None:
        self.service.apply_schedule(self.schedule(), now=self.now)
        self.client.snooze_error = AdWriteRejected("Twitch rejected Snooze (HTTP 429)")
        with self.assertRaisesRegex(AdWriteRejected, "HTTP 429"):
            self.service.snooze(now=self.now)
        self.assertFalse(self.service.state.write_failure.unknown)
        self.assertFalse(self.service.state.schedule_available)
        self.assertFalse(self.service.apply_schedule(self.schedule()))
        self.assertTrue(self.service.apply_schedule(
            {**self.schedule(), "snooze_count": 0}, now=self.now,
            expected_revision=self.service.schedule_revision,
        ))
        self.assertIsNone(self.service.state.write_failure)
        self.assertEqual(self.service.state.snooze_count, 0)

    def test_incomplete_success_reply_does_not_confirm_a_snooze(self) -> None:
        self.service.apply_schedule(self.schedule(), now=self.now)
        self.client.snooze_result = {"snooze_count": 1}
        with self.assertRaisesRegex(ValueError, "Snooze outcome unknown"):
            self.service.snooze(now=self.now)
        self.assertTrue(self.service.state.write_failure.unknown)

    def test_both_writes_share_validation_reconciliation_and_no_replay(self) -> None:
        for action in ("commercial", "snooze"):
            for error in (TimeoutError("lost"), AdWriteRejected("Twitch refused (HTTP 400)", status=400)):
                with self.subTest(action=action, rejection=isinstance(error, AdWriteRejected)):
                    self.client = FakeTwitchAdsClient()
                    self.service = AdsService(self.client)
                    self.service.set_channel_live(True, session="original")
                    schedule = {**self.schedule(), "last_ad_at": 0}
                    self.service.apply_schedule(schedule, now=self.now)
                    old_revision = self.service.schedule_revision
                    post = Mock(side_effect=error)
                    write = self.service.snooze
                    if action == "commercial":
                        self.client.run_commercial = post
                        write = lambda **kwargs: self.service.run_commercial(60, **kwargs)
                    else:
                        self.client.snooze_next_ad = post
                    with self.assertRaises(ValueError):
                        write(now=self.now)
                    rejected = isinstance(error, AdWriteRejected)
                    issue = self.service.state.write_failure
                    self.assertEqual((issue.action, issue.unknown), (action, not rejected))
                    self.assertFalse(self.service.state.schedule_available)
                    self.assertFalse(self.service.apply_schedule(schedule, expected_revision=old_revision))
                    revision = self.service.schedule_revision
                    for value, failure in (
                        (None, "HTTP 401"), (None, ""), ({}, ""), (schedule, "HTTP 503"),
                        ({**schedule, "snooze_count": True}, ""),
                        ({**schedule, "next_ad_at": "invalid"}, ""),
                    ):
                        self.assertFalse(self.service.apply_schedule(
                            value, error=failure, expected_revision=revision,
                        ))
                        self.assertIs(self.service.state.write_failure, issue)
                    for retry in (self.service.snooze, lambda **kw: self.service.run_commercial(60, **kw)):
                        with self.assertRaisesRegex(ValueError, "unknown|fresh ad schedule"):
                            retry(now=self.now)
                    post.assert_called_once()
                    self.assertTrue(self.service.apply_schedule(
                        {**schedule, "next_ad_at": 0, "snooze_count": 0},
                        now=self.now, expected_revision=revision,
                    ))
                    self.assertIsNone(self.service.state.write_failure)
                    self.assertEqual(
                        self.service.state.commercial_cooldown_unknown,
                        action == "commercial" and not rejected,
                    )
                    with self.assertRaisesRegex(ValueError, "No upcoming"):
                        self.service.snooze(now=self.now)
                    post.assert_called_once()

    def test_commercial_schedule_cannot_guess_a_cooldown_or_overwrite_known_break(self) -> None:
        for failure in (TimeoutError(), AdWriteRejected("Cooldown (HTTP 429)", status=429)):
            with self.subTest(failure=type(failure).__name__):
                client = FakeTwitchAdsClient()
                service = AdsService(client)
                service.set_channel_live(True, session="original")
                old = {**self.schedule(), "last_ad_at": 0}
                service.apply_schedule(old, now=self.now)
                client.run_commercial = Mock(side_effect=failure)
                with self.assertRaises(ValueError):
                    service.run_commercial(60, now=self.now)
                revision = service.schedule_revision
                service.observe_ad_break(
                    {"started_at": self.now.isoformat(), "duration_seconds": 60},
                    received_at=self.now,
                )
                service.tick(self.now + timedelta(seconds=60))
                self.assertFalse(service.apply_schedule(old, expected_revision=revision))
                for schedule in (self.schedule(), old, old):
                    service.apply_schedule(schedule, expected_revision=service.schedule_revision)
                    with self.assertRaisesRegex(ValueError, "Commercial cooldown is unknown"):
                        service.run_commercial(60, now=self.now + timedelta(seconds=600))
                self.assertIsNone(service.state.manual_retry_until)
                client.run_commercial.assert_called_once_with(60, expected_broadcaster_id="")
                service.set_channel_live(True, session="new")
                self.assertTrue(service.apply_schedule(old, expected_revision=service.schedule_revision))
                self.assertFalse(service.state.commercial_cooldown_unknown)

    def test_ads_variables_use_registry_provider_and_types(self) -> None:
        self.service.apply_schedule(self.schedule(), now=self.now)
        registry = VariableRegistry()
        registry.register(
            AdsVariableProvider(lambda: self.service.state.values(self.now))
        )

        self.assertEqual(registry.resolve("ads.next_in").value, 600)
        self.assertEqual(registry.resolve("ads.snooze_count").value, 2)
        self.assertFalse(registry.resolve("ads.in_progress").value)
        self.assertIsNone(registry.resolve("ads.duration").value)

    def test_late_write_stays_with_sender_across_broadcaster_switches(self) -> None:
        for action in ("commercial", "snooze"):
            for outcome in ("success", "unknown", "rejected"):
                with self.subTest(action=action, outcome=outcome):
                    client = FakeTwitchAdsClient()
                    ads = AdsService(client)
                    a_schedule = {**self.schedule(), "last_ad_at": 0}
                    b_schedule = {**self.schedule(seconds=900), "last_ad_at": 0}
                    self.assertTrue(ads.select_broadcaster("42"))
                    ads.set_channel_live(True, session="stream-a")
                    ads.apply_schedule(a_schedule, now=self.now)
                    original_revision = ads.schedule_revision
                    def finish_after_switch(*_args, expected_broadcaster_id: str) -> dict:
                        self.assertEqual(expected_broadcaster_id, "42")
                        for broadcaster in ("43", "44", "43"):
                            ads.select_broadcaster(broadcaster)
                            ads.set_channel_live(True, session=f"stream-{broadcaster}")
                            self.assertFalse(ads.apply_schedule(b_schedule, now=self.now))
                            for competing in (ads.snooze, lambda: ads.run_commercial(60)):
                                with self.assertRaisesRegex(ValueError, "already in progress"):
                                    competing()
                        if outcome == "unknown":
                            raise TimeoutError("response lost")
                        if outcome == "rejected":
                            raise AdWriteRejected("Twitch rejected (HTTP 429)", status=429)
                        return {"retry_after": 45} if action == "commercial" else a_schedule

                    post = Mock(side_effect=finish_after_switch)
                    if action == "commercial":
                        client.run_commercial = post
                        write = lambda: ads.run_commercial(60, now=self.now)
                    else:
                        client.snooze_next_ad = post
                        write = lambda: ads.snooze(now=self.now)

                    if outcome == "success":
                        write()
                    else:
                        with self.assertRaisesRegex(ValueError, "outcome unknown|HTTP 429"):
                            write()
                    self.assertEqual(ads.state.broadcaster_id, "43")
                    self.assertIsNone(ads.state.write_failure)
                    self.assertIsNone(ads.state.manual_retry_until)
                    self.assertFalse(ads.state.commercial_cooldown_unknown)
                    # B can make an independent successful write. Its deadline
                    # must never replace the originating account's restrictions.
                    client.run_commercial = Mock(return_value={"retry_after": 90})
                    ads.apply_schedule(b_schedule, now=self.now)
                    ads.run_commercial(60, now=self.now)
                    client.run_commercial.assert_called_once_with(60, expected_broadcaster_id="43")

                    self.assertTrue(ads.select_broadcaster("42"))
                    self.assertFalse(ads.state.channel_live)
                    self.assertFalse(ads.state.schedule_available)
                    self.assertIsNone(ads.state.next_at)
                    ads.set_channel_live(True, session="stream-a")
                    self.assertFalse(ads.apply_schedule(a_schedule, expected_revision=original_revision))
                    if outcome != "success":
                        issue = ads.state.write_failure
                        self.assertEqual((issue.action, issue.unknown), (action, outcome == "unknown"))
                        with self.assertRaisesRegex(ValueError, "unknown|fresh ad schedule"):
                            ads.run_commercial(60, now=self.now)
                    self.assertTrue(ads.apply_schedule(
                        a_schedule, now=self.now, expected_revision=ads.schedule_revision,
                    ))
                    self.assertIsNone(ads.state.write_failure)
                    if outcome == "success" and action == "commercial":
                        self.assertEqual(ads.state.values(self.now)["manual_retry_after"], 45)
                        with self.assertRaisesRegex(ValueError, "45 seconds"):
                            ads.run_commercial(60, now=self.now)
                    elif outcome != "success" and action == "commercial":
                        ads.set_channel_live(False)
                        ads.set_channel_live(True)  # reconnect did not identify a different stream
                        ads.apply_schedule(a_schedule, now=self.now, expected_revision=ads.schedule_revision)
                        with self.assertRaisesRegex(ValueError, "cooldown is unknown"):
                            ads.run_commercial(60, now=self.now)
                        ads.set_channel_live(True, session="next-stream-a")
                        ads.apply_schedule(a_schedule, now=self.now, expected_revision=ads.schedule_revision)
                        self.assertFalse(ads.state.commercial_cooldown_unknown)
                    else:
                        self.assertIsNone(ads.state.manual_retry_until)
                        self.assertFalse(ads.state.commercial_cooldown_unknown)
                    post.assert_called_once()

    def test_write_finishing_after_switch_away_and_back_invalidates_returning_view(self) -> None:
        self.service.select_broadcaster("42")
        self.service.set_channel_live(True, session="stream-a")
        self.service.apply_schedule(self.schedule(), now=self.now)
        view = self.service.state

        def timeout_after_return(*_args, **_kwargs) -> dict:
            self.service.select_broadcaster("43")
            self.service.select_broadcaster("42")
            self.service.set_channel_live(True, session="stream-a")
            self.assertIsNot(view, self.service.state)
            raise TimeoutError()

        self.client.run_commercial = Mock(side_effect=timeout_after_return)
        with self.assertRaisesRegex(ValueError, "outcome unknown"):
            self.service.run_commercial(60, now=self.now)
        self.assertFalse(self.service.state.schedule_available)
        self.assertTrue(self.service.state.commercial_cooldown_unknown)
        self.assertTrue(self.service.state.write_failure.unknown)

    def test_queued_write_cannot_use_old_view_even_when_owner_is_selected_again(self) -> None:
        self.service.select_broadcaster("42")
        old_view = self.service.state
        self.service.select_broadcaster("43")
        self.service.select_broadcaster("42")
        self.service.set_channel_live(True, session="stream-a")
        self.service.apply_schedule(self.schedule(), now=self.now)
        self.client.run_commercial = Mock()
        self.client.snooze_next_ad = Mock()
        for write in (self.service.snooze, lambda **kw: self.service.run_commercial(60, **kw)):
            with self.assertRaisesRegex(AdWriteRejected, "broadcaster changed"):
                write(expected_state=old_view, now=self.now)
        self.client.run_commercial.assert_not_called()
        self.client.snooze_next_ad.assert_not_called()


if __name__ == "__main__":
    unittest.main()
