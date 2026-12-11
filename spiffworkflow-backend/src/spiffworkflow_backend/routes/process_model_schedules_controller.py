import flask.wrappers
from flask import jsonify
from flask import make_response

from spiffworkflow_backend.exceptions.process_entity_not_found_error import ProcessEntityNotFoundError
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.models.process_model_schedule import ProcessModelScheduleModel
from spiffworkflow_backend.services.process_model_service import ProcessModelService


def process_model_schedule_list() -> flask.wrappers.Response:
    """The process models that cycle timer start events schedule, with their next run, soonest first."""
    schedules = (
        ProcessModelScheduleModel.query.filter(ProcessModelScheduleModel.next_run_at_in_seconds.is_not(None))  # type: ignore
        .order_by(ProcessModelScheduleModel.next_run_at_in_seconds, ProcessModelScheduleModel.process_model_identifier)
        .all()
    )
    results = []
    for schedule in schedules:
        try:
            display_name = ProcessModelService.get_process_model(schedule.process_model_identifier).display_name
        except ProcessEntityNotFoundError:
            display_name = None
        last_run = (
            ProcessInstanceModel.query.filter_by(process_model_identifier=schedule.process_model_identifier)
            .order_by(ProcessInstanceModel.id.desc())  # type: ignore
            .first()
        )
        results.append(
            {
                "process_model_identifier": schedule.process_model_identifier,
                "process_model_display_name": display_name,
                "bpmn_timer_expression": schedule.bpmn_timer_expression,
                "max_runs": schedule.max_runs,
                "interval_in_seconds": schedule.interval_in_seconds,
                "next_run_at_in_seconds": schedule.next_run_at_in_seconds,
                "last_process_instance": (
                    {
                        # The guid when SPIFFWORKFLOW_BACKEND_HIDE_NUMERIC_PROCESS_INSTANCE_IDS is on, as elsewhere.
                        "id": last_run.external_id,
                        "status": last_run.status,
                        "start_in_seconds": last_run.start_in_seconds,
                    }
                    if last_run is not None
                    else None
                ),
            }
        )
    return make_response(jsonify({"results": results}), 200)
