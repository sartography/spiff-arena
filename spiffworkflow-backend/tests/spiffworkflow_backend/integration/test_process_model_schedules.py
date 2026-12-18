import shutil
import time
from collections.abc import Callable
from collections.abc import Generator
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from unittest.mock import patch

import pytest
import sqlalchemy
from flask.app import Flask
from sqlalchemy.exc import OperationalError
from starlette.testclient import TestClient

from spiffworkflow_backend.background_processing.background_processing_service import BackgroundProcessingService
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_instance import HIDE_NUMERIC_IDS_CONFIG_KEY
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.models.process_instance import ProcessInstanceStatus
from spiffworkflow_backend.models.process_instance_queue import ProcessInstanceQueueModel
from spiffworkflow_backend.models.process_model import ProcessModelInfo
from spiffworkflow_backend.models.process_model_schedule import ProcessModelScheduleModel
from spiffworkflow_backend.models.reference_cache import ReferenceCacheModel
from spiffworkflow_backend.models.user import SPIFF_SYSTEM_USER
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.services.authorization_service import AuthorizationService
from spiffworkflow_backend.services.data_setup_service import DataSetupService
from spiffworkflow_backend.services.file_system_service import FileSystemService
from spiffworkflow_backend.services.process_instance_runtime import ProcessInstanceRuntime
from spiffworkflow_backend.services.process_instance_service import ProcessInstanceService
from spiffworkflow_backend.services.process_model_import_service import ProcessModelImportService
from spiffworkflow_backend.services.process_model_schedule_service import ProcessModelScheduleError
from spiffworkflow_backend.services.process_model_schedule_service import ProcessModelScheduleService
from spiffworkflow_backend.services.process_model_service import ProcessModelService
from spiffworkflow_backend.services.spec_file_service import SpecFileService
from spiffworkflow_backend.services.workflow_spec_service import InvalidDecisionModelError
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec
from tests.spiffworkflow_backend.unit.test_feel_dmn import policy_dmn
from tests.spiffworkflow_backend.unit.test_feel_dmn import process_bpmn
from tests.spiffworkflow_backend.unit.test_feel_dmn import rule_task

HOUR = 3600
# The fixture's timer; runs fall on the hour.
TIMER = '"R/2020-01-01T00:00:00Z/PT1H"'
FIXTURE_START = 1577836800
# Tests that check run times fix the clock 20 minutes past an hour.
NOW = FIXTURE_START + 60_000 * HOUR + 1200
NEXT_HOUR = FIXTURE_START + 60_001 * HOUR
QUEUE_FUNCTION = "spiffworkflow_backend.background_processing.background_processing_service.queue_process_instance_if_appropriate"
CYCLE_MODEL = "test_group/cycle-timer"
CYCLE_FILES = {"process_model_source_directory": "cycle-timer", "primary_file_name": "cycle_timer.bpmn"}
IMPORT_URL = "https://github.com/example/repo/tree/main/models/cycle-timer"

TWO_PROCESSES_BPMN = b"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" id="Definitions_two"
    targetNamespace="http://bpmn.io/schema/bpmn">
  <bpmn:process id="first_process" isExecutable="true">
    <bpmn:startEvent id="first_start">
      <bpmn:timerEventDefinition id="first_timer">
        <bpmn:timeCycle>"R/2020-01-01T00:00:00Z/P1D"</bpmn:timeCycle>
      </bpmn:timerEventDefinition>
    </bpmn:startEvent>
  </bpmn:process>
  <bpmn:process id="last_process" isExecutable="true">
    <bpmn:startEvent id="last_start_a">
      <bpmn:timerEventDefinition id="last_timer_a">
        <bpmn:timeCycle>"R/2020-01-01T00:00:00Z/PT1H"</bpmn:timeCycle>
      </bpmn:timerEventDefinition>
    </bpmn:startEvent>
    <bpmn:startEvent id="last_start_b">
      <bpmn:timerEventDefinition id="last_timer_b">
        <bpmn:timeCycle>"R/2020-01-01T00:00:00Z/PT2H"</bpmn:timeCycle>
      </bpmn:timerEventDefinition>
    </bpmn:startEvent>
  </bpmn:process>
