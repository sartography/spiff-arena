from flask.app import Flask
from starlette.testclient import TestClient

from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.models.process_instance_event import ProcessInstanceEventType
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.services.process_instance_event_service import ProcessInstanceEventService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec


class TestProcessInstanceEventsController(BaseTest):
    def test_process_instance_migration_event_list(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        process_model, process_instance_id = self.create_and_run_process_instance(
            client=client,
            user=with_super_admin_user,
            process_model_id="migration-test-with-subprocess",
            bpmn_file_name="migration-initial.bpmn",
        )
        process_instance = ProcessInstanceModel.query.filter_by(id=process_instance_id).first()
        assert process_instance is not None

        number_of_events = 3
        for ii in range(number_of_events):
            ProcessInstanceEventService.add_event_to_process_instance(
                process_instance,
                ProcessInstanceEventType.process_instance_migrated.value,
                migration_details={
                    "initial_git_revision": f"rev{ii}",
                    "initial_bpmn_process_hash": f"hash{ii}",
                    "target_git_revision": f"rev{ii + 1}",
                    "target_bpmn_process_hash": f"hash{ii + 1}",
                },
            )
        # add random event to ensure it does not come back from api
        ProcessInstanceEventService.add_event_to_process_instance(
            process_instance,
            ProcessInstanceEventType.process_instance_resumed.value,
        )

        response = client.get(
            f"/v1.0/process-instance-events/{process_model.modified_process_model_identifier()}/{process_instance.id}/migration",
            headers=self.logged_in_headers(with_super_admin_user),
        )
        assert response.status_code == 200
        assert response.json()
        events = response.json()["results"]
        assert len(events) == number_of_events

        # events are returned newest first so reverse order to make checking easier
        events.reverse()
        for ii in range(number_of_events):
            assert events[ii]["initial_git_revision"] == f"rev{ii}"
            assert events[ii]["initial_bpmn_process_hash"] == f"hash{ii}"
            assert events[ii]["target_git_revision"] == f"rev{ii + 1}"
            assert events[ii]["target_bpmn_process_hash"] == f"hash{ii + 1}"
            assert events[ii]["username"] == with_super_admin_user.username

    def test_error_details_must_belong_to_the_instance_in_the_url(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        process_model = load_test_spec("test_group/hello_world", process_model_source_directory="hello_world")
        failed = self.create_process_instance_from_process_model(process_model)
        other = self.create_process_instance_from_process_model(process_model)
        event, _ = ProcessInstanceEventService.add_event_to_process_instance(
            failed, ProcessInstanceEventType.task_failed.value, exception=ValueError("failure in another instance")
        )
        db.session.commit()
        url = f"/v1.0/event-error-details/{process_model.modified_process_model_identifier()}"
        headers = self.logged_in_headers(with_super_admin_user)
        assert client.get(f"{url}/{failed.id}/{event.id}", headers=headers).status_code == 200
        response = client.get(f"{url}/{other.id}/{event.id}", headers=headers)
        assert response.status_code == 400
        assert response.json()["error_code"] == "process_instance_event_cannot_be_found"
