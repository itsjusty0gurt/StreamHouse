import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from products.hub.core.settings import AppSettings, SettingsStore
from shared.streamhouse_runtime.json_store import (
    JsonStoreCorruptionError, JsonWriteBlocked, UnsupportedJsonSchemaError,
)


class SettingsStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.settings_path = (
            Path(self.temporary_directory.name) / "settings.json"
        )
        self.store = SettingsStore(self.settings_path)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_missing_file_returns_defaults(self) -> None:
        self.assertEqual(self.store.load(), AppSettings())

    def test_settings_round_trip(self) -> None:
        expected = AppSettings(
            startup_page="Logs",
            log_level="WARNING",
            ui_log_limit=750,
            show_developer_tools=False,
            twitch_chat_show_timestamps=False,
            twitch_chat_highlight_broadcaster_mentions=False,
            twitch_chat_font_family="Consolas",
            twitch_chat_font_size=13,
            twitch_last_ad_duration=90,
            automatic_backups_enabled=False,
            local_ai_enabled=True,
            streamhouse_ai_endpoint="http://localhost:8765",
            local_ai_endpoint="http://localhost:11434",
            local_ai_model="qwen3:14b",
            ai_viewer_memory_enabled=True,
            ai_memory_reasoning_enabled=False,
            ai_memory_message_threshold=15,
            ai_memory_reset_hour=3,
            ai_memory_reset_minute=30,
            ai_memory_promo_enabled=False,
            ai_memory_promo_interval_messages=250,
            ai_response_decisions_enabled=False,
            ai_response_max_age_seconds=25,
            ai_response_min_interval_seconds=12,
            ai_conversation_followup_seconds=240,
            ai_interjections_enabled=False,
            ai_interjection_min_interval_seconds=300,
            ai_interjection_min_messages=12,
            ai_training_capture_enabled=True,
            ai_training_notice_enabled=False,
            ai_training_notice_message="Custom opt-in notice",
            ai_training_notice_stream_id="stream-42",
            ai_personality="Dry, playful, and concise.",
            ai_allow_mild_profanity=True,
            ai_allow_strong_profanity=True,
        )

        self.store.save(expected)

        self.assertEqual(self.store.load(), expected)
        self.assertFalse(self.settings_path.with_suffix(".tmp").exists())

    def test_old_and_invalid_chat_highlight_settings_default_on(self) -> None:
        for values in ({}, {"twitch_chat_highlight_broadcaster_mentions": "false"}):
            with self.subTest(values=values):
                self.assertTrue(
                    AppSettings.from_dict(values).twitch_chat_highlight_broadcaster_mentions
                )

    def test_invalid_values_fall_back_or_are_clamped(self) -> None:
        self.settings_path.write_text(
            json.dumps(
                {
                    "_version": SettingsStore.VERSION,
                    "startup_page": "Unknown",
                    "log_level": "NOISY",
                    "ui_log_limit": 99_999,
                    "show_developer_tools": "yes",
                    "twitch_chat_show_timestamps": "yes",
                    "twitch_chat_font_family": "",
                    "twitch_chat_font_size": 100,
                    "twitch_last_ad_duration": 45,
                    "automatic_backups_enabled": "yes",
                    "local_ai_enabled": "yes",
                    "streamhouse_ai_endpoint": "not-a-url",
                    "local_ai_endpoint": "not-a-url",
                    "local_ai_model": "",
                    "ai_viewer_memory_enabled": "yes",
                    "ai_memory_reasoning_enabled": "yes",
                    "ai_memory_message_threshold": 500,
                    "ai_memory_reset_hour": 99,
                    "ai_memory_reset_minute": -10,
                    "ai_memory_promo_enabled": "yes",
                    "ai_memory_promo_interval_messages": 5000,
                    "ai_response_decisions_enabled": "yes",
                    "ai_response_max_age_seconds": 500,
                    "ai_response_min_interval_seconds": 0,
                    "ai_conversation_followup_seconds": 5000,
                    "ai_interjections_enabled": "yes",
                    "ai_interjection_min_interval_seconds": 5000,
                    "ai_interjection_min_messages": 500,
                    "ai_training_capture_enabled": "yes",
                    "ai_training_notice_enabled": "yes",
                    "ai_training_notice_message": "",
                    "ai_training_notice_stream_id": 42,
                    "ai_personality": "",
                    "ai_allow_mild_profanity": "yes",
                    "ai_allow_strong_profanity": "yes",
                }
            ),
            encoding="utf-8",
        )

        settings = self.store.load()

        self.assertEqual(settings.startup_page, "Dashboard")
        self.assertEqual(settings.log_level, "DEBUG")
        self.assertEqual(settings.ui_log_limit, 10_000)
        self.assertTrue(settings.show_developer_tools)
        self.assertTrue(settings.twitch_chat_show_timestamps)
        self.assertEqual(settings.twitch_chat_font_family, "Segoe UI")
        self.assertEqual(settings.twitch_chat_font_size, 24)
        self.assertEqual(settings.twitch_last_ad_duration, 180)
        self.assertTrue(settings.automatic_backups_enabled)
        self.assertTrue(settings.local_ai_enabled)
        self.assertEqual(settings.streamhouse_ai_endpoint, "http://127.0.0.1:8765")
        self.assertEqual(settings.local_ai_endpoint, "http://127.0.0.1:11434")
        self.assertEqual(settings.local_ai_model, "qwen3:14b")
        self.assertFalse(settings.ai_viewer_memory_enabled)
        self.assertTrue(settings.ai_memory_reasoning_enabled)
        self.assertEqual(settings.ai_memory_message_threshold, 50)
        self.assertEqual(settings.ai_memory_reset_hour, 23)
        self.assertEqual(settings.ai_memory_reset_minute, 0)
        self.assertTrue(settings.ai_memory_promo_enabled)
        self.assertEqual(settings.ai_memory_promo_interval_messages, 1000)
        self.assertTrue(settings.ai_response_decisions_enabled)
        self.assertEqual(settings.ai_response_max_age_seconds, 60)
        self.assertEqual(settings.ai_response_min_interval_seconds, 3)
        self.assertEqual(settings.ai_conversation_followup_seconds, 600)
        self.assertFalse(settings.ai_interjections_enabled)
        self.assertEqual(settings.ai_interjection_min_interval_seconds, 1800)
        self.assertFalse(settings.ai_training_capture_enabled)
        self.assertTrue(settings.ai_training_notice_enabled)
        self.assertIn(
            "Participation is optional",
            settings.ai_training_notice_message,
        )
        self.assertEqual(settings.ai_training_notice_stream_id, "")
        self.assertEqual(settings.ai_interjection_min_messages, 50)
        self.assertIn("quick-witted", settings.ai_personality)
        self.assertFalse(settings.ai_allow_mild_profanity)
        self.assertFalse(settings.ai_allow_strong_profanity)

    def test_strong_language_permission_also_enables_mild_language(self) -> None:
        settings = AppSettings.from_dict(
            {
                "ai_allow_mild_profanity": False,
                "ai_allow_strong_profanity": True,
            }
        )

        self.assertTrue(settings.ai_allow_mild_profanity)
        self.assertTrue(settings.ai_allow_strong_profanity)

    def test_removed_ai_startup_page_defaults_to_dashboard(self) -> None:
        settings = AppSettings.from_dict({"startup_page": "AI"})

        self.assertEqual(settings.startup_page, "Dashboard")
        self.assertNotIn("AI", AppSettings.STARTUP_PAGES)

    def test_non_object_json_is_rejected(self) -> None:
        self.settings_path.write_text("[]", encoding="utf-8")

        with self.assertRaises(ValueError):
            self.store.load()

    def test_discarded_pre_alpha_schema_is_rejected(self) -> None:
        self.settings_path.write_text(
            json.dumps(
                {
                    "_version": 2,
                    "startup_page": "Memories",
                    "ai_auto_send_replies": True,
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "Unsupported Hub settings"):
            self.store.load()

    def test_startup_preserves_rejected_primary_and_backup(self) -> None:
        self.store.save(AppSettings(startup_page="Logs"))
        current = self.settings_path.read_bytes()
        old = b'{"_version": 3}'
        bad = b'{not json'
        backup = self.settings_path.with_suffix(".json.bak")
        for primary, recovery, error in (
            (old, None, UnsupportedJsonSchemaError),
            (old, old, UnsupportedJsonSchemaError),
            (old, current, UnsupportedJsonSchemaError),
            (current, old, UnsupportedJsonSchemaError),
            (bad, current, JsonStoreCorruptionError),
            (bad, old, JsonStoreCorruptionError),
            (None, current, JsonWriteBlocked),
        ):
            with self.subTest(primary=primary, recovery=recovery):
                for path, content in ((self.settings_path, primary), (backup, recovery)):
                    if content is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_bytes(content)
                with self.assertRaises(error):
                    self.store.load_for_startup()
                with self.assertRaises(JsonWriteBlocked):
                    self.store.save(AppSettings())
                for path, content in ((self.settings_path, primary), (backup, recovery)):
                    self.assertEqual(path.read_bytes() if path.exists() else None, content)
                self.assertFalse((self.settings_path.parent / "corrupt").exists())

    def test_initial_publication_failure_does_not_create_defaults(self) -> None:
        with patch("shared.streamhouse_runtime.json_store.atomic_write_bytes",
                   side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.store.load_for_startup()
        self.assertFalse(self.settings_path.exists())

    def test_current_settings_do_not_serialize_removed_auto_send_field(self) -> None:
        self.store.save(AppSettings())

        payload = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["_version"], SettingsStore.VERSION)
        self.assertNotIn("ai_auto_send_replies", payload)


if __name__ == "__main__":
    unittest.main()