</bpmn:definitions>
"""


@pytest.fixture()
def frozen_clock() -> Generator[None, None, None]:
    with patch("time.time", return_value=float(NOW)):
        yield


class TestProcessModelSchedules(BaseTest):
    # Scheduling runs

    def test_a_due_run_starts_one_instance_as_the_system_user(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        process_model = self._load_cycle_model()
        schedule = self._schedule(process_model)
        assert (schedule.bpmn_timer_expression, schedule.max_runs, schedule.interval_in_seconds) == (TIMER, None, HOUR)
        assert schedule.next_run_at_in_seconds == NEXT_HOUR
        # Three run times passed; only one run starts.
        self._make_due(process_model, NEXT_HOUR - 3 * HOUR)

        BackgroundProcessingService.do_start_scheduled_process_model_runs()

        (instance,) = self._instances(process_model)
        assert instance.status == ProcessInstanceStatus.not_started.value
        assert instance.process_initiator.username == SPIFF_SYSTEM_USER
        assert ProcessInstanceQueueModel.query.filter_by(process_instance_id=instance.id).one().run_at_in_seconds <= NOW
        assert self._schedule(process_model).next_run_at_in_seconds == NEXT_HOUR

    def test_a_poll_that_lands_exactly_on_a_run_time_starts_it_once(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        with patch("time.time", return_value=float(NEXT_HOUR)):
            self._make_due(process_model, NEXT_HOUR)
            BackgroundProcessingService.do_start_scheduled_process_model_runs()
            BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert len(self._instances(process_model)) == 1
        assert self._schedule(process_model).next_run_at_in_seconds == NEXT_HOUR + HOUR

    def test_an_unfinished_run_holds_up_the_schedule_but_an_errored_one_does_not(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        self._make_due(process_model)
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        (first,) = self._instances(process_model)

        for status, expected_instances in (("not_started", 1), ("user_input_required", 1), ("error", 2)):
            first.status = status
            db.session.commit()
            self._make_due(process_model)
            BackgroundProcessingService.do_start_scheduled_process_model_runs()
            assert len(self._instances(process_model)) == expected_instances
        next_run_at = self._schedule(process_model).next_run_at_in_seconds
        assert next_run_at is not None and next_run_at > round(time.time())

    def test_full_refresh_registers_a_new_timer_beside_an_invalid_decision(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, caplog: pytest.LogCaptureFixture
    ) -> None:
        model = load_test_spec(CYCLE_MODEL, **CYCLE_FILES)
        SpecFileService.update_file(model, "valid.dmn", policy_dmn(decision_id="other", namespace="urn:other").encode())
        SpecFileService.update_file(model, "legacy.dmn", policy_dmn().encode())
        legacy = policy_dmn().replace("<definitions ", '<definitions editorAttribute="ruleCanary" ')
        SpecFileService.write_file_data_to_system(SpecFileService.full_file_path(model, "legacy.dmn"), legacy.encode())
        assert ProcessModelScheduleModel.query.count() == 0

        failures = DataSetupService.refresh_process_model_caches()

        refs = ReferenceCacheModel.basic_query().filter_by(relative_location=model.id).all()
        assert {(ref.type, ref.identifier) for ref in refs} == {("process", "cycle_timer"), ("decision", "other")}
        assert self._schedule(model).bpmn_timer_expression == TIMER
        ((location, error),) = failures
        assert location == f"{model.id}/legacy.dmn"
        assert "Invalid DMN document" in error

        self._make_due(model)
        due = self._schedule(model).next_run_at_in_seconds
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert not self._instances(model)
        assert self._schedule(model).next_run_at_in_seconds == due
        assert "ruleCanary" not in error
        assert "ruleCanary" not in caplog.text

        SpecFileService.update_file(model, "legacy.dmn", policy_dmn().encode())
        assert DataSetupService.refresh_process_model_caches() == []
        assert ReferenceCacheModel.basic_query().filter_by(type="decision", identifier="score").one().file_name == "legacy.dmn"
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert len(self._instances(model)) == 1

    def test_invalid_stored_decision_keeps_the_run_due_until_repaired(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        model = self._load_cycle_model()
        other = self._load_second_model()
        self._make_due(model, NOW - 2)
        self._make_due(other, NOW - 1)
        legacy = policy_dmn().replace("<definitions ", '<definitions editorAttribute="old" ')
        SpecFileService.write_file_data_to_system(SpecFileService.full_file_path(model, "legacy.dmn"), legacy.encode())

        BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert not self._instances(model)
        assert self._schedule(model).next_run_at_in_seconds == NOW - 2
        assert len(self._instances(other)) == 1

        SpecFileService.update_file(model, "legacy.dmn", policy_dmn().encode())
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert len(self._instances(model)) == 1
        assert self._schedule(model).next_run_at_in_seconds == NEXT_HOUR

    @pytest.mark.parametrize("cached", [False, True])
    def test_invalid_decision_in_called_model_keeps_run_due(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None, cached: bool, caplog: pytest.LogCaptureFixture
    ) -> None:
        child = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        # The called process is in a different file from the model's primary process.
        called = process_bpmn(("rule", rule_task("rule")), process_id="calculate_score")
        SpecFileService.update_file(child, "calculate.bpmn", called)
        model = self._load_cycle_model()
        caller = process_bpmn(("call", '<callActivity id="call" calledElement="calculate_score"/>'), process_id="cycle_timer")
        timer = f'<startEvent id="start"><timerEventDefinition><timeCycle>{TIMER}</timeCycle></timerEventDefinition></startEvent>'
        SpecFileService.update_file(model, "cycle_timer.bpmn", caller.replace(b'<startEvent id="start"/>', timer.encode()))
        if not cached:
            SpecFileService.clear_caches_for_item(file_name="calculate.bpmn", process_model_info=child)
        legacy = policy_dmn().replace("<definitions ", '<definitions editorAttribute="ruleCanary" ')
        SpecFileService.write_file_data_to_system(SpecFileService.full_file_path(child, "policy.dmn"), legacy.encode())
        self._make_due(model, NOW - 1)
        query = ReferenceCacheModel.basic_query().filter_by(identifier="calculate_score", type="process")
        assert bool(query.first()) == cached

        BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert not self._instances(model)
        assert self._schedule(model).next_run_at_in_seconds == NOW - 1
        assert "Invalid DMN document" in caplog.text and "policy.dmn" in caplog.text
        assert "ruleCanary" not in caplog.text

        SpecFileService.update_file(child, "policy.dmn", policy_dmn().encode())
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        (instance,) = self._instances(model)
        assert self._schedule(model).next_run_at_in_seconds == NEXT_HOUR
        assert query.one().file_name == "calculate.bpmn"
        assert self._run(instance).get_data()["score"] == 2

    def test_interrupted_start_preserves_the_last_scheduled_run(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        model = self._load_cycle_model()
        self._schedule(model).max_runs = 1
        self._make_due(model, FIXTURE_START)

        with patch.object(BackgroundProcessingService, "_start_scheduled_process_model_run", side_effect=SystemExit):
            with pytest.raises(SystemExit):
                BackgroundProcessingService.do_start_scheduled_process_model_runs()
        db.session.rollback()  # Discard any work that was not committed before the interruption.
        assert self._schedule(model).next_run_at_in_seconds == FIXTURE_START
        assert not self._instances(model)

        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert len(self._instances(model)) == 1
        assert self._schedule(model).next_run_at_in_seconds is None

    def test_move_during_decision_validation_keeps_the_run_due(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        model = self._load_cycle_model()
        self._make_due(model, NOW - 1)
        moved = "test_group/moved"

        def move_then_fail(identifier: str, due_at: int | None) -> None:
            ProcessModelScheduleService.move_schedules(identifier, moved)
            raise InvalidDecisionModelError("process_instance_validation_error", "Invalid DMN document.")

        with patch.object(BackgroundProcessingService, "_start_scheduled_process_model_run", side_effect=move_then_fail):
            BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert self._schedule(moved).next_run_at_in_seconds == NOW - 1
        assert not self._instances(model)

    def test_failed_decision_validation_does_not_undo_a_later_claim(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        model = self._load_cycle_model()
        self._make_due(model)

        def later_claim(identifier: str, due_at: int | None) -> None:
            schedule = self._schedule(identifier)
            schedule.next_run_at_in_seconds = NEXT_HOUR + HOUR
            db.session.commit()
            raise InvalidDecisionModelError("process_instance_validation_error", "Invalid DMN document.")

        with patch.object(BackgroundProcessingService, "_start_scheduled_process_model_run", side_effect=later_claim):
            BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert self._schedule(model).next_run_at_in_seconds == NEXT_HOUR + HOUR
        assert not self._instances(model)

    def test_unrelated_start_failure_still_skips_the_run(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        model = self._load_cycle_model()
        self._make_due(model)
        with patch.object(BackgroundProcessingService, "_start_scheduled_process_model_run", side_effect=RuntimeError):
            BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert not self._instances(model)
        assert self._schedule(model).next_run_at_in_seconds == NEXT_HOUR

    def test_a_started_run_is_queued_for_celery_and_a_skipped_one_is_not(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        self._make_due(process_model)

        with patch(QUEUE_FUNCTION, return_value=True) as queue:
            BackgroundProcessingService.do_start_scheduled_process_model_runs()
            (instance,) = self._instances(process_model)
            queue.assert_called_once_with(instance)
            self._make_due(process_model)
            BackgroundProcessingService.do_start_scheduled_process_model_runs()
            queue.assert_called_once()

    def test_a_run_that_cannot_be_queued_is_left_for_the_not_started_poll(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        self._make_due(process_model)

        with patch(QUEUE_FUNCTION, side_effect=Exception("broker is down")):
            BackgroundProcessingService.do_start_scheduled_process_model_runs()

        (instance,) = self._instances(process_model)
        assert instance.status == ProcessInstanceStatus.not_started.value
        assert self._schedule(process_model).next_run_at_in_seconds is not None

        # An instance deleted before it is queued does not stop the pass.
        second = self._load_second_model()
        instance.status = ProcessInstanceStatus.complete.value
        db.session.commit()
        self._make_due(process_model, NOW - 20)
        self._make_due(second, NOW - 10)

        def delete_it_and_fail(process_instance: ProcessInstanceModel) -> None:
            # Read the id without loading the instance, as the commit before this expired it.
            (process_instance_id,) = sqlalchemy.inspect(process_instance).identity
            if queue.call_count == 1:  # the first model's run, which is due first
                ProcessInstanceQueueModel.query.filter_by(process_instance_id=process_instance_id).delete()
                ProcessInstanceModel.query.filter_by(id=process_instance_id).delete()
                db.session.commit()
                process_instance.status  # noqa: B018 the real queue function reads it, which fails

        with patch(QUEUE_FUNCTION, side_effect=delete_it_and_fail) as queue:
            BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert len(self._instances(second)) == 1

    def test_a_model_that_cannot_start_does_not_hold_up_other_schedules(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        broken, working = self._load_cycle_model(), self._load_second_model()
        self._make_due(broken, NOW - 20)
        self._make_due(working, NOW - 10)
        with open(FileSystemService.full_path_to_process_model_file(broken), "w") as file:
            file.write("not bpmn")

        BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert (len(self._instances(broken)), len(self._instances(working))) == (0, 1)
        for process_model in (broken, working):
            assert self._schedule(process_model).next_run_at_in_seconds == NEXT_HOUR

    def test_a_manual_start_runs_now_and_keeps_the_schedule(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        self._rewrite(process_model, TIMER, '"R/2035-01-01T00:00:00Z/PT1H"')
        DataSetupService.refresh_single_process_model_cache(process_model.id)

        instance = ProcessInstanceService.create_process_instance_from_process_model_identifier(
            process_model.id, with_super_admin_user
        )

        assert ProcessInstanceQueueModel.query.filter_by(process_instance_id=instance.id).one().run_at_in_seconds <= round(
            time.time()
        )
        assert self._schedule(process_model).next_run_at_in_seconds == 2051222400  # 2035-01-01T00:00:00Z
        self._run(instance)
        self._make_due(process_model)
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert self._instances(process_model)[-1].process_initiator.username == SPIFF_SYSTEM_USER

    def test_an_instance_runs_the_model_as_it_is_when_it_starts(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        """An instance created without its definitions saves them when it first runs (sartography/tasks#79)."""
        process_model = self._load_cycle_model()
        instance, _ = ProcessInstanceService.create_process_instance(
            process_model, with_super_admin_user, load_bpmn_process_model=False
        )
        db.session.commit()
        self._rewrite(process_model, "model_version = 1", "model_version = 2")

        runtime = self._run(instance)

        assert instance.status == ProcessInstanceStatus.complete.value
        assert runtime.get_data()["model_version"] == 2

    def test_a_scheduled_run_gives_the_system_user_its_groups_from_the_permissions_file(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None, tmp_path: Path
    ) -> None:
        """A person gets their groups from the file when they sign in, which the system user never does."""
        script_uri = "/can-run-privileged-script/delete_process_instances_with_criteria"
        permissions_file = tmp_path / "permissions.yml"
        permissions_file.write_text(
            f"groups:\n  scheduled-runs:\n    users: [{SPIFF_SYSTEM_USER}]\n"
            f"permissions:\n  reaper:\n    groups: [scheduled-runs]\n    actions: [create]\n    uri: {script_uri}\n"
        )
        process_model = self._load_cycle_model()
        self._make_due(process_model)

        with self.app_config_mock(app, "SPIFFWORKFLOW_BACKEND_PERMISSIONS_FILE_ABSOLUTE_PATH", str(permissions_file)):
            BackgroundProcessingService.do_start_scheduled_process_model_runs()

        (instance,) = self._instances(process_model)
        system_user = instance.process_initiator
        assert system_user.username == SPIFF_SYSTEM_USER
        assert AuthorizationService.user_has_permission(system_user, "create", script_uri)
        assert not AuthorizationService.user_has_permission(system_user, "create", "/can-run-privileged-script/other_script")

    # Claiming a run time when more than one scheduler runs

    def test_a_run_time_is_claimed_once_and_only_on_the_timer_it_was_computed_from(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        process_model = self._load_cycle_model()
        schedule = self._schedule(process_model)
        claim = BackgroundProcessingService._claim_scheduled_run
        # A poller that read the model's old identifier, before a move: the claim fails.
        assert not claim(schedule.id, "test_group/moved-away", NEXT_HOUR, TIMER, NEXT_HOUR + HOUR, NOW)
        assert claim(schedule.id, process_model.id, NEXT_HOUR, TIMER, NEXT_HOUR + HOUR, NOW)
        assert not claim(schedule.id, process_model.id, NEXT_HOUR, TIMER, NEXT_HOUR + HOUR, NOW)
        assert self._schedule(process_model).next_run_at_in_seconds == NEXT_HOUR + HOUR

        two_hourly = '"R/2020-01-01T00:00:00Z/PT2H"'
        self._rewrite(process_model, TIMER, two_hourly)
        DataSetupService.refresh_single_process_model_cache(process_model.id)
        due_at = self._schedule(process_model).next_run_at_in_seconds
        assert due_at is not None
        # A poller that read the hourly timer computed the next run on its grid: the claim fails.
        assert not claim(schedule.id, process_model.id, due_at, TIMER, due_at + HOUR, NOW)
        db.session.expire_all()
        assert self._schedule(process_model).next_run_at_in_seconds == due_at
        # The next poll reads the new timer and claims the same run time.
        assert claim(schedule.id, process_model.id, due_at, two_hourly, due_at + 2 * HOUR, NOW)

    def test_a_run_time_another_scheduler_moved_on_during_this_pass_is_not_started_early(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        first, second = self._load_cycle_model(), self._load_second_model()
        self._make_due(first, NOW - 20)
        self._make_due(second, NOW - 10)
        real_start = BackgroundProcessingService._start_scheduled_process_model_run

        def start_and_let_another_scheduler_claim_the_second(identifier: str, due_at: int | None) -> ProcessInstanceModel | None:
            process_instance = real_start(identifier, due_at)
            if identifier == first.id:
                ProcessModelScheduleModel.query.filter_by(process_model_identifier=second.id).update(
                    {"next_run_at_in_seconds": NEXT_HOUR}, synchronize_session=False
                )
            return process_instance

        with (
            patch.object(
                BackgroundProcessingService,
                "_start_scheduled_process_model_run",
                side_effect=start_and_let_another_scheduler_claim_the_second,
            ),
            patch(QUEUE_FUNCTION) as queue,
        ):
            BackgroundProcessingService.do_start_scheduled_process_model_runs()

        (started,) = self._instances(first)
        queue.assert_called_once_with(started)
        assert not self._instances(second)
        assert ProcessInstanceQueueModel.query.one().process_instance_id == started.id
        assert self._schedule(second).next_run_at_in_seconds == NEXT_HOUR

    # Keeping the schedules in step with the model files

    def test_the_schedule_follows_changes_to_the_model_files(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_model = self._load_cycle_model()
        self._rewrite(process_model, TIMER, '"R3/2020-01-01T00:30:00Z/P1D"')
        DataSetupService.refresh_single_process_model_cache(process_model.id)

        schedule = self._schedule(process_model)
        # Its three runs were in January 2020.
        assert (schedule.max_runs, schedule.interval_in_seconds, schedule.next_run_at_in_seconds) == (3, 86400, None)

        self._remove_timer(process_model)
        DataSetupService.refresh_single_process_model_cache(process_model.id)
        assert ProcessModelScheduleModel.query.count() == 0

    def test_a_timer_after_2038_is_scheduled(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_model = self._load_cycle_model()
        self._rewrite(process_model, TIMER, '"R/2099-01-01T00:00:00Z/PT1H"')

        DataSetupService.refresh_process_model_caches()

        schedule = self._schedule(process_model)
        assert schedule.timer_start_at_in_seconds == schedule.next_run_at_in_seconds == 4070908800  # 2099-01-01T00:00:00Z

    def test_a_full_refresh_removes_the_schedules_of_models_that_are_gone_and_keeps_those_that_do_not_parse(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        unparsed = self._load_cycle_model()
        self._add_schedule("test_group/gone")
        next_run_at = self._schedule(unparsed).next_run_at_in_seconds
        with open(FileSystemService.full_path_to_process_model_file(unparsed), "w") as file:
            file.write("not bpmn")

        DataSetupService.refresh_process_model_caches()

        assert [s.process_model_identifier for s in ProcessModelScheduleModel.query.all()] == [unparsed.id]
        assert self._schedule(unparsed).next_run_at_in_seconds == next_run_at

    @pytest.mark.parametrize("change", ["primary_process_in_two_files", "two_cycle_timers_from_git", "plain_start_from_git"])
    def test_a_model_that_cannot_be_one_schedule_is_not_scheduled(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, change: str
    ) -> None:
        process_model = self._load_cycle_model()
        bpmn_path = FileSystemService.full_path_to_process_model_file(process_model)
        with open(bpmn_path, "rb") as file:
            bpmn = file.read()
        if change == "primary_process_in_two_files":
            with open(bpmn_path.replace("cycle_timer.bpmn", "copy_of_cycle_timer.bpmn"), "wb") as file:
                file.write(bpmn)
        else:
            with open(bpmn_path, "wb") as file:
                file.write(self._with_second_cycle_timer(bpmn, plain=change == "plain_start_from_git"))

        # Not a cache failure: the files were read fine, and a save must not answer 500 because of the timer.
        assert DataSetupService.refresh_single_process_model_cache(process_model.id) == []
        assert ProcessModelScheduleModel.query.count() == 0
        DataSetupService.refresh_process_model_caches()
        assert ProcessModelScheduleModel.query.count() == 0

    def test_a_full_refresh_keeps_the_schedule_of_a_model_added_while_it_ran(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        real_sync = ProcessModelScheduleService.sync_process_model_schedules

        def sync_as_if_the_model_was_added_after_the_read(*args: Any, **kwargs: Any) -> list[tuple[str, str]]:
            kwargs["full_refresh_read"] = [m for m in kwargs["full_refresh_read"] if m != process_model.id]
            args[0].pop(process_model.id, None)
            return real_sync(*args, **kwargs)

        with patch.object(
            ProcessModelScheduleService, "sync_process_model_schedules", side_effect=sync_as_if_the_model_was_added_after_the_read
        ):
            DataSetupService.refresh_process_model_caches()

        assert self._schedule(process_model).bpmn_timer_expression == TIMER

    @pytest.mark.parametrize(
        "timer_before,timer_saved",
        [(None, TIMER), (TIMER, '"R/2020-01-01T00:00:00Z/PT2H"'), (TIMER, None)],
        ids=["save_added_the_timer", "save_changed_it", "save_removed_it"],
    )
    def test_a_full_refresh_leaves_alone_the_schedule_of_a_model_saved_while_it_ran(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, timer_before: str | None, timer_saved: str | None
    ) -> None:
        process_model = self._load_cycle_model()
        if timer_before is None:
            self._remove_timer(process_model)
            DataSetupService.refresh_single_process_model_cache(process_model.id)

        def save() -> None:
            if timer_saved is None:
                self._remove_timer(process_model)
            elif timer_before is None:
                self._rewrite(process_model, "<!-- timer -->", self._removed_timer)
            else:
                self._rewrite(process_model, timer_before, timer_saved)
            DataSetupService.refresh_single_process_model_cache(process_model.id)

        self._full_refresh_with(save)

        # This refresh, and the next one, which reads the saved files, both keep the save's schedule.
        for _ in range(2):
            expected = [] if timer_saved is None else [timer_saved]
            assert [s.bpmn_timer_expression for s in ProcessModelScheduleModel.query.all()] == expected
            DataSetupService.refresh_process_model_caches()

    def test_a_full_refresh_does_not_schedule_a_model_deleted_while_it_ran(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()

        def delete() -> None:
            shutil.rmtree(FileSystemService.full_path_from_id(process_model.id))
            ProcessModelScheduleService.remove_schedules(process_model.id)
            db.session.commit()

        self._full_refresh_with(delete)

        assert ProcessModelScheduleModel.query.count() == 0

    def test_a_sync_that_loses_a_race_to_create_a_schedule_updates_it_instead(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        real_query = ProcessModelScheduleModel.query
        calls = 0

        def first_read_misses_the_row_another_sync_commits() -> list[ProcessModelScheduleModel]:
            nonlocal calls
            calls += 1
            if calls == 1:
                self._add_schedule("test_group/raced")
                return []
            return real_query.all()  # type: ignore

        with patch.object(ProcessModelScheduleModel, "query", new=Mock(all=first_read_misses_the_row_another_sync_commits)):
            failures = ProcessModelScheduleService.sync_process_model_schedules({"test_group/raced": TIMER})

        assert (failures, calls) == ([], 2)
        schedule = ProcessModelScheduleModel.query.one()
        assert (schedule.bpmn_timer_expression, schedule.interval_in_seconds) == (TIMER, HOUR)

    def test_a_database_error_while_scheduling_is_a_refresh_failure(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()

        with patch.object(
            ProcessModelScheduleService, "sync_process_model_schedules", side_effect=OperationalError("update", {}, Exception())
        ):
            failures = DataSetupService.refresh_single_process_model_cache(process_model.id)

        assert [location for location, _ in failures] == [process_model.id]

    # Routes that change models

    def test_saving_a_timer_that_cannot_be_scheduled_succeeds_but_two_cycle_timers_are_refused(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        headers = self.logged_in_headers(with_super_admin_user)
        original = SpecFileService.get_data(process_model, "cycle_timer.bpmn")

        for plain, message in ((False, "at most one"), (True, "may not have both")):
            response = self._save_file(client, headers, process_model, self._with_second_cycle_timer(original, plain=plain))
            assert response.status_code == 400
            assert message in response.json()["message"]
            assert SpecFileService.get_data(process_model, "cycle_timer.bpmn") == original
            assert self._schedule(process_model).bpmn_timer_expression == TIMER

        # Unquoted, the timer is not a string, so it is not scheduled; the save still succeeds.
        response = self._save_file(client, headers, process_model, original.replace(TIMER.encode(), TIMER.strip('"').encode()))
        assert response.status_code == 200
        assert ProcessModelScheduleModel.query.count() == 0

    def test_changing_the_primary_file(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        headers = self.logged_in_headers(with_super_admin_user)
        url = f"/v1.0/process-models/{process_model.modified_process_model_identifier()}"
        two_timers = self._with_second_cycle_timer(SpecFileService.get_data(process_model, "cycle_timer.bpmn"))
        response = client.post(
            f"{url}/files",
            files=[("file", ("other.bpmn", two_timers.replace(b'"cycle_timer"', b'"other_process"')))],
            headers=headers,
        )
        # Allowed: its process is not the primary process.
        assert response.status_code == 201
        assert self._schedule(process_model).bpmn_timer_expression == TIMER

        # Refused, with or without the process id, and nothing else in the request is saved.
        for primary in (
            {"primary_file_name": "other.bpmn"},
            {"primary_file_name": "other.bpmn", "primary_process_id": "other_process"},
        ):
            extraction_paths = [{"key": "k", "path": "p"}]
            response = client.put(url, headers=headers, json={**primary, "metadata_extraction_paths": extraction_paths})
            assert response.status_code == 400
            assert "Cannot make other.bpmn the primary file" in response.json()["message"]
            reloaded = ProcessModelService.get_process_model(process_model.id)
            assert (reloaded.primary_file_name, reloaded.primary_process_id) == ("cycle_timer.bpmn", "cycle_timer")
            assert reloaded.metadata_extraction_paths != extraction_paths
            assert self._schedule(process_model).bpmn_timer_expression == TIMER

        # A primary file without the current primary process: its first executable process becomes primary, and is
        # the one checked.
        response = client.post(f"{url}/files", files=[("file", ("two_processes.bpmn", TWO_PROCESSES_BPMN))], headers=headers)
        assert response.status_code == 201
        response = client.put(url, headers=headers, json={"primary_file_name": "two_processes.bpmn"})
        assert response.status_code == 200
        assert response.json()["primary_process_id"] == "first_process"
        assert self._schedule(process_model).bpmn_timer_expression == '"R/2020-01-01T00:00:00Z/P1D"'

        shutil.copy(
            self.get_test_data_file_full_path("terminate-end-event.bpmn", "terminate_end_event"),
            FileSystemService.full_path_to_process_model_file(process_model).replace("cycle_timer.bpmn", "plain.bpmn"),
        )
        response = client.put(url, headers=headers, json={"primary_file_name": "plain.bpmn"})
        assert response.status_code == 200
        assert response.json()["primary_process_id"] == "Terminate_End_Event"
        assert ProcessModelScheduleModel.query.count() == 0

    def test_deleting_a_process_model_or_group_removes_its_schedules(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        headers = self.logged_in_headers(with_super_admin_user)
        for url in ("/v1.0/process-models/test_group:cycle-timer", "/v1.0/process-groups/test_group"):
            self._load_cycle_model()
            assert client.delete(url, headers=headers).status_code == 200
            assert ProcessModelScheduleModel.query.count() == 0

    def test_moving_a_process_model_or_group_keeps_its_schedule(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        self._load_cycle_model()
        self.create_process_group("other_group")
        self.create_process_group("other_group/nested")
        # A stale schedule at the destination, whose model is gone, is replaced.
        self._add_schedule("other_group/cycle-timer", interval_in_seconds=2 * HOUR)
        headers = self.logged_in_headers(with_super_admin_user)
        next_run_at = self._schedule(CYCLE_MODEL).next_run_at_in_seconds

        response = client.put("/v1.0/process-models/test_group:cycle-timer/move?new_location=other_group", headers=headers)

        assert response.status_code == 200
        schedule = ProcessModelScheduleModel.query.one()
        assert schedule.process_model_identifier == "other_group/cycle-timer"
        assert (schedule.interval_in_seconds, schedule.next_run_at_in_seconds) == (HOUR, next_run_at)

        response = client.put("/v1.0/process-groups/other_group/move?new_location=test_group", headers=headers)

        assert response.status_code == 200
        moved = "test_group/other_group/cycle-timer"
        assert ProcessModelScheduleModel.query.one().process_model_identifier == moved
        self._make_due(moved)
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert ProcessInstanceModel.query.filter_by(process_model_identifier=moved).count() == 1

    def test_an_imported_model_with_a_cycle_timer_is_scheduled(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        response = self._import(client, with_super_admin_user)

        assert response.status_code == 201
        assert ProcessModelScheduleModel.query.one().process_model_identifier == "imports/cycle-timer"

    def test_routes_report_a_cache_refresh_that_failed(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        with patch.object(DataSetupService, "refresh_single_process_model_cache", return_value=[("model", "database is down")]):
            responses = [
                self._import(client, with_super_admin_user),
                client.put(
                    "/v1.0/process-models/imports:cycle-timer",
                    headers=self.logged_in_headers(with_super_admin_user),
                    json={"primary_process_id": "cycle_timer"},
                ),
            ]

        for response in responses:
            assert response.status_code == 500
            assert response.json()["error_code"] == "process_model_cache_refresh_failed"
            assert "database is down" in response.json()["message"]

    @pytest.mark.parametrize("numeric_ids_hidden", [False, True])
    def test_schedule_list_api(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
        numeric_ids_hidden: bool,
    ) -> None:
        process_model = self._load_cycle_model()
        headers = self.logged_in_headers(with_super_admin_user)

        (result,) = client.get("/v1.0/process-model-schedules", headers=headers).json()["results"]
        assert result["process_model_identifier"] == process_model.id
        assert result["bpmn_timer_expression"] == TIMER
        assert result["next_run_at_in_seconds"] == self._schedule(process_model).next_run_at_in_seconds
        assert result["last_process_instance"] is None

        instance = ProcessInstanceService.create_process_instance_from_process_model_identifier(
            process_model.id, with_super_admin_user
        )
        with self.app_config_mock(app, HIDE_NUMERIC_IDS_CONFIG_KEY, numeric_ids_hidden):
            (result,) = client.get("/v1.0/process-model-schedules", headers=headers).json()["results"]
        assert instance.guid is not None
        assert result["last_process_instance"]["id"] == (instance.guid if numeric_ids_hidden else instance.id)

    # Reading timers

    def test_parse_cycle_reads_only_a_quoted_value(self, app: Flask) -> None:
        assert ProcessModelScheduleService.parse_cycle(' "R3/2020-01-01T00:00:00Z/PT1H" ') == (3, FIXTURE_START, HOUR)
        reaches_os = "(__builtins__['__import__'].__globals__['os'].getcwd(), 'R/2020-01-01T00:00:00Z/PT1H')[1]"
        with patch("os.getcwd") as getcwd, pytest.raises(ProcessModelScheduleError, match="not a quoted value"):
            ProcessModelScheduleService.parse_cycle(reaches_os)
        getcwd.assert_not_called()
        with pytest.raises(ProcessModelScheduleError, match="not a string"):
            ProcessModelScheduleService.parse_cycle("3600")
        # Too big for the 32-bit columns.
        with pytest.raises(ProcessModelScheduleError, match="repeats more than"):
            ProcessModelScheduleService.parse_cycle('"R2147483648/2020-01-01T00:00:00Z/PT1H"')
        with pytest.raises(ProcessModelScheduleError, match="not a whole number of seconds"):
            ProcessModelScheduleService.parse_cycle('"R/2020-01-01T00:00:00Z/PT30.5S"')
        with pytest.raises(ProcessModelScheduleError, match="duration is longer than"):
            ProcessModelScheduleService.parse_cycle('"R/2020-01-01T00:00:00Z/P24856D"')

    def test_a_utc_time_with_lowercase_z_is_read_on_python_3_11(self, app: Flask) -> None:
        # datetime.fromisoformat reads a lowercase z only from Python 3.12 on.
        for expression, expected in (
            ("R3/2020-01-01T00:00:00Z/PT1H", "R3/2020-01-01T00:00:00+00:00/PT1H"),
            ("R/PT1H/2020-01-01T00:00z", "R/PT1H/2020-01-01T00:00+00:00"),
            ("R/2020-01-01T00:00:00Z--PT1H", "R/2020-01-01T00:00:00+00:00--PT1H"),
            ("R/PT8H", "R/PT8H"),
        ):
            assert ProcessModelScheduleService._utc_offset_for_z(expression) == expected

    def test_next_run_at_counts_runs_from_the_start(self, app: Flask) -> None:
        schedule = ProcessModelScheduleModel(max_runs=3, timer_start_at_in_seconds=1000, interval_in_seconds=100)
        for at_or_after, expected in ((0, 1000), (1000, 1000), (1001, 1100), (1200, 1200), (1201, None)):
            assert ProcessModelScheduleService.next_run_at(schedule, at_or_after) == expected
        assert ProcessModelScheduleService.next_run_after(schedule, 1000) == 1100
        assert ProcessModelScheduleService.next_run_after(schedule, 1200) is None

    # Helpers

    def _load_cycle_model(self) -> ProcessModelInfo:
        process_model = load_test_spec(CYCLE_MODEL, **CYCLE_FILES)
        DataSetupService.refresh_single_process_model_cache(process_model.id)
        return process_model

    def _load_second_model(self) -> ProcessModelInfo:
        process_model = load_test_spec(
            "test_group/cycle-timer-2", process_model_source_directory="cycle-timer-2", primary_file_name="cycle_timer_2.bpmn"
        )
        DataSetupService.refresh_single_process_model_cache(process_model.id)
        return process_model

    def _schedule(self, process_model: ProcessModelInfo | str) -> ProcessModelScheduleModel:
        identifier = process_model if isinstance(process_model, str) else process_model.id
        schedule: ProcessModelScheduleModel = ProcessModelScheduleModel.query.filter_by(process_model_identifier=identifier).one()
        return schedule

    def _make_due(self, process_model: ProcessModelInfo | str, at: int | None = None) -> None:
        self._schedule(process_model).next_run_at_in_seconds = round(time.time()) - 1 if at is None else at
        db.session.commit()

    def _add_schedule(self, identifier: str, interval_in_seconds: int = 2 * HOUR) -> None:
        db.session.add(
            ProcessModelScheduleModel(
                process_model_identifier=identifier,
                bpmn_timer_expression=f'"R/2020-01-01T00:00:00Z/PT{interval_in_seconds // HOUR}H"',
                timer_start_at_in_seconds=FIXTURE_START,
                interval_in_seconds=interval_in_seconds,
                next_run_at_in_seconds=FIXTURE_START,
            )
        )
        db.session.commit()

    def _instances(self, process_model: ProcessModelInfo) -> list[ProcessInstanceModel]:
        instances: list[ProcessInstanceModel] = (
            ProcessInstanceModel.query.filter_by(process_model_identifier=process_model.id)
            .order_by(ProcessInstanceModel.id)
            .all()
        )
        return instances

    def _rewrite(self, process_model: ProcessModelInfo, old: str, new: str) -> None:
        bpmn_path = FileSystemService.full_path_to_process_model_file(process_model)
        with open(bpmn_path) as file:
            bpmn = file.read()
        assert old in bpmn
        with open(bpmn_path, "w") as file:
            file.write(bpmn.replace(old, new))

    def _remove_timer(self, process_model: ProcessModelInfo) -> None:
        with open(FileSystemService.full_path_to_process_model_file(process_model)) as file:
            bpmn = file.read()
        start = bpmn.index("<bpmn:timerEventDefinition")
        end = bpmn.index("</bpmn:timerEventDefinition>") + len("</bpmn:timerEventDefinition>")
        self._removed_timer = bpmn[start:end]
        self._rewrite(process_model, self._removed_timer, "<!-- timer -->")

    @staticmethod
    def _with_second_cycle_timer(bpmn: bytes, plain: bool = False) -> bytes:
        """Add a second start event: a daily cycle timer, or with plain, one with no trigger."""
        timer = b"""
      <bpmn:timerEventDefinition id="TimerEventDefinition_daily">
        <bpmn:timeCycle xsi:type="bpmn:tFormalExpression">"R/2020-01-01T00:00:00Z/P1D"</bpmn:timeCycle>
      </bpmn:timerEventDefinition>"""
        second = (
            b"""<bpmn:startEvent id="StartEvent_daily">
      <bpmn:outgoing>Flow_daily</bpmn:outgoing>"""
            + (b"" if plain else timer)
            + b"""
    </bpmn:startEvent>
    <bpmn:sequenceFlow id="Flow_daily" sourceRef="StartEvent_daily" targetRef="Activity_set_version" />
    <bpmn:startEvent id="StartEvent_hourly">"""
        )
        changed = bpmn.replace(b'<bpmn:startEvent id="StartEvent_hourly">', second).replace(
            b"<bpmn:incoming>Flow_start_to_script</bpmn:incoming>",
            b"<bpmn:incoming>Flow_start_to_script</bpmn:incoming>\n      <bpmn:incoming>Flow_daily</bpmn:incoming>",
        )
        assert changed.count(b"<bpmn:timeCycle") == (1 if plain else 2)
        return changed

    def _full_refresh_with(self, change_while_it_runs: Callable[[], None]) -> None:
        """Run a full refresh, with the change made after it read the files and before it syncs the schedules."""
        real_sync = ProcessModelScheduleService.sync_process_model_schedules
        changed = False

        def change_then_sync(*args: Any, **kwargs: Any) -> list[tuple[str, str]]:
            nonlocal changed
            if not changed and kwargs.get("full_refresh_read") is not None:
                changed = True
                change_while_it_runs()
            return real_sync(*args, **kwargs)

        with patch.object(ProcessModelScheduleService, "sync_process_model_schedules", side_effect=change_then_sync):
            DataSetupService.refresh_process_model_caches()
        assert changed

    def _save_file(self, client: TestClient, headers: dict, process_model: ProcessModelInfo, contents: bytes) -> Any:
        current = SpecFileService.get_data(process_model, "cycle_timer.bpmn")
        return client.put(
            f"/v1.0/process-models/{process_model.modified_process_model_identifier()}/files/cycle_timer.bpmn",
            params={"file_contents_hash": sha256(current).hexdigest()},
            files=[("file", ("cycle_timer.bpmn", contents))],
            headers=headers,
        )

    def _import(self, client: TestClient, user: UserModel) -> Any:
        """Import the cycle model into the imports group, through the route, as the real import does: files only."""
        if not ProcessModelService.is_process_group_identifier("imports"):
            self.create_process_group("imports")

        def write_the_files(url: str, process_group_id: str) -> ProcessModelInfo:
            process_model = load_test_spec(
                f"{process_group_id}/cycle-timer",
                process_model_source_directory="cycle-timer",
                primary_file_name="cycle_timer.bpmn",
            )
            ProcessModelScheduleService.remove_schedules(process_model.id)
            db.session.commit()
            return process_model

        with patch.object(ProcessModelImportService, "import_from_github_url", side_effect=write_the_files):
            return client.post(
                "/v1.0/process-model-import/imports", headers=self.logged_in_headers(user), json={"repository_url": IMPORT_URL}
            )

    def _run(self, process_instance: ProcessInstanceModel) -> ProcessInstanceRuntime:
        runtime, _ = ProcessInstanceService.run_process_instance_with_runtime(process_instance)
        assert runtime is not None
        return runtime
