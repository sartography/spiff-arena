import shutil
import time
from collections.abc import Generator
from hashlib import sha256
from typing import Any
from unittest.mock import Mock
from unittest.mock import patch

import pytest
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
from spiffworkflow_backend.models.user import SPIFF_SYSTEM_USER
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.services.authorization_service import AuthorizationService
from spiffworkflow_backend.services.authorization_service import GroupPermissionsDict
from spiffworkflow_backend.services.data_setup_service import DataSetupService
from spiffworkflow_backend.services.file_system_service import FileSystemService
from spiffworkflow_backend.services.process_instance_runtime import ProcessInstanceRuntime
from spiffworkflow_backend.services.process_instance_service import ProcessInstanceService
from spiffworkflow_backend.services.process_model_import_service import ProcessModelImportService
from spiffworkflow_backend.services.process_model_schedule_service import ProcessModelScheduleError
from spiffworkflow_backend.services.process_model_schedule_service import ProcessModelScheduleService
from spiffworkflow_backend.services.process_model_service import ProcessModelService
from spiffworkflow_backend.services.spec_file_service import SpecFileService
from spiffworkflow_backend.services.user_service import UserService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec

HOUR = 3600
QUEUE_FUNCTION = "spiffworkflow_backend.background_processing.background_processing_service.queue_process_instance_if_appropriate"
# The fixture's timer: "R/2020-01-01T00:00:00Z/PT1H", so runs fall on the hour.
FIXTURE_START = 1577836800


# Tests that check run times fix the clock here, 20 minutes past an hour, so their expected times do not depend on
# when they run.
NOW = FIXTURE_START + 60_000 * HOUR + 1200
NEXT_HOUR = FIXTURE_START + 60_001 * HOUR


@pytest.fixture()
def frozen_clock() -> Generator[None, None, None]:
    with patch("time.time", return_value=float(NOW)):
        yield


