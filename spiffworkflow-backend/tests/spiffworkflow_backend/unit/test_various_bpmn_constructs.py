from uuid import UUID

from flask.app import Flask
from SpiffWorkflow.util.task import TaskState  # type: ignore
from starlette.testclient import TestClient

from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.models.process_instance import ProcessInstanceStatus
from spiffworkflow_backend.services.process_instance_runtime import ProcessInstanceRuntime
from spiffworkflow_backend.services.process_instance_service import ProcessInstanceService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec


class TestVariousBpmnConstructs(BaseTest):
    def test_running_process_with_terminate_end_event_completes_cleanly(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            process_model_id="test_group/terminate_end_event",
            process_model_source_directory="terminate_end_event",
        )
        process_instance = self.create_process_instance_from_process_model(process_model)
        runtime = ProcessInstanceRuntime(process_instance)
        runtime.do_engine_steps(save=True)
        assert process_instance.status == ProcessInstanceStatus.complete.value

    def test_running_process_with_timer_intermediate_catch_event(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            process_model_id="test_group/timer_intermediate_catch_event",
            process_model_source_directory="timer_intermediate_catch_event",
        )
        process_instance = self.create_process_instance_from_process_model(process_model)
        runtime = ProcessInstanceRuntime(process_instance)
        runtime.do_engine_steps(save=True)

    def test_conditional_intermediate_catch_event_fires_when_condition_becomes_true(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            process_model_id="test_group/conditional_catch_event",
            process_model_source_directory="conditional_catch_event",
        )
        process_instance = self.create_process_instance_from_process_model(process_model)
        runtime = ProcessInstanceRuntime(process_instance)
        runtime.do_engine_steps(save=True)

        tasks_by_bpmn_id = {t.task_spec.bpmn_id: t for t in runtime.get_all_ready_or_waiting_tasks()}
        assert set(tasks_by_bpmn_id) == {"task_a", "event_1"}
        assert tasks_by_bpmn_id["task_a"].state == TaskState.READY
        assert tasks_by_bpmn_id["event_1"].state == TaskState.WAITING

        self.complete_next_manual_task(runtime)

        assert runtime.bpmn_process_instance.data_objects == {"task_a_done": True}
        assert runtime.get_all_ready_or_waiting_tasks() == []
        assert process_instance.status == ProcessInstanceStatus.complete.value

    def test_signal_that_nothing_catches_does_not_fail_the_instance(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            process_model_id="test_group/uncaught_signal",
            process_model_source_directory="uncaught_signal",
        )
        process_instance = self.create_process_instance_from_process_model(process_model)
        ProcessInstanceRuntime(process_instance).do_engine_steps(save=True)
        assert process_instance.status == ProcessInstanceStatus.complete.value

    def test_loop_deeper_than_1000_tasks_survives_reload(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # Each pass of the loop adds two levels to the task tree, so the manual task is about 1200 levels deep.
        process_model = load_test_spec(
            process_model_id="test_group/deep_loop",
            process_model_source_directory="deep_loop",
        )
        process_instance = self.create_process_instance_from_process_model(process_model)
        # Raises if a saved task refers to a child task that was not saved
        with self.app_config_mock(app, "SPIFFWORKFLOW_BACKEND_DEBUG_TASK_CONSISTENCY", True):
            ProcessInstanceRuntime(process_instance).do_engine_steps(save=True)
        assert process_instance.status == ProcessInstanceStatus.user_input_required.value

        runtime = ProcessInstanceRuntime(ProcessInstanceModel.query.filter_by(id=process_instance.id).one())
        assert [t.task_spec.bpmn_id for t in runtime.get_ready_user_tasks()] == ["Wait"]
        self.complete_next_manual_task(runtime)
        assert process_instance.status == ProcessInstanceStatus.complete.value

    def test_signal_event_subprocess_survives_reload(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            process_model_id="test_group/signal_event_subprocess",
            process_model_source_directory="signal_event_subprocess",
        )
        process_instance = self.create_process_instance_from_process_model(process_model)
        ProcessInstanceRuntime(process_instance).do_engine_steps(save=True)

        # The thrown signal starts the event subprocess under the main Start task, which completed
        # earlier, so the saved Start task must gain the new child.
        self.complete_next_manual_task(ProcessInstanceRuntime(process_instance))

        runtime = ProcessInstanceRuntime(ProcessInstanceModel.query.filter_by(id=process_instance.id).one())
        assert [t.task_spec.bpmn_id for t in runtime.get_ready_user_tasks()] == ["handle_signal"]

        self.complete_next_manual_task(runtime)
        assert process_instance.status == ProcessInstanceStatus.complete.value

    def test_signal_event_subprocess_that_completes_in_one_run_survives_reload(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            process_model_id="test_group/signal_event_subprocess_no_wait",
            process_model_source_directory="signal_event_subprocess_no_wait",
        )
        process_instance = self.create_process_instance_from_process_model(process_model)
        ProcessInstanceRuntime(process_instance).do_engine_steps(save=True)

        # The event subprocess has no wait state, so it completes in the same run that throws the signal.
        self.complete_next_manual_task(ProcessInstanceRuntime(process_instance))

        runtime = ProcessInstanceRuntime(ProcessInstanceModel.query.filter_by(id=process_instance.id).one())
        # The completed event subprocess must still hang off the main Start task.
        listeners = runtime.bpmn_process_instance.get_tasks(spec_name="signal_listener")
        assert [t.state for t in listeners] == [TaskState.COMPLETED]

        self.complete_next_manual_task(runtime)
        assert process_instance.status == ProcessInstanceStatus.complete.value

    # the bug here was that we were failing to persist the multi-instance task to the db.
    # normally, we persist all waiting tasks to the db, but for human tasks, we follow a different code path.
    # To fix it, we detect that we are a child of a multi-instance task, and make sure we add our parent (the multi-instance task)
    # to the list of tasks to persist. This way, the list of children on the multi-instance task is updated correctly.
    def test_multi_instances_user_task_with_celery(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        with self.app_config_mock(app, "SPIFFWORKFLOW_BACKEND_CELERY_ENABLED", True):
            process_model = load_test_spec(
                process_model_id="group/multiinstance_user_task_sequential",
                process_model_source_directory="multiinstance_user_task_sequential",
            )
            process_instance = self.create_process_instance_from_process_model(process_model=process_model)
            runtime = ProcessInstanceRuntime(process_instance)
            runtime.do_engine_steps(save=True)

            process_instance = ProcessInstanceModel.query.filter_by(id=process_instance.id).first()
            runtime = ProcessInstanceRuntime(process_instance)
            human_task_one = process_instance.active_human_tasks[0]
            spiff_manual_task = runtime.bpmn_process_instance.get_task_from_id(UUID(human_task_one.task_id))
            assert len(spiff_manual_task.parent.children) == 2
            ProcessInstanceService.complete_form_task(
                runtime=runtime,
                spiff_task=spiff_manual_task,
                data={"val": "1"},
                user=process_instance.process_initiator,
                human_task=human_task_one,
                execution_mode="asynchronous",
            )
            assert len(spiff_manual_task.parent.children) == 3

            process_instance = ProcessInstanceModel.query.filter_by(id=process_instance.id).first()
            runtime = ProcessInstanceRuntime(process_instance)
            human_task_one = process_instance.active_human_tasks[0]
            spiff_manual_task = runtime.bpmn_process_instance.get_task_from_id(UUID(human_task_one.task_id))
            assert len(spiff_manual_task.parent.children) == 3
            ProcessInstanceService.complete_form_task(
                runtime=runtime,
                spiff_task=spiff_manual_task,
                data={"val": "2"},
                user=process_instance.process_initiator,
                human_task=human_task_one,
            )
            assert len(spiff_manual_task.parent.children) == 4

            process_instance = ProcessInstanceModel.query.filter_by(id=process_instance.id).first()
            runtime = ProcessInstanceRuntime(process_instance)
            human_task_one = process_instance.active_human_tasks[0]
            spiff_manual_task = runtime.bpmn_process_instance.get_task_from_id(UUID(human_task_one.task_id))
            assert len(spiff_manual_task.parent.children) == 4
            ProcessInstanceService.complete_form_task(
                runtime=runtime,
                spiff_task=spiff_manual_task,
                data={"val": "3"},
                user=process_instance.process_initiator,
                human_task=human_task_one,
            )
            assert len(spiff_manual_task.parent.children) == 4

            runtime.do_engine_steps(save=True)
            assert process_instance.status == "complete"
