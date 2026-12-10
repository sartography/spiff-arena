"""Schedules for process models whose primary process starts with a cycle timer, such as "R/2026-11-09T00:00:00Z/P1D".

The process model caches keep one ProcessModelScheduleModel row per such model in step with its files
(sync_process_model_schedules). A background job starts one process instance at each run time
(BackgroundProcessingService.do_start_scheduled_process_model_runs). Runs fall on the expression's own times:
start, start + interval, start + 2 * interval, and so on. A run time that passes while the backend is down, or
while an earlier run of the model is still queued or running, is skipped.

Scheduled runs are started as the system user (spiff_system_user). Grant that user, in the permissions yaml, what
scheduled models need, such as /can-run-privileged-script/<script>. Starting a model by hand runs it once, as the
person who started it, and does not change its schedule.
"""

import math
import time
from collections.abc import Iterable

from SpiffWorkflow.bpmn.specs.event_definitions.timer import TimerEventDefinition  # type: ignore
from sqlalchemy.exc import IntegrityError

from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_instance import ProcessInstanceStatus
from spiffworkflow_backend.models.process_model_schedule import ProcessModelScheduleModel
from spiffworkflow_backend.models.reference_cache import Reference
from spiffworkflow_backend.services.process_instance_script_engine import CustomBpmnScriptEngine

START_TIMER_CYCLE_PROPERTY = "start_timer_cycle"
# A run of the model in one of these keeps the next run time from starting another.
UNFINISHED_STATUSES = [ProcessInstanceStatus.not_started.value, ProcessInstanceStatus.running.value]


class ProcessModelScheduleError(Exception):
    pass


class ProcessModelScheduleService:
    _engine: CustomBpmnScriptEngine | None = None

    @classmethod
    def cycle_expressions_by_process_model(
        cls, references: Iterable[Reference]
    ) -> tuple[dict[str, str | None], list[tuple[str, str]]]:
        """Map each process model in the references to its primary process's cycle timer expression, or None.

        Also returns (process model, error) for models whose primary process is defined in more than one file.
        Such a model cannot run (its files do not parse together), so it gets no schedule.
        """
        expressions: dict[str, str | None] = {}
        primary_files: dict[str, list[str]] = {}
        for ref in references:
            if ref.type != "process":
                continue
            expressions.setdefault(ref.relative_location, None)
            if ref.prop_is_true("is_primary"):
                primary_files.setdefault(ref.relative_location, []).append(ref.file_name)
                if ref.properties.get(START_TIMER_CYCLE_PROPERTY):
                    expressions[ref.relative_location] = ref.properties[START_TIMER_CYCLE_PROPERTY]
        failures = []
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
        cls, expressions: dict[str, str | None], remove_others: bool = False, unparsed: Iterable[str] = ()
    ) -> list[tuple[str, str]]:
        """Create, update or remove schedules so they match the given models' cycle timer expressions.

        With remove_others, also remove the schedules of models that are not in expressions (a full refresh).
        Models named in unparsed (a model id, or a path in it), whose files did not parse, keep their schedules as
        they are.
        Returns (process model, error) for expressions that could not be scheduled; their schedules are removed.
        """
        unparsed = list(unparsed)
        try:
            return cls._sync_process_model_schedules(expressions, remove_others, unparsed)
        except IntegrityError:
            # Another sync created the same model's schedule first. Its rows are visible now, so this one updates them.
            db.session.rollback()
            return cls._sync_process_model_schedules(expressions, remove_others, unparsed)

    @classmethod
    def _sync_process_model_schedules(
        cls, expressions: dict[str, str | None], remove_others: bool, unparsed: list[str]
    ) -> list[tuple[str, str]]:

        def is_unparsed(process_model_identifier: str) -> bool:
            return any(item == process_model_identifier or item.startswith(f"{process_model_identifier}/") for item in unparsed)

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
                if schedule is not None:
                    db.session.delete(schedule)
                continue
            if schedule is not None and schedule.bpmn_timer_expression == expression:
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
        if remove_others:
            for schedule in schedules.values():
                db.session.delete(schedule)
        db.session.commit()
        return failures

    @classmethod
    def parse_cycle(cls, expression: str) -> tuple[int | None, int, int]:
        """Evaluate a timeCycle expression and return (max runs or None, start in epoch seconds, interval in seconds)."""
        evaluated = cls._script_engine().environment.evaluate(expression, {})
        if not isinstance(evaluated, str):
            raise ProcessModelScheduleError(f"it evaluates to {evaluated!r}, not a string")
        repetitions, start, duration = TimerEventDefinition.parse_iso_recurring_interval(evaluated)
        interval_in_seconds = int(duration.total_seconds())
        if interval_in_seconds <= 0:
            raise ProcessModelScheduleError("its duration is not positive")
        # The parser gives -1 for a timer with no repetition count ("R/..."), which repeats forever.
        max_runs = None if repetitions == -1 else repetitions
        return max_runs, int(start.timestamp()), interval_in_seconds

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
        for schedule in cls._schedules_under(original_identifier):
            schedule.process_model_identifier = new_identifier + schedule.process_model_identifier[len(original_identifier) :]
            db.session.add(schedule)
        db.session.commit()
