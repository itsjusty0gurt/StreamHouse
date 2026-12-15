from __future__ import annotations

import os
import unittest
from pathlib import Path
from threading import Event, get_ident

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QEventLoop, QObject, QTimer

from products.hub.core.backup import (
    BackupComponent,
    BackupInspection,
    BackupPreset,
)
from products.hub.ui.backup_dialogs import (
    BackupSelectionDialog,
    RestoreSelectionDialog,
)
from products.hub.ui.profile_publication import ProfilePublication
from products.hub.twitch.activity_history import ActivityHistoryStore, PersistedActivity
from products.hub.twitch.automation_triggers import TwitchEventTriggerStore
from products.hub.twitch.session_history import StreamSessionStore, StreamSessionTracker
from products.hub.automation.routines import RoutineStore
from shared.streamhouse_runtime.json_store import guarded_publication


class BackupDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def test_custom_counter_values_lock_required_definitions(self) -> None:
        dialog = BackupSelectionDialog()
        dialog.preset_combo.setCurrentIndex(
            dialog.preset_combo.findData(BackupPreset.CUSTOM.value)
        )
        dialog.component_checks[BackupComponent.COUNTER_VALUES].setChecked(True)

        self.assertIn(
            BackupComponent.COUNTER_DEFINITIONS,
            dialog.selected_components(),
        )
        self.assertIn("Counter Values", dialog.summary_label.text())
        dialog.close()

    def test_restore_dialog_shows_schema_and_locks_dependencies(self) -> None:
        inspection = BackupInspection(
            Path("example.streamhousebackup"),
            "2026-09-11T16:04:00+00:00",
            "0.1.0",
            "manual",
            "custom",
            (
                BackupComponent.COUNTER_DEFINITIONS,
                BackupComponent.COUNTER_VALUES,
            ),
            {"counter_definitions": 2, "counter_values": 2},
        )
        dialog = RestoreSelectionDialog(inspection)

        definitions = dialog.component_checks[BackupComponent.COUNTER_DEFINITIONS]
        self.assertTrue(definitions.isChecked())
        self.assertFalse(definitions.isEnabled())
        self.assertIn("schema v2", definitions.text())
        self.assertEqual(
            set(dialog.selected_components()),
            {
                BackupComponent.COUNTER_DEFINITIONS,
                BackupComponent.COUNTER_VALUES,
            },
        )
        dialog.close()

    def test_profile_close_waits_without_blocking_the_event_loop(self) -> None:
        owner = QObject()
        loop = QEventLoop()
        worker_started = Event()
        worker_release = Event()
        observed = []

        def operation():
            worker_started.set()
            if not worker_release.wait(5):
                raise RuntimeError("The GUI did not process the deferred close")
            observed.append("publication complete")

        def close():
            observed.append(("close", get_ident()))
            loop.quit()

        publication = ProfilePublication(close, owner)
        self.assertTrue(publication.start(operation, lambda _: observed.append("completion callback"), observed.append))
        try:
            self.assertTrue(worker_started.wait(5))
            self.assertTrue(publication.defer_close())
            self.assertEqual(observed, [])
            self.assertFalse(publication.start(operation, observed.append, observed.append))
            QTimer.singleShot(0, worker_release.set)
            QTimer.singleShot(5000, loop, loop.quit)
            loop.exec()
            self.assertEqual(observed, ["publication complete", ("close", get_ident())])
        finally:
            worker_release.set()

    def test_first_message_persistence_does_not_stall_close_during_publication(self) -> None:
        """The normal Twitch callback must not strand an incoming close request."""
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            root = Path(directory)
            routines = RoutineStore(root / "automation/routines.json")
            store = TwitchEventTriggerStore(root / "twitch/event_triggers.json", routines)
            store.load()
            self._exercise_close_during_twitch_save(store)

    def _exercise_close_during_twitch_save(self, store) -> None:
        owner = QObject()
        loop = QEventLoop()
        ready = Event()
        close_processed = Event()
        evidence = []
        publication = ProfilePublication(loop.quit, owner)
        store.defer_first_message_save = lambda: publication.busy

        def operation():
            with guarded_publication():
                ready.set()
                # This wait is a watchdog, not a sleep used to make ordering likely.
                evidence.append(close_processed.wait(2))

        def twitch_callback_then_close():
            QTimer.singleShot(0, request_close)
            store._persist_first_message_state()

        def request_close():
            close_processed.set()
            self.assertFalse(store.first_message_state_path.exists())
            if not publication.defer_close():
                loop.quit()

        self.assertTrue(publication.start(operation, lambda _: None, self.fail))
        self.assertTrue(ready.wait(5))
        QTimer.singleShot(0, twitch_callback_then_close)
        QTimer.singleShot(5000, loop, loop.quit)
        loop.exec()
        publication.finish_after_event_loop()
        self.assertEqual(evidence, [True], "A Twitch save held Qt until the publication worker released its gate")
        store.flush_deferred_first_message()
        self.assertTrue(store.first_message_state_path.is_file())

    def test_activity_and_stream_session_observations_do_not_strand_close(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            root = Path(directory)
            history = ActivityHistoryStore(root / "activity.json")
            sessions = StreamSessionStore(root / "sessions.json")
            history.load()
            sessions.load()
            owner = QObject()
            loop = QEventLoop()
            entered, close_seen = Event(), Event()
            observed = []
            publication = ProfilePublication(loop.quit, owner)
            history.defer_save = sessions.defer_save = lambda: publication.busy
            tracker = StreamSessionTracker(sessions)
            first = PersistedActivity("Synthetic", "First", "#123456", "2026-12-13T00:00:00+00:00")
            second = PersistedActivity("Synthetic", "Second", "#123456", "2026-12-13T00:00:01+00:00")

            def worker():
                with guarded_publication():
                    entered.set()
                    observed.append(close_seen.wait(2))

            def incoming_observations():
                QTimer.singleShot(0, loop, close_request)
                history.add(first)
                tracker.observe_stream({"started_at": first.occurred_at})
                tracker.observe_message()
                history.add(second)
                tracker.observe_stream(None)

            def close_request():
                close_seen.set()
                observed.append(publication.defer_close())
                observed.append(not history.path.exists() and not sessions.path.exists())

            self.assertTrue(publication.start(worker, lambda _: None, observed.append))
            self.assertTrue(entered.wait(5))
            QTimer.singleShot(0, loop, incoming_observations)
            QTimer.singleShot(5000, loop, loop.quit)
            loop.exec()
            publication.finish_after_event_loop()
            self.assertEqual(observed, [True, True, True])
            history.flush_pending()
            sessions.save()
            self.assertEqual(history.load(), [second, first])
            sessions.load()
            self.assertIsNone(sessions.current)
            self.assertEqual(sessions.sessions[0].messages, 1)

    def test_direct_event_loop_exit_adopts_publication_before_final_save(self) -> None:
        owner = QObject()
        observed = []
        publication = ProfilePublication(lambda: observed.append("close"), owner)
        self.assertTrue(publication.start(
            lambda: "committed generation", lambda _: self.fail("UI completion after exit"),
            self.fail, adopt=observed.append,
        ))
        publication.finish_after_event_loop()
        self.assertEqual(observed, ["committed generation"])
        self.assertFalse(publication.busy)


if __name__ == "__main__":
    unittest.main()
