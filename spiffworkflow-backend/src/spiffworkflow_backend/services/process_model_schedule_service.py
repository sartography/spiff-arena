"""Schedules for process models whose primary process starts with a cycle timer, such as "R/2026-11-09T00:00:00Z/P1D".

The process model caches keep the schedules in step with the files (sync_process_model_schedules), and
BackgroundProcessingService.do_start_scheduled_process_model_runs starts a process instance, as spiff_system_user,
at each run time. Run times that pass while the backend is down or an earlier run is unfinished are skipped.
User-facing rules: docs/reference/bpmn/timer_events.md.
"""

import ast
import math
import os
import re
import time
from collections.abc import Iterable

from SpiffWorkflow.bpmn.specs.event_definitions.timer import TimerEventDefinition  # type: ignore
from sqlalchemy.exc import IntegrityError

from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_model_schedule import ProcessModelScheduleModel
from spiffworkflow_backend.models.reference_cache import PLAIN_START_EVENTS_PROPERTY
from spiffworkflow_backend.models.reference_cache import START_TIMER_CYCLES_PROPERTY
from spiffworkflow_backend.models.reference_cache import Reference
from spiffworkflow_backend.services.file_system_service import FileSystemService
from spiffworkflow_backend.services.process_model_service import ProcessModelService

MAX_INT32 = 2**31 - 1


class ProcessModelScheduleError(Exception):
    pass


