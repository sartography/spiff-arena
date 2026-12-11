"""Schedules for process models whose primary process starts with a cycle timer, such as "R/2026-11-09T00:00:00Z/P1D".

The process model caches keep one ProcessModelScheduleModel row per such model in step with its files
(sync_process_model_schedules). A background job starts one process instance at each run time
(BackgroundProcessingService.do_start_scheduled_process_model_runs). Runs fall on the expression's own times:
start, start + interval, start + 2 * interval, and so on. A run time that passes while the backend is down, or
while an earlier run of the model is still in progress (ProcessInstanceModel.active_statuses), is skipped.

Scheduled runs are started as the system user (spiff_system_user). Grant that user, in the permissions yaml, what
scheduled models need, such as /can-run-privileged-script/<script>. Starting a model by hand runs it once, as the
person who started it, and does not change its schedule.
"""

import math
import os
import re
import time
from collections.abc import Iterable

from SpiffWorkflow.bpmn.specs.event_definitions.timer import TimerEventDefinition  # type: ignore
from sqlalchemy.exc import IntegrityError

from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_model_schedule import ProcessModelScheduleModel
from spiffworkflow_backend.models.reference_cache import START_TIMER_CYCLES_PROPERTY
from spiffworkflow_backend.models.reference_cache import Reference
from spiffworkflow_backend.services.file_system_service import FileSystemService
from spiffworkflow_backend.services.process_instance_script_engine import CustomBpmnScriptEngine
from spiffworkflow_backend.services.process_model_service import ProcessModelService


class ProcessModelScheduleError(Exception):
    pass


class ProcessModelScheduleService:
    _engine: CustomBpmnScriptEngine | None = None

    @classmethod
    def cycle_expressions_by_process_model(
        cls, references: Iterable[Reference]
    ) -> tuple[dict[str, str | None], list[tuple[str, str]]]:
        """Map each process model whose primary process has a cycle timer to the timer's expression.

        Also returns (process model, error) for models whose primary process is defined in more than one file, which
        cannot run (their files do not parse together), or has more than one cycle timer start event, which cannot be
        one schedule. Such a model maps to None: no schedule.
        Models without a cycle timer are left out; a full refresh removes their schedules.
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
                if len(cycles) == 1:
                    expressions[ref.relative_location] = cycles[0]
                elif len(cycles) > 1:
                    # Saving such a file is refused (SpecFileService), but one can arrive through git.
                    expressions[ref.relative_location] = None
                    failures.append(
                        (
                            ref.relative_location,
                            f"Not scheduling its runs: its primary process has {len(cycles)} start events with a cycle"
                            f" timer ({', '.join(cycles)}), and a process model can run on only one schedule",
                        )
                    )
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

        For a full refresh, pass the process models it read: the schedules of models that are not in expressions are
        removed too, except that of a model the refresh did not read but which exists now, since it was added while
        the refresh ran and a save has already scheduled it.
        Models named in unparsed (a model id, or a path in it), whose files did not parse, keep their schedules as
        they are.
        A full refresh also passes files_changed_since, the time it started reading the files. A model whose files
        changed since then was saved while it ran, and the save synced the model's schedule from the newer files, so
        the refresh leaves that schedule alone rather than write back what it read before the save.
        Returns (process model, error) for expressions that could not be scheduled; their schedules are removed.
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
            # Checked only before a change, so a refresh reads the files' times only of models it would change.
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

        A save writes the model's files (a bpmn file, or process_model.json for its primary file) before it syncs the
        model's schedule. Adding or removing a file changes the directory's time.
        """
        path = FileSystemService.full_path_from_id(process_model_identifier)
        try:
            with os.scandir(path) as entries:
                times = [os.stat(path).st_mtime] + [entry.stat().st_mtime for entry in entries if entry.is_file()]
        except FileNotFoundError:
            # Deleted, or moved away: the delete or move has already removed or renamed its schedule.
            return False
        return max(times) >= since

    @classmethod
    def parse_cycle(cls, expression: str) -> tuple[int | None, int, int]:
        """Evaluate a timeCycle expression and return (max runs or None, start in epoch seconds, interval in seconds)."""
        evaluated = cls._script_engine().environment.evaluate(expression, {})
        if not isinstance(evaluated, str):
            raise ProcessModelScheduleError(f"it evaluates to {evaluated!r}, not a string")
        repetitions, start, duration = TimerEventDefinition.parse_iso_recurring_interval(cls._utc_offset_for_z(evaluated))
        interval_in_seconds = int(duration.total_seconds())
        if interval_in_seconds <= 0:
            raise ProcessModelScheduleError("its duration is not positive")
        # The parser gives -1 for a timer with no repetition count ("R/..."), which repeats forever.
        max_runs = None if repetitions == -1 else repetitions
        return max_runs, int(start.timestamp()), interval_in_seconds

    @classmethod
    def _utc_offset_for_z(cls, expression: str) -> str:
        """Write a time's Z suffix as +00:00 (2026-11-09T00:00:00Z -> 2026-11-09T00:00:00+00:00).

        The parser reads times with datetime.fromisoformat, which reads a Z only from Python 3.11 on. A Z follows the
        last digit of a time and ends its part of the expression (parts are split by / or --); a duration such as
        PT1H has no digit before its end.
        """
        return re.sub(r"(\d)[Zz](?=/|--|$)", r"\1+00:00", expression)

    @classmethod
    def _script_engine(cls) -> CustomBpmnScriptEngine:
        if cls._engine is None:
            cls._engine = CustomBpmnScriptEngine()
        return cls._engine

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

        The scheduler moves a schedule on with this, not next_run_at: when a poll lands exactly on a run time,
        next_run_at would return that same run time, which would leave the schedule due and start that run twice.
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
        # Nothing was at the destination before the move, so any schedule there is stale (its model is gone and no
        # full refresh has run since). Remove it so the renamed rows do not collide with it.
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
