from collections.abc import Iterator
from typing import Any

import pytest
from flask.app import Flask
from starlette.testclient import TestClient

import spiffworkflow_backend.scripts.script as script_module
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.models.process_instance import ProcessInstanceStatus
from spiffworkflow_backend.models.script_attributes_context import ScriptAttributesContext
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.routes.tasks_controller import _dequeued_interstitial_stream
from spiffworkflow_backend.scripts.script import Script
from spiffworkflow_backend.services.process_instance_runtime import ProcessInstanceRuntime
from spiffworkflow_backend.services.process_instance_service import ProcessInstanceService
from spiffworkflow_backend.services.workflow_execution_service import WorkflowExecutionServiceError
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec

# What each script in milestone_timing.bpmn should see: always the most recent milestone.
EXPECTED_MILESTONES = {
    "m_script_after_first": "FirstFormDone",
    "m_form_two_pre": "FirstFormDone",
    "m_form_two_post": "FirstFormDone",
    "m_script_after_second": "SecondFormDone",
    "m_form_three_pre": "ThirdMilestone",
}


@pytest.fixture
def last_milestone_script() -> Iterator[None]:
    """A script shaped like the global script in Turku's example model: it queries ProcessInstanceModel by id."""

    class LastMilestone(Script):
        @staticmethod
        def requires_privileged_permissions() -> bool:
            return False

        def get_description(self) -> str:
            return "test-only: returns process_instance.last_milestone_bpmn_name"

        def run(self, script_attributes_context: ScriptAttributesContext, *_args: Any, **kwargs: Any) -> Any:
            process_instance = ProcessInstanceModel.query.filter_by(id=script_attributes_context.process_instance_id).first()
            if process_instance is None:
                return None
            return process_instance.last_milestone_bpmn_name

    script_module.SCRIPT_SUB_CLASSES = None
    try:
        yield
    finally:
        script_module.SCRIPT_SUB_CLASSES = None


