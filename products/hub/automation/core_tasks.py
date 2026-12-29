from __future__ import annotations

import json
import math
import os
import random
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryFile
from threading import RLock
from time import monotonic
from typing import Callable, Mapping

from PySide6.QtCore import (
    QEventLoop,
    QTimer,
    QUrl,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import QApplication, QStyle, QSystemTrayIcon

from products.hub.automation.async_tasks import TaskOperation, TaskOperationCancelled, run_task_execution
from products.hub.automation.cancellation import current_cancellation
from products.hub.automation.models import TaskDefinition, TaskExecutionResult, TriggerEvent
from products.hub.automation.script_context import (
    ScriptBridgePayload,
    parse_script_bridge,
    script_bridge_command,
    script_bridge_environment,
)
from products.hub.automation.variable_outputs import automation_output_name
from products.hub.automation.variable_registry import (
    VariableRegistry,
    placeholder_names,
    render_placeholders,
    validate_variable_name,
)
from products.hub.automation.variable_tasks import VARIABLE_TASK_LABELS
from products.hub.automation.logic_tasks import LOGIC_TASK_LABELS
from products.hub.automation.file_tasks import FILE_TASK_LABELS
from products.hub.automation.control_tasks import CONTROL_TASK_LABELS
from products.hub.automation.value_tasks import VALUE_TASK_LABELS
from products.hub.core.external_process import start_external_process
from shared.streamhouse_runtime.logger import Logger


CORE_TASK_LABELS = {
    "core.comment": "Core — Comment",
    "core.send_custom_event": "Core — Send Custom Event",
    "core.set_trigger_state": "Core — Set Trigger State",
    "core.log_message": "Core — Log Message",
    "core.launch_application": "Core — Launch application",
    "core.close_application": "Core — Close application",
    "core.wait": "Core — Wait",
    "core.random_delay": "Core — Wait a random duration",
    "core.wait_for_service": "Core — Wait for service",
    "core.open_target": "Core — Open file, folder, or URL",
    "core.show_notification": "Core — Show desktop notification",
    "core.run_python_script": "Core — Run Python script",
}
CORE_TASK_LABELS["core.play_audio"] = "Play audio file"
CORE_TASK_LABELS.update({
    "core.http_request": "Core — HTTP Request",
    "core.keyboard_press": "Core — Keyboard Press",
    "core.stop_audio": "Core — Stop Audio",
})
CORE_TASK_LABELS.update(VARIABLE_TASK_LABELS)
CORE_TASK_LABELS.update(LOGIC_TASK_LABELS)
CORE_TASK_LABELS.update(FILE_TASK_LABELS)
CORE_TASK_LABELS.update(CONTROL_TASK_LABELS)
CORE_TASK_LABELS.update(VALUE_TASK_LABELS)


def _result(task: TaskDefinition, succeeded: bool, detail: str) -> TaskExecutionResult:
    return TaskExecutionResult(task.task_id, task.task_type, succeeded, detail)


class CommentTask:
    task_type = "core.comment"

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        comment = " ".join(str(task.config.get("comment", "")).split())
        detail = f"{comment[:119].rstrip()}…" if len(comment) > 120 else comment
        return _result(task, True, detail or "Comment.")


def _run_process_command(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
        timeout=10,
    )


class LaunchApplicationTask:
    task_type = "core.launch_application"

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        return run_task_execution(self.execute_resumable(task, trigger))

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        executable = str(task.config.get("executable", "")).strip()
        if not executable:
            return _result(task, False, "Choose an application to launch.")
        image = Path(executable).name
        if bool(task.config.get("only_if_not_running", False)):
            query = ["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"]
            try:
                check = await TaskOperation(lambda: _run_process_command(query))
            except subprocess.TimeoutExpired:
                return _result(task, False, f"Timed out checking whether {image} is running; no launch was attempted.")
            if image.casefold() in check.stdout.casefold():
                return _result(task, True, f"{image} is already running.")
        arguments = shlex.split(str(task.config.get("arguments", "")), posix=False)
        working_directory = str(task.config.get("working_directory", "")).strip()
        if not working_directory:
            executable_path = Path(executable).expanduser()
            if executable_path.is_absolute():
                working_directory = str(executable_path.parent)
        startupinfo = None
        if os.name == "nt" and bool(task.config.get("start_minimized", False)):
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 7
        await TaskOperation(
            lambda: start_external_process(
                [executable, *arguments],
                cwd=working_directory or None,
                startupinfo=startupinfo,
            )
        )
        return _result(task, True, f"Launched {image}.")


class CloseApplicationTask:
    task_type = "core.close_application"

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        return run_task_execution(self.execute_resumable(task, trigger))

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        process_name = str(task.config.get("process_name", "")).strip()
        if not process_name or Path(process_name).name != process_name:
            return _result(task, False, "Enter a process name such as obs64.exe.")
        command = ["taskkill", "/IM", process_name]
        if bool(task.config.get("force", False)):
            command.append("/F")
        try:
            completed = await TaskOperation(lambda: _run_process_command(command))
        except subprocess.TimeoutExpired:
            return _result(task, False, f"Timed out closing {process_name}; check whether it is still running.")
        detail = (completed.stdout or completed.stderr).strip()
        return _result(task, completed.returncode == 0, detail or f"Closed {process_name}.")


class WaitTask:
    task_type = "core.wait"
    _UNIT_SECONDS = {
        "milliseconds": 0.001,
        "seconds": 1.0,
        "minutes": 60.0,
    }
    _MAX_SECONDS = 86_400.0

    def __init__(self, wait: Callable[[int], bool] | None = None) -> None:
        self._wait_override = wait
        self._active_loops: set[QEventLoop] = set()
        self._lock = RLock()
        self._stopping = False

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            raw_duration = render_placeholders(
                str(task.config.get("duration", "1")),
                trigger.context,
                strip_values=True,
            ).strip()
            if not raw_duration:
                raise ValueError("Enter a wait duration.")
            duration = float(raw_duration)
            if not math.isfinite(duration):
                raise ValueError("Wait duration must be a finite number.")
            if duration < 0:
                raise ValueError("Wait duration cannot be negative.")
            unit = str(task.config.get("unit", "seconds")).strip().casefold()
            multiplier = self._UNIT_SECONDS.get(unit)
            if multiplier is None:
                raise ValueError("Choose Milliseconds, Seconds, or Minutes.")
            seconds = duration * multiplier
            if seconds > self._MAX_SECONDS:
                raise ValueError("Wait duration cannot exceed 24 hours.")
            milliseconds = round(seconds * 1000)
            completed = (
                self._wait_override(milliseconds)
                if self._wait_override is not None
                else self._wait_interruptibly(milliseconds)
            )
            if completed is False:
                return _result(task, False, "Wait was cancelled.")
            return _result(task, True, f"Waited {duration:g} {unit}.")
        except (TypeError, ValueError) as error:
            return _result(task, False, str(error))

    def _wait_interruptibly(self, milliseconds: int) -> bool:
        if milliseconds <= 0:
            return True
        cancellation = current_cancellation()
        if cancellation is not None and cancellation.cancelled:
            return False
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        remove_cancellation_callback = (
            cancellation.add_callback(lambda _reason: loop.quit())
            if cancellation is not None
            else lambda: None
        )
        with self._lock:
            if self._stopping or (
                cancellation is not None and cancellation.cancelled
            ):
                remove_cancellation_callback()
                return False
            self._active_loops.add(loop)
        try:
            timer.start(milliseconds)
            loop.exec()
            return not timer.isActive() and not (
                cancellation is not None and cancellation.cancelled
            )
        finally:
            timer.stop()
            remove_cancellation_callback()
            with self._lock:
                self._active_loops.discard(loop)

    def cancel_all(self) -> None:
        """Interrupt active waits so shutdown is not held by their timers."""
        with self._lock:
            self._stopping = True
            loops = tuple(self._active_loops)
        for loop in loops:
            loop.quit()


class RandomDelayTask:
    task_type = "core.random_delay"

    def __init__(self, rng: random.Random | None = None, wait=None) -> None:
        self._rng = rng or random.Random()
        self._wait = wait or self._wait_seconds

    @staticmethod
    def _wait_seconds(seconds: float) -> None:
        loop = QEventLoop()
        QTimer.singleShot(round(seconds * 1000), loop.quit)
        loop.exec()

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            minimum = max(
                0.0,
                min(float(task.config.get("minimum_seconds", 1.0)), 86_400.0),
            )
            maximum = max(
                0.0,
                min(float(task.config.get("maximum_seconds", 5.0)), 86_400.0),
            )
            if minimum > maximum:
                raise ValueError("Minimum delay cannot be greater than maximum delay.")
            seconds = self._rng.uniform(minimum, maximum)
            self._wait(seconds)
            return _result(task, True, f"Waited {seconds:.2f} seconds (random).")
        except (TypeError, ValueError) as error:
            return _result(task, False, str(error))


class WaitForServiceTask:
    task_type = "core.wait_for_service"

    def __init__(self, status: Callable[[str], bool]) -> None:
        self._status = status

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        service = str(task.config.get("service", "obs")).strip().casefold()
        timeout = max(0.1, min(float(task.config.get("timeout_seconds", 15)), 3600.0))
        if self._status(service):
            return _result(task, True, f"{service.upper()} is connected.")
        loop = QEventLoop()
        elapsed = 0
        timer = QTimer()
        timer.setInterval(100)

        def poll() -> None:
            nonlocal elapsed
            elapsed += 100
            if self._status(service) or elapsed >= timeout * 1000:
                loop.quit()

        timer.timeout.connect(poll)
        timer.start()
        loop.exec()
        timer.stop()
        connected = self._status(service)
        return _result(
            task,
            connected,
            f"{service.upper()} is connected." if connected else f"Timed out waiting for {service.upper()}.",
        )


class OpenTargetTask:
    task_type = "core.open_target"

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        return run_task_execution(self.execute_resumable(task, trigger))

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        target = str(task.config.get("target", "")).strip()
        if not target:
            return _result(task, False, "Enter a file, folder, or URL.")
        if target.casefold().startswith(("http://", "https://")):
            url = QUrl(target)
        else:
            path = await TaskOperation(lambda: str(Path(target).expanduser().resolve()))
            url = QUrl.fromLocalFile(path)
        opened = QDesktopServices.openUrl(url)
        return _result(task, opened, f"Opened {target}." if opened else f"Could not open {target}.")


class DesktopNotificationTask:
    task_type = "core.show_notification"

    def __init__(self, notifier=None) -> None:
        self._notifier = notifier or self._show_system_notification
        self._tray_icon: QSystemTrayIcon | None = None

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            title = render_placeholders(
                str(task.config.get("title", "Streamhouse Hub")),
                trigger.context,
            ).strip()
            message = render_placeholders(
                str(task.config.get("message", "")),
                trigger.context,
            ).strip()
            icon = str(task.config.get("icon", "information")).casefold()
            duration_seconds = max(
                1,
                min(int(task.config.get("duration_seconds", 5)), 60),
            )
            if not title:
                raise ValueError("Enter a notification title.")
            if not message:
                raise ValueError("Enter a notification message.")
            shown = bool(
                self._notifier(
                    title[:128],
                    message[:1000],
                    icon,
                    duration_seconds * 1000,
                )
            )
            return _result(
                task,
                shown,
                "Displayed desktop notification."
                if shown
                else "Desktop notifications are unavailable.",
            )
        except (TypeError, ValueError) as error:
            return _result(task, False, str(error))

    def _show_system_notification(
        self,
        title: str,
        message: str,
        icon: str,
        duration_ms: int,
    ) -> bool:
        application = QApplication.instance()
        if application is None or not QSystemTrayIcon.isSystemTrayAvailable():
            return False
        if self._tray_icon is None:
            self._tray_icon = QSystemTrayIcon(application)
            tray_icon = application.windowIcon()
            if tray_icon.isNull():
                tray_icon = application.style().standardIcon(
                    QStyle.StandardPixmap.SP_MessageBoxInformation
                )
            self._tray_icon.setIcon(tray_icon)
            self._tray_icon.setToolTip("Streamhouse Hub")
            self._tray_icon.show()
        icons = {
            "none": QSystemTrayIcon.MessageIcon.NoIcon,
            "information": QSystemTrayIcon.MessageIcon.Information,
            "warning": QSystemTrayIcon.MessageIcon.Warning,
            "critical": QSystemTrayIcon.MessageIcon.Critical,
        }
        self._tray_icon.showMessage(
            title,
            message,
            icons.get(icon, QSystemTrayIcon.MessageIcon.Information),
            duration_ms,
        )
        return True


class PlayAudioTask:
    task_type = "core.play_audio"
    SUPPORTED_EXTENSIONS = frozenset({".ogg", ".mp3", ".wav"})

    def __init__(
        self,
        *,
        player_factory=QMediaPlayer,
        audio_output_factory=QAudioOutput,
    ) -> None:
        self._player_factory = player_factory
        self._audio_output_factory = audio_output_factory
        self._active_players: list[tuple[object, object]] = []
        self._active_players_lock = RLock()

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        return run_task_execution(self.execute_resumable(task, trigger))

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            value = render_placeholders(
                str(task.config.get("file", "")), trigger.context, strip_values=True,
            ).strip()
            unresolved = placeholder_names(value)
            if unresolved:
                return _result(task, False, f"Audio path contains an unresolved Variable: {{{unresolved[0]}}}.")
            audio_file = await TaskOperation(lambda: self._audio_path(value))
            volume_percent = max(0, min(int(task.config.get("volume", 80)), 100))
            wait_for_completion = bool(task.config.get("wait_for_completion", False))
            player = self._player_factory()
            audio_output = self._audio_output_factory()
            audio_output.setVolume(volume_percent / 100)
            player.setAudioOutput(audio_output)
            player.setSource(QUrl.fromLocalFile(str(audio_file)))
            if wait_for_completion:
                return self._play_and_wait(
                    task,
                    player,
                    audio_output,
                    audio_file,
                    volume_percent,
                )
            self._play_background(player, audio_output)
            return _result(
                task,
                True,
                f"Started audio: {audio_file.name} at {volume_percent}%.",
            )
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            return _result(task, False, str(error))

    @classmethod
    def _audio_path(cls, value: str) -> Path:
        if not value:
            raise ValueError("Choose an audio file to play.")
        audio_file = Path(value).expanduser().resolve()
        if not audio_file.is_file():
            raise ValueError(f"Audio file was not found: {audio_file}")
        if audio_file.suffix.casefold() not in cls.SUPPORTED_EXTENSIONS:
            raise ValueError("Audio files must be .ogg, .mp3, or .wav.")
        return audio_file

    def _play_background(self, player, audio_output) -> None:
        entry = (player, audio_output)
        with self._active_players_lock:
            self._active_players.append(entry)

        def forget(*_args) -> None:
            with self._active_players_lock:
                if entry in self._active_players:
                    self._active_players.remove(entry)

        player.playbackStateChanged.connect(
            lambda state: (
                forget()
                if state == QMediaPlayer.PlaybackState.StoppedState
                else None
            )
        )
        player.errorOccurred.connect(lambda *_args: forget())
        player.play()

    def stop_all(self) -> int:
        """Stop both background and awaited playback owned by this instance."""
        with self._active_players_lock:
            active_players = tuple(self._active_players)
            self._active_players.clear()
        failed = False
        for player, _audio_output in active_players:
            try:
                player.stop()
            except RuntimeError:
                failed = True
        if failed:
            raise RuntimeError("Hub could not stop all active audio.")
        return len(active_players)

    def _play_and_wait(
        self,
        task: TaskDefinition,
        player,
        audio_output,
        audio_file: Path,
        volume_percent: int,
    ) -> TaskExecutionResult:
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timeout_seconds = max(
            0.1,
            min(float(task.config.get("timeout_seconds", 30.0)), 86_400.0),
        )
        timed_out = False
        failed = False
        completed = False
        cancelled = False
        cancellation_reason = "Audio playback was cancelled."
        failure_detail = "Audio playback failed."
        done = False
        entry = (player, audio_output)
        with self._active_players_lock:
            self._active_players.append(entry)

        def finish() -> None:
            nonlocal done
            done = True
            if loop.isRunning():
                loop.quit()

        def timeout() -> None:
            nonlocal timed_out
            timed_out = True
            finish()

        def fail(*args) -> None:
            nonlocal failed, failure_detail
            failed = True
            supplied_detail = next(
                (
                    str(value).strip()
                    for value in reversed(args)
                    if isinstance(value, str) and str(value).strip()
                ),
                "",
            )
            error_string = getattr(player, "errorString", lambda: "")()
            failure_detail = supplied_detail or str(error_string).strip() or failure_detail
            finish()

        def media_status_changed(status) -> None:
            nonlocal completed
            if status == QMediaPlayer.MediaStatus.EndOfMedia:
                completed = True
                finish()
            elif status == QMediaPlayer.MediaStatus.InvalidMedia:
                fail("The audio file could not be played.")

        media_status_signal = getattr(player, "mediaStatusChanged", None)
        if media_status_signal is not None:
            media_status_signal.connect(media_status_changed)

        def stopped() -> None:
            nonlocal completed
            if done:
                return
            if media_status_signal is None:
                # Test/fallback players without media status can only report
                # completion through the stopped-state signal.
                completed = True
                finish()
                return
            status = getattr(player, "mediaStatus", lambda: None)()
            if status == QMediaPlayer.MediaStatus.EndOfMedia:
                media_status_changed(status)
            else:
                fail("Audio playback stopped before the file finished.")

        player.playbackStateChanged.connect(
            lambda state: (
                QTimer.singleShot(0, stopped)
                if state == QMediaPlayer.PlaybackState.StoppedState
                else None
            )
        )
        player.errorOccurred.connect(fail)
        timer.timeout.connect(timeout)
        cancellation = current_cancellation()

        def cancel(reason: str) -> None:
            nonlocal cancelled, cancellation_reason
            cancelled = True
            cancellation_reason = str(reason).strip() or cancellation_reason
            finish()

        remove_cancellation_callback = (
            cancellation.add_callback(cancel)
            if cancellation is not None
            else lambda: None
        )
        try:
            if not cancelled:
                timer.start(round(timeout_seconds * 1000))
                player.play()
                if not done:
                    loop.exec()
        finally:
            timer.stop()
            remove_cancellation_callback()
            with self._active_players_lock:
                if entry in self._active_players:
                    self._active_players.remove(entry)
        if timed_out or failed or cancelled:
            player.stop()
        if cancelled:
            return _result(task, False, cancellation_reason)
        if timed_out:
            return _result(
                task,
                False,
                f"Audio timed out after {timeout_seconds:g} seconds.",
            )
        if failed:
            return _result(task, False, failure_detail)
        if not completed:
            return _result(task, False, "Audio playback ended without completion.")
        return _result(
            task,
            True,
            f"Played audio: {audio_file.name} at {volume_percent}%.",
        )


class StopAudioTask:
    task_type = "core.stop_audio"

    def __init__(self, playback: PlayAudioTask) -> None:
        self.playback = playback

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        cancellation = current_cancellation()
        if cancellation is not None and cancellation.cancelled:
            return _result(task, False, "Stop Audio cancelled.")
        try:
            count = self.playback.stop_all()
        except RuntimeError:
            return _result(task, False, "Hub could not stop all active audio.")
        return _result(task, True, f"Stopped {count} Hub playback(s)." if count else "No Hub audio was playing.")


class PythonScriptTask:
    """Run a trusted Python file outside Streamhouse Hub's process."""

    task_type = "core.run_python_script"
    MAX_OUTPUT_LENGTH = 8_000

    def __init__(
        self,
        variable_registry: VariableRegistry | None = None,
        log_writer: Callable[[str], None] | None = None,
    ) -> None:
        self._variable_registry = variable_registry
        self._log_writer = log_writer or self._log_script_message

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        return run_task_execution(self.execute_resumable(task, trigger))

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            script_input = self._render(str(task.config.get("script", "")), trigger.context).strip()
            directory_input = self._render(str(task.config.get("working_directory", "")), trigger.context).strip()
            executable_input = str(task.config.get("python_executable", "")).strip()
            arguments = self._arguments(task.config, trigger.context)
            script, interpreter, working_directory = await TaskOperation(
                lambda: self._prepare_paths(script_input, executable_input, directory_input)
            )
            environment = self._environment(trigger)
            if not bool(task.config.get("wait_for_completion", True)):
                command = [*interpreter, str(script), *arguments]
                pid = await TaskOperation(
                    lambda: self._start_background(command, working_directory, environment)
                )
                return _result(task, True, f"Started Python script in the background (process {pid}).")
            token, bridge_environment = script_bridge_environment(
                self._script_variables(trigger.context)
            )
            environment.update(bridge_environment)
            command = script_bridge_command(
                interpreter,
                str(script),
                arguments,
            )
            capture_output = bool(task.config.get("capture_output", True))
            timeout_seconds = max(0.1, min(float(task.config.get("timeout_seconds", 30.0)), 86_400.0))
            cancellation = current_cancellation()
            outcome = await TaskOperation(
                lambda: self._run_process(
                    command, working_directory, environment,
                    capture_output, timeout_seconds, cancellation,
                )
            )
            return self._finish_script(task, trigger, token, capture_output, timeout_seconds, outcome)
        except (OSError, TypeError, ValueError) as error:
            return _result(task, False, str(error))

    def _script_variables(
        self,
        context: Mapping[str, object],
    ) -> dict[str, str]:
        values: dict[str, str] = {}
        if self._variable_registry is not None:
            for definition in self._variable_registry.definitions():
                snapshot = self._variable_registry.resolve(
                    definition.name,
                    context,
                )
                if snapshot is not None and snapshot.available:
                    values[definition.name] = snapshot.display_value
        for raw_name, value in context.items():
            try:
                name = validate_variable_name(str(raw_name))
            except ValueError:
                continue
            if self._variable_registry is None or name.startswith("automation."):
                values[name] = VariableRegistry.display_value(value)
        return values

    @classmethod
    def _prepare_paths(cls, script_input: str, executable_input: str, directory_input: str):
        if not script_input:
            raise ValueError("Choose a Python script to run.")
        script = Path(script_input).expanduser().resolve()
        if not script.is_file():
            raise ValueError(f"Python script was not found: {script}")
        if script.suffix.casefold() not in {".py", ".pyw"}:
            raise ValueError("Python automation scripts must use .py or .pyw.")
        interpreter = cls._interpreter_command(executable_input)
        directory = Path(directory_input).expanduser().resolve() if directory_input else script.parent
        if not directory.is_dir():
            raise ValueError(f"Working folder was not found: {directory}")
        return script, interpreter, directory

    @staticmethod
    def _interpreter_command(configured: str) -> list[str]:
        if configured:
            executable = Path(configured).expanduser().resolve()
            if not executable.is_file():
                raise ValueError(f"Python executable was not found: {executable}")
            return [str(executable)]
        if not getattr(sys, "frozen", False):
            return [sys.executable]
        python = shutil.which("python") or shutil.which("python3")
        if python:
            return [python]
        launcher = shutil.which("py")
        if launcher:
            return [launcher, "-3"]
        raise ValueError(
            "Python was not found. Choose a Python executable in this task's settings."
        )

    @classmethod
    def _arguments(
        cls,
        config: Mapping[str, object],
        context: Mapping[str, str],
    ) -> list[str]:
        rendered = cls._render(str(config.get("arguments", "")), context).strip()
        if not rendered:
            return []
        values = shlex.split(rendered, posix=os.name != "nt")
        if os.name == "nt":
            values = [cls._strip_matching_quotes(value) for value in values]
        return values

    @staticmethod
    def _environment(trigger: TriggerEvent) -> dict[str, str]:
        environment = dict(os.environ)
        context = {str(key): str(value) for key, value in trigger.context.items()}
        generated = {
            "STREAMHOUSE_EVENT_ID": trigger.event_id,
            "STREAMHOUSE_TRIGGER_ID": trigger.trigger_id,
            "STREAMHOUSE_TRIGGER_SERVICE": trigger.service,
            "STREAMHOUSE_TRIGGER_TYPE": trigger.trigger_type,
            "STREAMHOUSE_TRIGGER_CONTEXT": json.dumps(
                context,
                ensure_ascii=False,
            ),
        }
        environment.update(generated)
        for key, value in context.items():
            safe_key = "".join(
                character if character.isalnum() else "_"
                for character in key.upper()
            ).strip("_")
            if safe_key:
                environment[f"STREAMHOUSE_{safe_key}"] = value
        return environment

    @staticmethod
    def _run_process(
        command: list[str],
        working_directory: Path,
        environment: Mapping[str, str],
        capture_output: bool,
        timeout_seconds: float,
        cancellation,
    ) -> tuple[int | None, bool, str, str]:
        # Files avoid pipe-buffer deadlocks and waiting for EOF on a handle
        # inherited by a grandchild. The worker only owns this specific child.
        with TemporaryFile() as stdout_file, TemporaryFile() as stderr_file:
            if cancellation is not None and cancellation.cancelled:
                raise TaskOperationCancelled(cancellation.reason)
            process = subprocess.Popen(
                command,
                cwd=str(working_directory),
                env=dict(environment),
                stdin=subprocess.DEVNULL,
                stdout=stdout_file if capture_output else None,
                stderr=stderr_file,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            deadline = monotonic() + timeout_seconds
            timed_out = False
            try:
                while process.poll() is None:
                    if cancellation is not None and cancellation.cancelled:
                        raise TaskOperationCancelled(cancellation.reason)
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    try:
                        process.wait(timeout=min(remaining, 0.1))
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    process.kill()
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired as error:
                        raise OSError("Python process cleanup could not be confirmed.") from error

            stdout_file.seek(0)
            stderr_file.seek(0)
            stdout = stdout_file.read().decode("utf-8", errors="replace").strip()
            stderr = stderr_file.read().decode("utf-8", errors="replace").strip()
            return process.returncode, timed_out, stdout, stderr

    def _finish_script(
        self, task, trigger, bridge_token, capture_output, timeout_seconds, outcome,
    ) -> TaskExecutionResult:
        exit_code, timed_out, stdout, stderr = outcome
        try:
            bridge, ordinary_stderr = parse_script_bridge(
                stderr,
                bridge_token,
            )
        except ValueError as error:
            return _result(task, False, str(error))
        output = "\n".join(
            value for value in (stdout, ordinary_stderr) if value
        )
        if not capture_output and ordinary_stderr:
            print(ordinary_stderr, file=sys.stderr)
        stop_on_failure = bool(task.config.get("stop_on_failure", True))
        if timed_out:
            detail = f"Python script timed out after {timeout_seconds:g} seconds."
            return _result(
                task,
                not stop_on_failure,
                self._with_output(detail, output if capture_output else ""),
            )

        bridge_error = self._apply_bridge(
            bridge,
            trigger,
            publish_outputs=exit_code == 0,
        )
        if bridge_error:
            return _result(task, False, bridge_error)
        succeeded = exit_code == 0 or not stop_on_failure
        detail = (
            "Python script completed successfully."
            if exit_code == 0
            else f"Python script exited with code {exit_code}."
        )
        if exit_code != 0 and not stop_on_failure:
            detail += " The routine will continue."
        return _result(
            task,
            succeeded,
            self._with_output(detail, output if capture_output else ""),
        )

    def _apply_bridge(
        self,
        bridge: ScriptBridgePayload | None,
        trigger: TriggerEvent,
        *,
        publish_outputs: bool,
    ) -> str:
        if bridge is None:
            return "Python script did not return its execution context."
        validated_outputs: list[tuple[str, str]] = []
        try:
            for name, value in bridge.outputs.items():
                if str(name).strip().casefold().startswith("automation."):
                    raise ValueError(
                        f"Invalid automation output name: {name}"
                    )
                validated_outputs.append(
                    (automation_output_name(name), value)
                )
        except ValueError as error:
            return str(error)
        for message in bridge.logs:
            try:
                self._log_writer(message)
            except Exception:
                Logger.warning(
                    "A Python script log message could not be written.",
                    source="SCRIPT",
                )
        if publish_outputs:
            if not isinstance(trigger.context, dict):
                return "Script execution context is no longer active"
            for name, value in validated_outputs:
                trigger.context[name] = VariableRegistry.display_value(value)
        return ""

    @staticmethod
    def _log_script_message(message: str) -> None:
        Logger.info(str(message), source="SCRIPT")

    @staticmethod
    def _start_background(
        command: list[str],
        working_directory: Path,
        environment: Mapping[str, str],
    ) -> int:
        process = subprocess.Popen(
            command,
            cwd=str(working_directory),
            env=dict(environment),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name != "nt",
        )
        return process.pid

    @classmethod
    def _with_output(cls, detail: str, output: str) -> str:
        if not output:
            return detail
        if len(output) > cls.MAX_OUTPUT_LENGTH:
            output = "… output truncated …\n" + output[-cls.MAX_OUTPUT_LENGTH :]
        return f"{detail}\n{output}"

    @staticmethod
    def _render(template: str, context: Mapping[str, str]) -> str:
        from products.hub.automation.variable_registry import render_placeholders

        return render_placeholders(template, context)

    @staticmethod
    def _strip_matching_quotes(value: str) -> str:
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            return value[1:-1]
        return value