class TestProcessModelSchedules(BaseTest):
    def test_the_cache_refresh_schedules_a_cycle_timer_on_its_own_run_times(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        process_model = self._load_cycle_model()

        schedule = self._schedule(process_model)
        assert schedule.bpmn_timer_expression == '"R/2020-01-01T00:00:00Z/PT1H"'
        assert schedule.max_runs is None
        assert schedule.interval_in_seconds == HOUR
        assert schedule.next_run_at_in_seconds == NEXT_HOUR

    def test_a_due_run_starts_one_instance_and_skips_run_times_that_passed(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        process_model = self._load_cycle_model()
        schedule = self._schedule(process_model)
        schedule.next_run_at_in_seconds = NEXT_HOUR - 3 * HOUR
        db.session.commit()

        BackgroundProcessingService.do_start_scheduled_process_model_runs()

        (instance,) = self._instances(process_model)
        assert instance.status == ProcessInstanceStatus.not_started.value
        assert instance.process_initiator.username == SPIFF_SYSTEM_USER
        queue_entry = ProcessInstanceQueueModel.query.filter_by(process_instance_id=instance.id).one()
        assert queue_entry.run_at_in_seconds <= NOW
        assert self._schedule(process_model).next_run_at_in_seconds == NEXT_HOUR

        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert len(self._instances(process_model)) == 1

    def test_a_started_run_is_queued_for_celery_right_away(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_model = self._load_cycle_model()
        self._make_due(process_model)

        with patch(QUEUE_FUNCTION, return_value=True) as queue:
            BackgroundProcessingService.do_start_scheduled_process_model_runs()
            (instance,) = self._instances(process_model)
            queue.assert_called_once_with(instance)

            # A skipped run time queues nothing.
            self._make_due(process_model)
            BackgroundProcessingService.do_start_scheduled_process_model_runs()
            queue.assert_called_once()

    def test_a_run_that_cannot_be_queued_is_still_started(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_model = self._load_cycle_model()
        self._make_due(process_model)

        with patch(QUEUE_FUNCTION, side_effect=Exception("broker is down")):
            BackgroundProcessingService.do_start_scheduled_process_model_runs()

        # The not-started poll runs it.
        (instance,) = self._instances(process_model)
        assert instance.status == ProcessInstanceStatus.not_started.value
        assert self._schedule(process_model).next_run_at_in_seconds is not None

    def test_a_run_time_is_skipped_while_an_earlier_run_has_not_finished(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        self._make_due(process_model)
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        self._make_due(process_model)

        BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert len(self._instances(process_model)) == 1
        next_run_at = self._schedule(process_model).next_run_at_in_seconds
        assert next_run_at is not None and next_run_at > round(time.time())

    def test_a_run_waiting_for_a_person_holds_up_the_schedule_but_an_errored_one_does_not(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        self._make_due(process_model)
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        (first,) = self._instances(process_model)

        first.status = ProcessInstanceStatus.user_input_required.value
        db.session.commit()
        self._make_due(process_model)
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert len(self._instances(process_model)) == 1

        first.status = ProcessInstanceStatus.error.value
        db.session.commit()
        self._make_due(process_model)
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert len(self._instances(process_model)) == 2

    def test_a_full_refresh_keeps_the_schedule_of_a_model_whose_files_do_not_parse(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        next_run_at = self._schedule(process_model).next_run_at_in_seconds
        with open(FileSystemService.full_path_to_process_model_file(process_model), "w") as file:
            file.write("not bpmn")

        DataSetupService.refresh_process_model_caches()

        assert self._schedule(process_model).next_run_at_in_seconds == next_run_at

    def test_a_manual_start_runs_now_and_keeps_the_schedule(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        next_run_at = self._schedule(process_model).next_run_at_in_seconds

        instance = ProcessInstanceService.create_process_instance_from_process_model_identifier(
            process_model.id, with_super_admin_user
        )
        ProcessInstanceService.create_process_instance_from_process_model_identifier(process_model.id, with_super_admin_user)

        queue_entry = ProcessInstanceQueueModel.query.filter_by(process_instance_id=instance.id).one()
        assert queue_entry.run_at_in_seconds <= round(time.time())
        assert ProcessModelScheduleModel.query.count() == 1
        schedule = self._schedule(process_model)
        assert schedule.next_run_at_in_seconds == next_run_at

        for queued in self._instances(process_model):
            self._run(queued)
        self._make_due(process_model)
        BackgroundProcessingService.do_start_scheduled_process_model_runs()

        # Scheduled runs are the system user's, whoever started the model by hand.
        scheduled = self._instances(process_model)[-1]
        assert scheduled.status == ProcessInstanceStatus.not_started.value
        assert scheduled.process_initiator.username == SPIFF_SYSTEM_USER

    def test_a_manual_start_runs_now_even_when_the_timer_starts_later(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        self._rewrite(process_model, '"R/2020-01-01T00:00:00Z/PT1H"', '"R/2035-01-01T00:00:00Z/PT1H"')
        DataSetupService.refresh_single_process_model_cache(process_model.id)
        first_run_at = 2051222400  # 2035-01-01T00:00:00Z

        instance = ProcessInstanceService.create_process_instance_from_process_model_identifier(
            process_model.id, with_super_admin_user
        )

        queue_entry = ProcessInstanceQueueModel.query.filter_by(process_instance_id=instance.id).one()
        assert queue_entry.run_at_in_seconds <= round(time.time())
        assert self._schedule(process_model).next_run_at_in_seconds == first_run_at

    def test_the_schedule_follows_changes_to_the_model_files(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_model = self._load_cycle_model()
        self._rewrite(process_model, '"R/2020-01-01T00:00:00Z/PT1H"', '"R3/2020-01-01T00:30:00Z/P1D"')
        DataSetupService.refresh_single_process_model_cache(process_model.id)

        schedule = self._schedule(process_model)
        assert schedule.max_runs == 3
        assert schedule.interval_in_seconds == 86400
        # Its three runs were in January 2020.
        assert schedule.next_run_at_in_seconds is None

        bpmn_path = FileSystemService.full_path_to_process_model_file(process_model)
        with open(bpmn_path) as file:
            bpmn = file.read()
        start = bpmn.index("<bpmn:timerEventDefinition")
        end = bpmn.index("</bpmn:timerEventDefinition>") + len("</bpmn:timerEventDefinition>")
        with open(bpmn_path, "w") as file:
            file.write(bpmn[:start] + bpmn[end:])
        DataSetupService.refresh_single_process_model_cache(process_model.id)

        assert ProcessModelScheduleModel.query.count() == 0

    def test_a_full_refresh_removes_the_schedules_of_models_that_are_gone(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        db.session.add(
            ProcessModelScheduleModel(
                process_model_identifier="test_group/gone",
                bpmn_timer_expression='"R/2020-01-01T00:00:00Z/PT1H"',
                max_runs=None,
                timer_start_at_in_seconds=FIXTURE_START,
                interval_in_seconds=HOUR,
                next_run_at_in_seconds=FIXTURE_START,
            )
        )
        db.session.commit()

        DataSetupService.refresh_process_model_caches()

        assert [schedule.process_model_identifier for schedule in ProcessModelScheduleModel.query.all()] == [process_model.id]

    def test_a_primary_process_in_two_files_is_not_scheduled(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_model = self._load_cycle_model()
        bpmn_path = FileSystemService.full_path_to_process_model_file(process_model)
        with open(bpmn_path) as file:
            bpmn = file.read()
        with open(bpmn_path.replace("cycle_timer.bpmn", "copy_of_cycle_timer.bpmn"), "w") as file:
            file.write(bpmn)

        failures = DataSetupService.refresh_single_process_model_cache(process_model.id)

        # The model's files were read fine, so this is not a cache failure (which would make saves answer 500).
        assert failures == []
        assert ProcessModelScheduleModel.query.count() == 0

        # A full refresh, as at boot, agrees.
        DataSetupService.refresh_process_model_caches()
        assert ProcessModelScheduleModel.query.count() == 0

    def test_a_model_that_cannot_start_does_not_hold_up_other_schedules(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        broken = self._load_cycle_model()
        working = load_test_spec(
            "test_group/cycle-timer-2",
            process_model_source_directory="cycle-timer-2",
            primary_file_name="cycle_timer_2.bpmn",
        )
        DataSetupService.refresh_single_process_model_cache(working.id)
        for process_model, due_at in ((broken, NOW - 20), (working, NOW - 10)):
            self._schedule(process_model).next_run_at_in_seconds = due_at
        db.session.commit()
        with open(FileSystemService.full_path_to_process_model_file(broken), "w") as file:
            file.write("not bpmn")

        BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert self._instances(broken) == []
        assert len(self._instances(working)) == 1
        for process_model in (broken, working):
            assert self._schedule(process_model).next_run_at_in_seconds == NEXT_HOUR

    def test_a_run_time_another_scheduler_moved_on_during_this_pass_is_not_started_early(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        first = self._load_cycle_model()
        second = load_test_spec(
            "test_group/cycle-timer-2",
            process_model_source_directory="cycle-timer-2",
            primary_file_name="cycle_timer_2.bpmn",
        )
        DataSetupService.refresh_single_process_model_cache(second.id)
        for process_model, due_at in ((first, NOW - 20), (second, NOW - 10)):
            self._schedule(process_model).next_run_at_in_seconds = due_at
        db.session.commit()
        real_start = BackgroundProcessingService._start_scheduled_process_model_run

        def start_and_let_another_scheduler_claim_the_second(identifier: str, due_at: int | None) -> ProcessInstanceModel | None:
            process_instance = real_start(identifier, due_at)
            if identifier == first.id:
                # Another scheduler claims the second schedule's run time, moving it to the next hour.
                ProcessModelScheduleModel.query.filter_by(process_model_identifier=second.id).update(
                    {"next_run_at_in_seconds": NEXT_HOUR}, synchronize_session=False
                )
            return process_instance

        with patch.object(
            BackgroundProcessingService,
            "_start_scheduled_process_model_run",
            side_effect=start_and_let_another_scheduler_claim_the_second,
        ):
            BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert len(self._instances(first)) == 1
        # Not started: the next hour's run time is not due yet.
        assert self._instances(second) == []
        assert self._schedule(second).next_run_at_in_seconds == NEXT_HOUR

    def test_a_full_refresh_keeps_the_schedule_of_a_model_added_while_it_ran(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        real_sync = ProcessModelScheduleService.sync_process_model_schedules

        def sync_after_the_model_was_read(*args: Any, **kwargs: Any) -> list[tuple[str, str]]:
            # As if the refresh read the files before the model was added, and a save scheduled it since.
            kwargs["full_refresh_read"] = [m for m in kwargs["full_refresh_read"] if m != process_model.id]
            args[0].pop(process_model.id, None)
            return real_sync(*args, **kwargs)

        with patch.object(ProcessModelScheduleService, "sync_process_model_schedules", side_effect=sync_after_the_model_was_read):
            DataSetupService.refresh_process_model_caches()

        assert self._schedule(process_model).bpmn_timer_expression == '"R/2020-01-01T00:00:00Z/PT1H"'

    @pytest.mark.parametrize(
        "timer_before,timer_saved",
        [
            # The refresh read the model without a timer; the save added one.
            (None, '"R/2020-01-01T00:00:00Z/PT1H"'),
            # The refresh read the hourly timer; the save changed it.
            ('"R/2020-01-01T00:00:00Z/PT1H"', '"R/2020-01-01T00:00:00Z/PT2H"'),
            # The refresh read the hourly timer; the save removed it.
            ('"R/2020-01-01T00:00:00Z/PT1H"', None),
        ],
    )
    def test_a_full_refresh_leaves_alone_the_schedule_of_a_model_saved_while_it_ran(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, timer_before: str | None, timer_saved: str | None
    ) -> None:
        process_model = self._load_cycle_model()
        if timer_before is None:
            self._remove_timer(process_model)
            DataSetupService.refresh_single_process_model_cache(process_model.id)
        real_sync = ProcessModelScheduleService.sync_process_model_schedules
        saved = False

        def save_after_the_refresh_read_the_files(*args: Any, **kwargs: Any) -> list[tuple[str, str]]:
            nonlocal saved
            if not saved and kwargs.get("full_refresh_read") is not None:
                saved = True
                # A save, as the file route does it: write the file, then sync the model's schedule.
                if timer_saved is None:
                    self._remove_timer(process_model)
                elif timer_before is None:
                    self._restore_timer(process_model)
                else:
                    self._rewrite(process_model, timer_before, timer_saved)
                DataSetupService.refresh_single_process_model_cache(process_model.id)
            return real_sync(*args, **kwargs)

        with patch.object(
            ProcessModelScheduleService, "sync_process_model_schedules", side_effect=save_after_the_refresh_read_the_files
        ):
            DataSetupService.refresh_process_model_caches()

        assert saved
        schedules = ProcessModelScheduleModel.query.all()
        assert [schedule.bpmn_timer_expression for schedule in schedules] == ([] if timer_saved is None else [timer_saved])

        # The next full refresh reads the saved files, and agrees.
        DataSetupService.refresh_process_model_caches()
        schedules = ProcessModelScheduleModel.query.all()
        assert [schedule.bpmn_timer_expression for schedule in schedules] == ([] if timer_saved is None else [timer_saved])

    def test_a_full_refresh_does_not_schedule_a_model_deleted_while_it_ran(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        real_sync = ProcessModelScheduleService.sync_process_model_schedules

        def delete_after_the_refresh_read_the_files(*args: Any, **kwargs: Any) -> list[tuple[str, str]]:
            # As the delete route does it: remove the files and the schedule.
            shutil.rmtree(FileSystemService.full_path_from_id(process_model.id))
            ProcessModelScheduleService.remove_schedules(process_model.id)
            db.session.commit()
            return real_sync(*args, **kwargs)

        with patch.object(
            ProcessModelScheduleService, "sync_process_model_schedules", side_effect=delete_after_the_refresh_read_the_files
        ):
            DataSetupService.refresh_process_model_caches()

        assert ProcessModelScheduleModel.query.count() == 0

    def test_a_poll_that_lands_exactly_on_a_run_time_starts_it_once(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        with patch("time.time", return_value=float(NEXT_HOUR)):
            self._schedule(process_model).next_run_at_in_seconds = NEXT_HOUR
            db.session.commit()

            BackgroundProcessingService.do_start_scheduled_process_model_runs()
            BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert len(self._instances(process_model)) == 1
        assert self._schedule(process_model).next_run_at_in_seconds == NEXT_HOUR + HOUR

    def test_the_permissions_yaml_can_grant_the_system_user_privileged_scripts(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        """Scheduled runs are the system user's, which may not exist yet when the permissions are loaded."""
        assert UserModel.query.filter_by(username=SPIFF_SYSTEM_USER).first() is None
        group_info: list[GroupPermissionsDict] = [
            {
                "users": [SPIFF_SYSTEM_USER],
                "name": "scheduled-runs",
                "permissions": [
                    {"actions": ["create"], "uri": "/can-run-privileged-script/delete_process_instances_with_criteria"}
                ],
            },
        ]
        AuthorizationService.refresh_permissions(group_info)

        system_user = UserService.find_or_create_system_user()

        assert AuthorizationService.user_has_permission(
            system_user, "create", "/can-run-privileged-script/delete_process_instances_with_criteria"
        )
        assert not AuthorizationService.user_has_permission(system_user, "create", "/can-run-privileged-script/other_script")

    def test_deleting_a_process_model_or_group_removes_its_schedules(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        headers = self.logged_in_headers(with_super_admin_user)

        response = client.delete("/v1.0/process-models/test_group:cycle-timer", headers=headers)

        assert response.status_code == 200
        assert ProcessModelScheduleModel.query.count() == 0

        process_model = self._load_cycle_model()
        assert self._schedule(process_model) is not None
        response = client.delete("/v1.0/process-groups/test_group", headers=headers)

        assert response.status_code == 200
        assert ProcessModelScheduleModel.query.count() == 0

    def test_moving_a_process_model_or_group_keeps_its_schedule(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        self._load_cycle_model()
        self.create_process_group("other_group")
        self.create_process_group("other_group/nested")
        headers = self.logged_in_headers(with_super_admin_user)
        next_run_at = ProcessModelScheduleModel.query.one().next_run_at_in_seconds

        response = client.put("/v1.0/process-models/test_group:cycle-timer/move?new_location=other_group", headers=headers)

        assert response.status_code == 200
        schedule = ProcessModelScheduleModel.query.one()
        assert schedule.process_model_identifier == "other_group/cycle-timer"
        assert schedule.next_run_at_in_seconds == next_run_at

        response = client.put("/v1.0/process-groups/other_group/move?new_location=test_group", headers=headers)

        assert response.status_code == 200
        assert ProcessModelScheduleModel.query.one().process_model_identifier == "test_group/other_group/cycle-timer"
        self._make_due_by_id("test_group/other_group/cycle-timer")
        BackgroundProcessingService.do_start_scheduled_process_model_runs()
        assert ProcessInstanceModel.query.filter_by(process_model_identifier="test_group/other_group/cycle-timer").count() == 1

    def test_an_imported_model_with_a_cycle_timer_is_scheduled(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        def import_the_cycle_model(url: str, process_group_id: str) -> ProcessModelInfo:
            # Writes the model's files without refreshing its caches, as the real import does.
            process_model = load_test_spec(
                f"{process_group_id}/cycle-timer",
                process_model_source_directory="cycle-timer",
                primary_file_name="cycle_timer.bpmn",
            )
            ProcessModelScheduleService.remove_schedules(process_model.id)
            db.session.commit()
            return process_model

        self.create_process_group("imports")
        with patch.object(ProcessModelImportService, "import_from_github_url", side_effect=import_the_cycle_model):
            response = client.post(
                "/v1.0/process-model-import/imports",
                headers=self.logged_in_headers(with_super_admin_user),
                json={"repository_url": "https://github.com/example/repo/tree/main/models/cycle-timer"},
            )

        assert response.status_code == 201
        assert ProcessModelScheduleModel.query.one().process_model_identifier == "imports/cycle-timer"

    def test_an_import_whose_cache_cannot_be_refreshed_reports_it(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        self.create_process_group("imports")

        def import_the_cycle_model(url: str, process_group_id: str) -> ProcessModelInfo:
            return load_test_spec(
                f"{process_group_id}/cycle-timer",
                process_model_source_directory="cycle-timer",
                primary_file_name="cycle_timer.bpmn",
            )

        with (
            patch.object(ProcessModelImportService, "import_from_github_url", side_effect=import_the_cycle_model),
            patch.object(
                DataSetupService,
                "refresh_single_process_model_cache",
                return_value=[("imports/cycle-timer", "database is down")],
            ),
        ):
            response = client.post(
                "/v1.0/process-model-import/imports",
                headers=self.logged_in_headers(with_super_admin_user),
                json={"repository_url": "https://github.com/example/repo/tree/main/models/cycle-timer"},
            )

        assert response.status_code == 500
        assert response.json()["error_code"] == "process_model_cache_refresh_failed"
        assert "database is down" in response.json()["message"]

    def test_moving_onto_a_stale_schedule_replaces_it(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        self._load_cycle_model()
        self.create_process_group("other_group")
        db.session.add(
            ProcessModelScheduleModel(
                process_model_identifier="other_group/cycle-timer",
                bpmn_timer_expression='"R/2020-01-01T00:00:00Z/PT2H"',
                max_runs=None,
                timer_start_at_in_seconds=FIXTURE_START,
                interval_in_seconds=2 * HOUR,
                next_run_at_in_seconds=FIXTURE_START,
            )
        )
        db.session.commit()

        response = client.put(
            "/v1.0/process-models/test_group:cycle-timer/move?new_location=other_group",
            headers=self.logged_in_headers(with_super_admin_user),
        )

        assert response.status_code == 200
        schedule = ProcessModelScheduleModel.query.one()
        assert schedule.process_model_identifier == "other_group/cycle-timer"
        assert schedule.interval_in_seconds == HOUR

    def test_changing_the_primary_file_to_one_without_a_cycle_timer_removes_the_schedule(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        # A process with a plain start event, no timer.
        shutil.copy(
            self.get_test_data_file_full_path("terminate-end-event.bpmn", "terminate_end_event"),
            FileSystemService.full_path_to_process_model_file(process_model).replace("cycle_timer.bpmn", "plain.bpmn"),
        )

        response = client.put(
            "/v1.0/process-models/test_group:cycle-timer",
            headers=self.logged_in_headers(with_super_admin_user),
            json={"primary_file_name": "plain.bpmn"},
        )

        assert response.status_code == 200
        assert response.json()["primary_process_id"] == "Terminate_End_Event"
        assert ProcessModelScheduleModel.query.count() == 0

    def test_a_sync_that_loses_a_race_to_create_a_schedule_updates_it_instead(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        expression = '"R/2020-01-01T00:00:00Z/PT1H"'
        real_query = ProcessModelScheduleModel.query
        calls = 0

        def stale_first_read() -> list[ProcessModelScheduleModel]:
            # The first read misses the row another sync is about to commit, as it would in a race.
            nonlocal calls
            calls += 1
            if calls == 1:
                db.session.add(
                    ProcessModelScheduleModel(
                        process_model_identifier="test_group/raced",
                        bpmn_timer_expression='"R/2020-01-01T00:00:00Z/PT2H"',
                        max_runs=None,
                        timer_start_at_in_seconds=FIXTURE_START,
                        interval_in_seconds=2 * HOUR,
                        next_run_at_in_seconds=FIXTURE_START,
                    )
                )
                db.session.commit()
                return []
            return real_query.all()  # type: ignore

        with patch.object(ProcessModelScheduleModel, "query", new=Mock(all=stale_first_read)):
            failures = ProcessModelScheduleService.sync_process_model_schedules({"test_group/raced": expression})

        assert failures == []
        assert calls == 2
        schedule = ProcessModelScheduleModel.query.one()
        assert schedule.bpmn_timer_expression == expression
        assert schedule.interval_in_seconds == HOUR

    def test_saving_a_model_whose_timer_cannot_be_scheduled_succeeds(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        original = SpecFileService.get_data(process_model, "cycle_timer.bpmn")
        # Unquoted, the timer is not a string expression, so it cannot be evaluated.
        unquoted = original.replace(b'"R/2020-01-01T00:00:00Z/PT1H"', b"R/2020-01-01T00:00:00Z/PT1H")
        assert unquoted != original

        response = client.put(
            f"/v1.0/process-models/{process_model.modified_process_model_identifier()}/files/cycle_timer.bpmn",
            params={"file_contents_hash": sha256(original).hexdigest()},
            files=[("file", ("cycle_timer.bpmn", unquoted))],
            headers=self.logged_in_headers(with_super_admin_user),
        )

        assert response.status_code == 200
        assert ProcessModelScheduleModel.query.count() == 0

    @staticmethod
    def _with_second_cycle_timer(bpmn: bytes) -> bytes:
        second = b"""<bpmn:startEvent id="StartEvent_daily">
      <bpmn:outgoing>Flow_daily</bpmn:outgoing>
      <bpmn:timerEventDefinition id="TimerEventDefinition_daily">
        <bpmn:timeCycle xsi:type="bpmn:tFormalExpression">"R/2020-01-01T00:00:00Z/P1D"</bpmn:timeCycle>
      </bpmn:timerEventDefinition>
    </bpmn:startEvent>
    <bpmn:sequenceFlow id="Flow_daily" sourceRef="StartEvent_daily" targetRef="Activity_set_version" />
    <bpmn:startEvent id="StartEvent_hourly">"""
        changed = bpmn.replace(b'<bpmn:startEvent id="StartEvent_hourly">', second).replace(
            b"<bpmn:incoming>Flow_start_to_script</bpmn:incoming>",
            b"<bpmn:incoming>Flow_start_to_script</bpmn:incoming>\n      <bpmn:incoming>Flow_daily</bpmn:incoming>",
        )
        assert changed.count(b"<bpmn:timeCycle") == 2
        return changed

    def test_saving_a_primary_process_with_two_cycle_timers_is_refused(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        original = SpecFileService.get_data(process_model, "cycle_timer.bpmn")

        response = client.put(
            f"/v1.0/process-models/{process_model.modified_process_model_identifier()}/files/cycle_timer.bpmn",
            params={"file_contents_hash": sha256(original).hexdigest()},
            files=[("file", ("cycle_timer.bpmn", self._with_second_cycle_timer(original)))],
            headers=self.logged_in_headers(with_super_admin_user),
        )

        assert response.status_code == 400
        assert "at most one" in response.json()["message"]
        # The file and the schedule are unchanged.
        assert SpecFileService.get_data(process_model, "cycle_timer.bpmn") == original
        assert ProcessModelScheduleModel.query.one().bpmn_timer_expression == '"R/2020-01-01T00:00:00Z/PT1H"'

    def test_making_a_file_with_two_cycle_timers_primary_is_refused_and_keeps_the_old_primary(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        other = self._with_second_cycle_timer(SpecFileService.get_data(process_model, "cycle_timer.bpmn")).replace(
            b'"cycle_timer"', b'"other_process"'
        )
        response = client.post(
            f"/v1.0/process-models/{process_model.modified_process_model_identifier()}/files",
            files=[("file", ("other.bpmn", other))],
            headers=self.logged_in_headers(with_super_admin_user),
        )
        assert response.status_code == 201

        response = client.put(
            f"/v1.0/process-models/{process_model.modified_process_model_identifier()}",
            headers=self.logged_in_headers(with_super_admin_user),
            json={"primary_file_name": "other.bpmn"},
        )

        assert response.status_code == 400
        assert "Cannot make other.bpmn the primary file" in response.json()["message"]
        reloaded = ProcessModelService.get_process_model(process_model.id)
        assert (reloaded.primary_file_name, reloaded.primary_process_id) == ("cycle_timer.bpmn", "cycle_timer")
        assert ProcessModelScheduleModel.query.one().bpmn_timer_expression == '"R/2020-01-01T00:00:00Z/PT1H"'

    def test_saving_another_file_with_two_cycle_timers_is_allowed(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()
        # A second file whose process is not the model's primary process, so it is never scheduled.
        other = self._with_second_cycle_timer(SpecFileService.get_data(process_model, "cycle_timer.bpmn")).replace(
            b'"cycle_timer"', b'"other_process"'
        )

        response = client.post(
            f"/v1.0/process-models/{process_model.modified_process_model_identifier()}/files",
            files=[("file", ("other.bpmn", other))],
            headers=self.logged_in_headers(with_super_admin_user),
        )

        assert response.status_code == 201
        assert ProcessModelScheduleModel.query.one().bpmn_timer_expression == '"R/2020-01-01T00:00:00Z/PT1H"'

    def test_a_primary_process_with_two_cycle_timers_from_git_is_not_scheduled(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()
        bpmn_path = FileSystemService.full_path_to_process_model_file(process_model)
        with open(bpmn_path, "rb") as file:
            original = file.read()
        with open(bpmn_path, "wb") as file:
            file.write(self._with_second_cycle_timer(original))

        DataSetupService.refresh_process_model_caches()

        assert ProcessModelScheduleModel.query.count() == 0

    def test_a_database_error_while_scheduling_is_a_refresh_failure(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        process_model = self._load_cycle_model()

        with patch.object(
            ProcessModelScheduleService, "sync_process_model_schedules", side_effect=OperationalError("update", {}, Exception())
        ):
            failures = DataSetupService.refresh_single_process_model_cache(process_model.id)

        assert [location for location, _ in failures] == [process_model.id]

    def test_only_one_scheduler_claims_a_run_time(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_model = self._load_cycle_model()
        schedule = self._schedule(process_model)
        due_at = schedule.next_run_at_in_seconds
        assert due_at is not None
        now = round(time.time())

        expression = schedule.bpmn_timer_expression

        assert BackgroundProcessingService._claim_scheduled_run(schedule.id, due_at, expression, due_at + HOUR, now)
        assert not BackgroundProcessingService._claim_scheduled_run(schedule.id, due_at, expression, due_at + HOUR, now)
        assert self._schedule(process_model).next_run_at_in_seconds == due_at + HOUR

    def test_a_claim_computed_from_a_timer_that_changed_since_is_refused(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, frozen_clock: None
    ) -> None:
        process_model = self._load_cycle_model()
        old_expression = self._schedule(process_model).bpmn_timer_expression
        self._rewrite(process_model, '"R/2020-01-01T00:00:00Z/PT1H"', '"R/2020-01-01T00:00:00Z/PT2H"')
        DataSetupService.refresh_single_process_model_cache(process_model.id)
        schedule = self._schedule(process_model)
        due_at = schedule.next_run_at_in_seconds
        assert due_at is not None

        # The poller read the hourly timer, and computed the next run on its grid, before the sync stored the new one.
        assert not BackgroundProcessingService._claim_scheduled_run(schedule.id, due_at, old_expression, due_at + HOUR, NOW)
        db.session.expire_all()
        assert self._schedule(process_model).next_run_at_in_seconds == due_at

        # The next poll reads the new timer and claims the same run time on its own grid.
        assert BackgroundProcessingService._claim_scheduled_run(
            schedule.id, due_at, '"R/2020-01-01T00:00:00Z/PT2H"', due_at + 2 * HOUR, NOW
        )

    def test_a_run_time_another_scheduler_claimed_is_not_started(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_model = self._load_cycle_model()
        self._make_due(process_model)

        with patch.object(BackgroundProcessingService, "_claim_scheduled_run", return_value=False):
            BackgroundProcessingService.do_start_scheduled_process_model_runs()

        assert self._instances(process_model) == []

    def test_a_timer_after_2038_is_scheduled(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_model = self._load_cycle_model()
        self._rewrite(process_model, '"R/2020-01-01T00:00:00Z/PT1H"', '"R/2099-01-01T00:00:00Z/PT1H"')

        DataSetupService.refresh_process_model_caches()

        schedule = self._schedule(process_model)
        assert schedule.timer_start_at_in_seconds == 4070908800  # 2099-01-01T00:00:00Z
        assert schedule.next_run_at_in_seconds == 4070908800

    def test_a_timer_is_read_as_a_literal_and_never_evaluated(self, app: Flask) -> None:
        assert ProcessModelScheduleService.parse_cycle(' "R3/2020-01-01T00:00:00Z/PT1H" ') == (3, FIXTURE_START, HOUR)
        side_effect = "(__builtins__['__import__'].__globals__['os'].getcwd(), 'R/2020-01-01T00:00:00Z/PT1H')[1]"
        with patch("os.getcwd") as getcwd:
            with pytest.raises(ProcessModelScheduleError, match="not a quoted value"):
                ProcessModelScheduleService.parse_cycle(side_effect)
        getcwd.assert_not_called()
        with pytest.raises(ProcessModelScheduleError, match="not a string"):
            ProcessModelScheduleService.parse_cycle("3600")

    def test_a_utc_time_with_z_is_read_on_every_python_version(self, app: Flask) -> None:
        # datetime.fromisoformat reads a Z only from Python 3.11 on.
        assert (
            ProcessModelScheduleService._utc_offset_for_z("R3/2020-01-01T00:00:00Z/PT1H") == "R3/2020-01-01T00:00:00+00:00/PT1H"
        )
        assert ProcessModelScheduleService._utc_offset_for_z("R/PT1H/2020-01-01T00:00z") == "R/PT1H/2020-01-01T00:00+00:00"
        assert ProcessModelScheduleService._utc_offset_for_z("R/2020-01-01T00:00:00Z--PT1H") == (
            "R/2020-01-01T00:00:00+00:00--PT1H"
        )
        assert ProcessModelScheduleService._utc_offset_for_z("R/PT8H") == "R/PT8H"
        assert ProcessModelScheduleService.parse_cycle('"R3/2020-01-01T00:00:00Z/PT1H"') == (3, FIXTURE_START, HOUR)

    def test_next_run_at_counts_runs_from_the_start(self, app: Flask) -> None:
        schedule = ProcessModelScheduleModel(max_runs=3, timer_start_at_in_seconds=1000, interval_in_seconds=100)
        assert ProcessModelScheduleService.next_run_at(schedule, 0) == 1000
        assert ProcessModelScheduleService.next_run_at(schedule, 1000) == 1000
        assert ProcessModelScheduleService.next_run_at(schedule, 1001) == 1100
        assert ProcessModelScheduleService.next_run_at(schedule, 1200) == 1200
        assert ProcessModelScheduleService.next_run_at(schedule, 1201) is None
        assert ProcessModelScheduleService.next_run_after(schedule, 1000) == 1100
        assert ProcessModelScheduleService.next_run_after(schedule, 1200) is None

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

    def test_schedule_list_api(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        process_model = self._load_cycle_model()

        response = client.get("/v1.0/process-model-schedules", headers=self.logged_in_headers(with_super_admin_user))

        assert response.status_code == 200
        (result,) = response.json()["results"]
        assert result["process_model_identifier"] == process_model.id
        assert result["bpmn_timer_expression"] == '"R/2020-01-01T00:00:00Z/PT1H"'
        assert result["next_run_at_in_seconds"] == self._schedule(process_model).next_run_at_in_seconds
        assert result["last_process_instance"] is None

    @pytest.mark.parametrize("numeric_ids_hidden", [False, True])
    def test_schedule_list_api_shows_the_external_id_of_the_last_instance(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
        numeric_ids_hidden: bool,
    ) -> None:
        process_model = self._load_cycle_model()
        instance = ProcessInstanceService.create_process_instance_from_process_model_identifier(
            process_model.id, with_super_admin_user
        )

        with self.app_config_mock(app, HIDE_NUMERIC_IDS_CONFIG_KEY, numeric_ids_hidden):
            response = client.get("/v1.0/process-model-schedules", headers=self.logged_in_headers(with_super_admin_user))

        assert response.status_code == 200
        (result,) = response.json()["results"]
        assert instance.guid is not None
        expected_id = instance.guid if numeric_ids_hidden else instance.id
        assert result["last_process_instance"]["id"] == expected_id

    def test_a_primary_process_change_whose_schedule_cannot_be_refreshed_reports_it(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        self._load_cycle_model()

        with patch.object(
            DataSetupService,
            "refresh_single_process_model_cache",
            return_value=[("test_group/cycle-timer", "database is down")],
        ):
            response = client.put(
                "/v1.0/process-models/test_group:cycle-timer",
                headers=self.logged_in_headers(with_super_admin_user),
                json={"primary_process_id": "cycle_timer"},
            )

        assert response.status_code == 500
        assert response.json()["error_code"] == "process_model_cache_refresh_failed"
        assert "database is down" in response.json()["message"]

    def _load_cycle_model(self) -> ProcessModelInfo:
        process_model = load_test_spec(
            "test_group/cycle-timer",
            process_model_source_directory="cycle-timer",
            primary_file_name="cycle_timer.bpmn",
        )
        DataSetupService.refresh_single_process_model_cache(process_model.id)
        return process_model

    def _schedule(self, process_model: ProcessModelInfo) -> ProcessModelScheduleModel:
        schedule: ProcessModelScheduleModel = ProcessModelScheduleModel.query.filter_by(
            process_model_identifier=process_model.id
        ).one()
        return schedule

    def _make_due_by_id(self, process_model_identifier: str) -> None:
        schedule = ProcessModelScheduleModel.query.filter_by(process_model_identifier=process_model_identifier).one()
        schedule.next_run_at_in_seconds = round(time.time()) - 1
        db.session.commit()

    def _make_due(self, process_model: ProcessModelInfo) -> None:
        self._schedule(process_model).next_run_at_in_seconds = round(time.time()) - 1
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
        bpmn_path = FileSystemService.full_path_to_process_model_file(process_model)
        with open(bpmn_path) as file:
            bpmn = file.read()
        start = bpmn.index("<bpmn:timerEventDefinition")
        end = bpmn.index("</bpmn:timerEventDefinition>") + len("</bpmn:timerEventDefinition>")
        self._removed_timer = bpmn[start:end]
        with open(bpmn_path, "w") as file:
            file.write(bpmn[:start] + "<!-- timer -->" + bpmn[end:])

    def _restore_timer(self, process_model: ProcessModelInfo) -> None:
        self._rewrite(process_model, "<!-- timer -->", self._removed_timer)

    def _run(self, process_instance: ProcessInstanceModel) -> ProcessInstanceRuntime:
        runtime, _ = ProcessInstanceService.run_process_instance_with_runtime(process_instance)
        assert runtime is not None
        return runtime