class TestMilestoneTiming(BaseTest):
    """sartography/tasks#1: scripts, including pre-scripts of the next task, should see the milestone just reached."""

    def _observed(self, process_instance: ProcessInstanceModel) -> dict[str, Any]:
        data = ProcessInstanceRuntime(process_instance).get_data()
        return {key: data.get(key) for key in data if key.startswith("m_")}

    def test_milestones_seen_by_scripts_when_completing_in_process(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        last_milestone_script: None,
    ) -> None:
        process_model = load_test_spec(
            process_model_id="test_group/milestone-timing",
            bpmn_file_name="milestone_timing.bpmn",
            process_model_source_directory="milestone-timing",
        )
        process_instance = self.create_process_instance_from_process_model(process_model=process_model)
        runtime = ProcessInstanceRuntime(process_instance)
        runtime.do_engine_steps(save=True)

        for _ in range(3):
            human_task = process_instance.active_human_tasks[0]
            spiff_task = runtime.get_task_by_guid(human_task.task_id)
            ProcessInstanceService.complete_form_task(runtime, spiff_task, {}, process_instance.process_initiator, human_task)

        assert process_instance.status == ProcessInstanceStatus.complete.value
        observed = self._observed(process_instance)
        assert observed == EXPECTED_MILESTONES

    def test_milestones_seen_by_scripts_when_submitting_through_api(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
        last_milestone_script: None,
    ) -> None:
        headers = self.logged_in_headers(with_super_admin_user)
        _, instance_id = self.create_and_run_process_instance(
            client,
            with_super_admin_user,
            process_group_id="test_group",
            process_model_id="milestone-timing",
            bpmn_file_name="milestone_timing.bpmn",
            bpmn_file_location="milestone-timing",
        )
        _dequeued_interstitial_stream(instance_id)

        for _ in range(3):
            instance = ProcessInstanceModel.query.filter_by(id=instance_id).first()
            assert instance is not None
            task_id = instance.active_human_tasks[0].task_id
            response = client.put(f"/v1.0/tasks/{instance_id}/{task_id}", headers=headers, json={})
            assert response.status_code == 200, response.text
            _dequeued_interstitial_stream(instance_id)

        instance = ProcessInstanceModel.query.filter_by(id=instance_id).first()
        assert instance is not None
        assert instance.status == ProcessInstanceStatus.complete.value
        observed = self._observed(instance)
        assert observed == EXPECTED_MILESTONES

    def test_milestone_is_not_recorded_when_its_event_fails(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            process_model_id="test_group/milestone-failure",
            bpmn_file_name="milestone_failure.bpmn",
            process_model_source_directory="milestone-timing",
        )
        process_instance = self.create_process_instance_from_process_model(process_model=process_model)
        runtime = ProcessInstanceRuntime(process_instance)
        with pytest.raises(WorkflowExecutionServiceError):
            runtime.do_engine_steps(save=True)

        db.session.expire_all()
        process_instance = ProcessInstanceModel.query.filter_by(id=process_instance.id).first()
        assert process_instance is not None
        assert process_instance.last_milestone_bpmn_name == "GoodMilestone"
        assert process_instance.last_milestone_bpmn_identifier == "good_milestone"

    def test_milestone_is_not_recorded_when_parallel_events_fail(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # two milestone events fail and one completes in the same threaded step.
        # Two failures raise an ExceptionGroup, not a Spiff exception.
        process_model = load_test_spec(
            process_model_id="test_group/milestone-parallel-failure",
            bpmn_file_name="milestone_parallel_failure.bpmn",
            process_model_source_directory="milestone-timing",
        )
        process_instance = self.create_process_instance_from_process_model(process_model=process_model)
        runtime = ProcessInstanceRuntime(process_instance)
        with self.app_config_mock(app, "SPIFFWORKFLOW_BACKEND_USE_THREADS_FOR_TASK_EXECUTION", True):
            with pytest.raises(Exception):  # noqa: B017, PT011 (an ExceptionGroup on Python 3.11+)
                runtime.do_engine_steps(save=True)

        db.session.expire_all()
        process_instance = ProcessInstanceModel.query.filter_by(id=process_instance.id).first()
        assert process_instance is not None
        assert process_instance.last_milestone_bpmn_name == "ParallelGoodMilestone"
        assert process_instance.last_milestone_bpmn_identifier == "parallel_good_milestone"

    def test_milestone_is_kept_when_a_pre_script_after_it_fails(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            process_model_id="test_group/milestone-prescript-failure",
            bpmn_file_name="milestone_prescript_failure.bpmn",
            process_model_source_directory="milestone-timing",
        )
        process_instance = self.create_process_instance_from_process_model(process_model=process_model)
        runtime = ProcessInstanceRuntime(process_instance)
        with pytest.raises(WorkflowExecutionServiceError):
            runtime.do_engine_steps(save=True)

        db.session.expire_all()
        process_instance = ProcessInstanceModel.query.filter_by(id=process_instance.id).first()
        assert process_instance is not None
        assert process_instance.last_milestone_bpmn_name == "KeptMilestone"
        assert process_instance.last_milestone_bpmn_identifier == "kept_milestone"

    def test_milestone_is_not_recorded_when_its_event_fails_on_completion(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # the start event's data output fails after the event has run, while it completes
        process_model = load_test_spec(
            process_model_id="test_group/milestone-output-failure",
            bpmn_file_name="milestone_output_failure.bpmn",
            process_model_source_directory="milestone-timing",
        )
        process_instance = self.create_process_instance_from_process_model(process_model=process_model)
        runtime = ProcessInstanceRuntime(process_instance)
        with pytest.raises(Exception):  # noqa: B017, PT011
            runtime.do_engine_steps(save=True)

        db.session.expire_all()
        process_instance = ProcessInstanceModel.query.filter_by(id=process_instance.id).first()
        assert process_instance is not None
        assert process_instance.last_milestone_bpmn_name is None
        assert process_instance.last_milestone_bpmn_identifier is None

    def test_milestones_of_a_threaded_parallel_step(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            process_model_id="test_group/milestone-parallel-success",
            bpmn_file_name="milestone_parallel_success.bpmn",
            process_model_source_directory="milestone-timing",
        )
        process_instance = self.create_process_instance_from_process_model(process_model=process_model)
        runtime = ProcessInstanceRuntime(process_instance)
        with self.app_config_mock(app, "SPIFFWORKFLOW_BACKEND_USE_THREADS_FOR_TASK_EXECUTION", True):
            runtime.do_engine_steps(save=True)

        db.session.expire_all()
        process_instance = ProcessInstanceModel.query.filter_by(id=process_instance.id).first()
        assert process_instance is not None
        # both events completed in worker threads; either can be last, but name and identifier must match
        assert (process_instance.last_milestone_bpmn_name, process_instance.last_milestone_bpmn_identifier) in {
            ("MilestoneA", "milestone_a"),
            ("MilestoneB", "milestone_b"),
        }
