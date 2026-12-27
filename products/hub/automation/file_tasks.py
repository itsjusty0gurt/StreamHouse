from __future__ import annotations

import random
from pathlib import Path
from threading import Lock
from typing import Mapping, MutableMapping

from products.hub.automation.async_tasks import TaskOperation, TaskOperationCancelled, run_task_execution
from products.hub.automation.cancellation import current_cancellation
from products.hub.automation.models import TaskDefinition, TaskExecutionResult, TriggerEvent
from products.hub.automation.tasks import TaskRegistry
from products.hub.automation.variable_outputs import automation_output_name
from products.hub.automation.variable_registry import render_placeholders
from shared.streamhouse_runtime.paths import bound_data_profile


FILE_TASK_LABELS = {
    "core.file_read": "Core — Read text file",
    "core.file_random_line": "Core — Read random line",
    "core.file_specific_line": "Core — Read specific line",
    "core.file_write": "Core — Write text file",
    "core.path_exists": "Core — Check file or folder",
    "core.file_count_lines": "Core — Count file lines",
}
FILE_TASK_TYPES = frozenset(FILE_TASK_LABELS)
MAX_READ_BYTES = 10 * 1024 * 1024
_FILE_LOCKS = tuple(Lock() for _ in range(32))


def _result(
    task: TaskDefinition,
    succeeded: bool,
    detail: str,
) -> TaskExecutionResult:
    return TaskExecutionResult(task.task_id, task.task_type, succeeded, detail)


def _context(trigger: TriggerEvent) -> MutableMapping[str, str]:
    if not isinstance(trigger.context, MutableMapping):
        raise ValueError("This automation execution does not have a writable context.")
    return trigger.context


def _path(config: Mapping[str, object], context: Mapping[str, str]) -> str:
    rendered = render_placeholders(str(config.get("path", "")), context, strip_values=True).strip()
    if not rendered:
        raise ValueError("Choose a file or folder path.")
    return rendered


async def _file_io(raw_path, operation):
    """Workers handle external files; never give them raw access to the active profile."""
    profile = bound_data_profile()
    cancellation = current_cancellation()

    def work():
        path = Path(raw_path).expanduser().resolve()
        if profile is not None and path.is_relative_to(profile):
            return path, None
        # Preserve serialization for aliases of the same resolved file.
        with _FILE_LOCKS[hash(path) % len(_FILE_LOCKS)]:
            if cancellation is not None and cancellation.cancelled:
                raise TaskOperationCancelled(cancellation.reason)
            return None, operation(path)

    owner_path, result = await TaskOperation(work)
    # Existing owner path: delivery remains behind the publication/cache barrier.
    return operation(owner_path) if owner_path is not None else result


class _FileTask:
    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        return run_task_execution(self.execute_resumable(task, trigger))


def _variable(config: Mapping[str, object]) -> str:
    return automation_output_name(config.get("variable", ""))


def _read_text(path: Path) -> str:
    if not path.is_file():
        raise ValueError(f"Text file was not found: {path}")
    with path.open("rb") as source:
        data = source.read(MAX_READ_BYTES + 1)
    if len(data) > MAX_READ_BYTES:
        raise ValueError("Text files used by automation must be 10 MB or smaller.")
    return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def _lines(text: str, ignore_blank: bool) -> list[str]:
    lines = text.splitlines()
    if ignore_blank:
        lines = [line for line in lines if line.strip()]
    return lines


def _failure(task: TaskDefinition, error: Exception) -> TaskExecutionResult:
    stop = bool(task.config.get("stop_on_failure", True))
    detail = str(error)
    if not stop:
        detail += " The routine will continue."
    return _result(task, stop is False, detail)


class ReadTextFileTask(_FileTask):
    task_type = "core.file_read"

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            context = _context(trigger)
            path = _path(task.config, context)
            variable = _variable(task.config)
            trim = bool(task.config.get("trim", False))

            def read(path):
                value = _read_text(path)
                return value.strip() if trim else value

            value = await _file_io(path, read)
            value = render_placeholders(value, context)
            context[variable] = value
            return _result(task, True, f'Read {len(value)} character(s) into "{variable}".')
        except (OSError, TypeError, ValueError, UnicodeError) as error:
            return _failure(task, error)