class ProcessModelScheduleService:
    @classmethod
    def cycle_expressions_by_process_model(
        cls, references: Iterable[Reference]
    ) -> tuple[dict[str, str | None], list[tuple[str, str]]]:
        """Map each process model whose primary process has a cycle timer to the timer's expression.

        A model whose primary process is defined in more than one file, or has more than one cycle timer, maps to None
        (no schedule) and is returned as a (process model, error) failure. Models without a cycle timer are left out.
        """
        expressions: dict[str, str | None] = {}
        primary_files: dict[str, list[str]] = {}
        failures: list[tuple[str, str]] = []
        for ref in references:
            if ref.type != "process":
                continue
            if ref.prop_is_true("is_primary"):
                primary_files.setdefault(ref.relative_location, []).append(ref.file_name)
                cycles = ref.properties.get(START_TIMER_CYCLES_PROPERTY) or []
                problem = cls.schedule_problem(ref)
                if problem is not None:
                    # Saving such a file is refused, but one can arrive through git.
                    expressions[ref.relative_location] = None
                    failures.append((ref.relative_location, f"Not scheduling its runs: its primary process {problem}"))
                elif cycles:
                    expressions[ref.relative_location] = cycles[0]
        for process_model_identifier, file_names in primary_files.items():
            if len(file_names) > 1:
                expressions[process_model_identifier] = None
                failures.append(
                    (
                        process_model_identifier,
                        "Not scheduling its runs: its primary process is defined in more than one file"
                        f" ({', '.join(sorted(file_names))})",
                    )
                )
        return expressions, failures

    @classmethod
    def sync_process_model_schedules(
        cls,
        expressions: dict[str, str | None],
        full_refresh_read: Iterable[str] | None = None,
        unparsed: Iterable[str] = (),
        files_changed_since: float | None = None,
    ) -> list[tuple[str, str]]:
        """Create, update or remove schedules so they match the given models' cycle timer expressions.

        A full refresh passes the models it read (full_refresh_read), and other schedules are removed too, and the time
        it started reading (files_changed_since). It leaves alone models added or saved since then: those saves have
        already synced them from newer files. Models in unparsed (an id, or a path in one) keep their schedules.
        Returns (process model, error) for expressions that cannot be scheduled; their schedules are removed.
        """
        unparsed = list(unparsed)
        try:
            return cls._sync_process_model_schedules(expressions, full_refresh_read, unparsed, files_changed_since)
        except IntegrityError:
            # Another sync created the same model's schedule first. Its rows are visible now, so this one updates them.
            db.session.rollback()
            return cls._sync_process_model_schedules(expressions, full_refresh_read, unparsed, files_changed_since)

    @classmethod
    def _sync_process_model_schedules(
        cls,
        expressions: dict[str, str | None],
        full_refresh_read: Iterable[str] | None,
        unparsed: list[str],
        files_changed_since: float | None,
    ) -> list[tuple[str, str]]:

        def is_unparsed(process_model_identifier: str) -> bool:
            return any(item == process_model_identifier or item.startswith(f"{process_model_identifier}/") for item in unparsed)

        def saved_during_refresh(process_model_identifier: str) -> bool:
            # Called only before a change, so the files of unchanged models are not read.
            return files_changed_since is not None and cls._files_changed_since(process_model_identifier, files_changed_since)

        failures: list[tuple[str, str]] = []
        schedules = {
            schedule.process_model_identifier: schedule
            for schedule in ProcessModelScheduleModel.query.all()
            if not is_unparsed(schedule.process_model_identifier)
        }
        now = round(time.time())
        for process_model_identifier, expression in expressions.items():
            if is_unparsed(process_model_identifier):
                continue
            schedule = schedules.pop(process_model_identifier, None)
            if expression is None:
                if schedule is not None and not saved_during_refresh(process_model_identifier):
                    db.session.delete(schedule)
                continue
            if schedule is not None and schedule.bpmn_timer_expression == expression:
                continue
            if saved_during_refresh(process_model_identifier):
                continue
            if full_refresh_read is not None and not ProcessModelService.is_process_model_identifier(process_model_identifier):
                # Deleted or moved after the refresh read it.
                if schedule is not None:
                    db.session.delete(schedule)
                continue
            try:
                max_runs, start_at, interval = cls.parse_cycle(expression)
            except Exception as exception:
                failures.append((process_model_identifier, f"Cannot schedule the cycle timer {expression}: {exception}"))
                if schedule is not None:
                    db.session.delete(schedule)
                continue
            if schedule is None:
                schedule = ProcessModelScheduleModel(process_model_identifier=process_model_identifier)
            schedule.bpmn_timer_expression = expression
            schedule.max_runs = max_runs
            schedule.timer_start_at_in_seconds = start_at
            schedule.interval_in_seconds = interval
            schedule.next_run_at_in_seconds = cls.next_run_at(schedule, now)
            db.session.add(schedule)
        if full_refresh_read is not None:
            read = set(full_refresh_read)
            for process_model_identifier, schedule in schedules.items():
                added_during_refresh = process_model_identifier not in read and ProcessModelService.is_process_model_identifier(
                    process_model_identifier
                )
                if not added_during_refresh and not saved_during_refresh(process_model_identifier):
                    db.session.delete(schedule)
        db.session.commit()
        return failures

    @classmethod
    def _files_changed_since(cls, process_model_identifier: str, since: float) -> bool:
        """Whether a file of the process model was written, added or removed at or after the given time.

        A save writes the files before it syncs the schedule.
        """
        path = FileSystemService.full_path_from_id(process_model_identifier)
        try:
            with os.scandir(path) as entries:
                times = [os.stat(path).st_mtime] + [entry.stat().st_mtime for entry in entries if entry.is_file()]
        except FileNotFoundError:
            # Deleted or moved: that route has already removed or renamed the schedule.
            return False
        return max(times) >= since

    @classmethod
    def schedule_problem(cls, primary: Reference) -> str | None:
        """Why the runs of this primary process cannot be scheduled, or None if they can (or it has no cycle timer)."""
        cycles = primary.properties.get(START_TIMER_CYCLES_PROPERTY) or []
        if len(cycles) > 1:
            return (
                f"has {len(cycles)} start events with a cycle timer ({', '.join(cycles)}). A process model can run on only"
                " one schedule, so its primary process may have at most one"
            )
        plain_starts = primary.properties.get(PLAIN_START_EVENTS_PROPERTY) or []
        if cycles and plain_starts:
            # A scheduled run would start from it, and the timer's branch would never run.
            return (
                f"has a start event with a cycle timer and one with no trigger ({', '.join(plain_starts)})."
                " A scheduled run would take the one with no trigger, so the primary process may not have both"
            )
        return None

    @classmethod
    def parse_cycle(cls, expression: str) -> tuple[int | None, int, int]:
        """Read a quoted timeCycle value and return (max runs or None, start in epoch seconds, interval in seconds)."""
        # A literal, never evaluated: whoever can edit a model must not run code by saving it.
        try:
            evaluated = ast.literal_eval(expression.strip())
        except (SyntaxError, ValueError) as exception:
            raise ProcessModelScheduleError('it is not a quoted value, such as "R/2026-11-09T00:00:00Z/P1D"') from exception
        if not isinstance(evaluated, str):
            raise ProcessModelScheduleError(f"it is {evaluated!r}, not a string")
        repetitions, start, duration = TimerEventDefinition.parse_iso_recurring_interval(cls._utc_offset_for_z(evaluated))
        if duration.total_seconds() != int(duration.total_seconds()):
            # Stored in whole seconds: a fraction would make the runs drift from the written times.
            raise ProcessModelScheduleError("its duration is not a whole number of seconds")
        interval_in_seconds = int(duration.total_seconds())
        if interval_in_seconds <= 0:
            raise ProcessModelScheduleError("its duration is not positive")
        # The parser gives -1 for a timer with no repetition count ("R/..."), which repeats forever.
        max_runs = None if repetitions == -1 else repetitions
        # Both are stored in 32-bit columns.
        if interval_in_seconds > MAX_INT32:
            raise ProcessModelScheduleError(f"its duration is longer than {MAX_INT32} seconds")
        if max_runs is not None and max_runs > MAX_INT32:
            raise ProcessModelScheduleError(f"it repeats more than {MAX_INT32} times")
        return max_runs, int(start.timestamp()), interval_in_seconds

    @classmethod
    def _utc_offset_for_z(cls, expression: str) -> str:
        """Write a time's Z suffix as +00:00: datetime.fromisoformat reads a lowercase z only from Python 3.12 on."""
        return re.sub(r"(\d)[Zz](?=/|--|$)", r"\1+00:00", expression)

    @classmethod
    def next_run_at(cls, schedule: ProcessModelScheduleModel, at_or_after: int) -> int | None:
        """The first run time of the schedule at or after the given time, or None if the cycle has no runs left."""
        start_at = schedule.timer_start_at_in_seconds
        if start_at is None:
            return None
        run_index = max(0, math.ceil((at_or_after - start_at) / schedule.interval_in_seconds))
        if schedule.max_runs is not None and run_index >= schedule.max_runs:
            return None
        return start_at + run_index * schedule.interval_in_seconds

    @classmethod
    def next_run_after(cls, schedule: ProcessModelScheduleModel, after: int) -> int | None:
        """The first run time of the schedule strictly after the given time, or None if the cycle has no runs left.

        The scheduler uses this: next_run_at, at exactly a run time, returns that run time, which would start it twice.
        """
        return cls.next_run_at(schedule, after + 1)

    @classmethod
    def _schedules_under(cls, identifier: str) -> list[ProcessModelScheduleModel]:
        """The schedule of the process model with this identifier, or of every process model in the group."""
        schedules: list[ProcessModelScheduleModel] = ProcessModelScheduleModel.query.filter(
            (ProcessModelScheduleModel.process_model_identifier == identifier)
            | (ProcessModelScheduleModel.process_model_identifier.startswith(f"{identifier}/", autoescape=True))  # type: ignore
        ).all()
        return schedules

    @classmethod
    def remove_schedules(cls, identifier: str) -> None:
        """Remove the schedules of a deleted process model, or of every process model in a deleted group."""
        for schedule in cls._schedules_under(identifier):
            db.session.delete(schedule)

    @classmethod
    def move_schedules(cls, original_identifier: str, new_identifier: str) -> None:
        """Keep the schedules, and their next run times, of a process model or group that moved."""
        # A schedule already at the destination is stale (its model is gone), so remove it before renaming.
        moving = cls._schedules_under(original_identifier)
        moving_ids = {schedule.id for schedule in moving}
        for stale in cls._schedules_under(new_identifier):
            if stale.id not in moving_ids:
                db.session.delete(stale)
        db.session.flush()
        for schedule in moving:
            schedule.process_model_identifier = new_identifier + schedule.process_model_identifier[len(original_identifier) :]
            db.session.add(schedule)
        db.session.commit()
