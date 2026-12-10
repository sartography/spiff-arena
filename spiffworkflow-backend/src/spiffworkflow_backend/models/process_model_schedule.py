from dataclasses import dataclass

from spiffworkflow_backend.models.db import SpiffworkflowBaseDBModel
from spiffworkflow_backend.models.db import db


@dataclass
class ProcessModelScheduleModel(SpiffworkflowBaseDBModel):
    """The schedule of a process model whose primary process has a cycle timer start event.

    The process model caches keep one row per such model in step with its files, and a background job starts a
    process instance at each run time (ProcessModelScheduleService).

    A timer whose runs are used up (R3/..., three runs ago) keeps its row with no next run: the scheduler and the
    list ignore it, and a changed timer recomputes it.

    Its timestamp columns are 64-bit, unlike older tables', so they work after January 2038.
    """

    __tablename__ = "process_model_schedule"

    id: int = db.Column(db.Integer, primary_key=True)
    process_model_identifier: str = db.Column(db.String(255), nullable=False, index=True, unique=True)
    # The timeCycle expression as written in the model, e.g. "R/2026-11-09T00:00:00Z/P1D".
    bpmn_timer_expression: str | None = db.Column(db.Text)
    # The number of runs the timer allows, counted from timer_start_at_in_seconds (5 for "R5/..."). None repeats forever.
    max_runs: int | None = db.Column(db.Integer)
    # The start time in the timer expression (for "R/2026-11-09T00:00:00Z/P1D", 2026-11-09 00:00 UTC). Run times fall
    # on it plus whole intervals; those already past when the schedule is made are skipped.
    timer_start_at_in_seconds: int | None = db.Column(db.BigInteger)
    # The time between runs (86400 for P1D).
    interval_in_seconds: int = db.Column(db.Integer)
    # None when the cycle has no runs left.
    next_run_at_in_seconds: int | None = db.Column(db.BigInteger, index=True)
    updated_at_in_seconds: int = db.Column(db.BigInteger)
    created_at_in_seconds: int = db.Column(db.BigInteger)