class ReadRandomLineTask(_FileTask):
    task_type = "core.file_random_line"

    def __init__(self, rng: random.Random | None = None) -> None:
        self.rng = rng or random.Random()

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            context = _context(trigger)
            path = _path(task.config, context)
            variable = _variable(task.config)
            ignore_blank = bool(task.config.get("ignore_blank_lines", True))
            lines = await _file_io(path, lambda path: _lines(_read_text(path), ignore_blank))
            if not lines:
                raise ValueError("The text file has no eligible lines.")
            value = render_placeholders(self.rng.choice(lines), context)
            context[variable] = value
            return _result(task, True, f'Read a random line into "{variable}".')
        except (OSError, TypeError, ValueError, UnicodeError) as error:
            return _failure(task, error)


class ReadSpecificLineTask(_FileTask):
    task_type = "core.file_specific_line"

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            context = _context(trigger)
            path = _path(task.config, context)
            variable = _variable(task.config)
            rendered_line = render_placeholders(
                str(task.config.get("line_number", "1")), context
            ).strip()
            line_number = int(rendered_line)
            if line_number < 1:
                raise ValueError("Line numbers start at 1.")
            ignore_blank = bool(task.config.get("ignore_blank_lines", False))

            def read(path):
                lines = _lines(_read_text(path), ignore_blank)
                if line_number > len(lines):
                    raise ValueError(
                        f"Line {line_number} does not exist; the file has {len(lines)} line(s)."
                    )
                return lines[line_number - 1]

            context[variable] = render_placeholders(await _file_io(path, read), context)
            return _result(task, True, f'Read line {line_number} into "{variable}".')
        except (OSError, TypeError, ValueError, UnicodeError) as error:
            return _failure(task, error)


class WriteTextFileTask(_FileTask):
    task_type = "core.file_write"

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            context = _context(trigger)
            path = _path(task.config, context)
            mode = str(task.config.get("mode", "append")).strip().casefold()
            if mode not in {"append", "overwrite"}:
                raise ValueError("Choose append or overwrite mode.")
            create_folders = bool(task.config.get("create_folders", False))
            text = render_placeholders(str(task.config.get("text", "")), context, strip_values=True)
            if bool(task.config.get("add_newline", True)):
                text += "\n"
            def write(path):
                if create_folders:
                    path.parent.mkdir(parents=True, exist_ok=True)
                if not path.parent.is_dir():
                    raise ValueError(f"Parent folder was not found: {path.parent}")
                with path.open("a" if mode == "append" else "w", encoding="utf-8") as output:
                    output.write(text)
                return path.name

            name = await _file_io(path, write)
            action = "Appended to" if mode == "append" else "Wrote"
            return _result(task, True, f"{action} {name}.")
        except (OSError, TypeError, ValueError, UnicodeError) as error:
            return _failure(task, error)


class PathExistsTask(_FileTask):
    task_type = "core.path_exists"

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            context = _context(trigger)
            path = _path(task.config, context)
            variable = _variable(task.config)
            path_type = str(task.config.get("path_type", "either")).strip().casefold()
            checks = {
                "file": Path.is_file,
                "folder": Path.is_dir,
                "either": Path.exists,
            }
            if path_type not in checks:
                raise ValueError("Choose file, folder, or either path type.")
            exists = await _file_io(path, checks[path_type])
            context[variable] = "true" if exists else "false"
            return _result(
                task,
                True,
                f'Path check stored {str(exists).lower()} in "{variable}".',
            )
        except (OSError, TypeError, ValueError) as error:
            return _failure(task, error)


class CountFileLinesTask(_FileTask):
    task_type = "core.file_count_lines"

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        try:
            context = _context(trigger)
            path = _path(task.config, context)
            variable = _variable(task.config)
            ignore_blank = bool(task.config.get("ignore_blank_lines", False))
            count = await _file_io(path, lambda path: len(_lines(_read_text(path), ignore_blank)))
            context[variable] = str(count)
            return _result(task, True, f'Stored {count} line(s) in "{variable}".')
        except (OSError, TypeError, ValueError, UnicodeError) as error:
            return _failure(task, error)


def register_file_tasks(registry: TaskRegistry) -> None:
    registry.register(ReadTextFileTask())
    registry.register(ReadRandomLineTask())
    registry.register(ReadSpecificLineTask())
    registry.register(WriteTextFileTask())
    registry.register(PathExistsTask())
    registry.register(CountFileLinesTask())
