import re
from pathlib import Path

import pytest
import yaml
from connexion.utils import get_function_from_name
from flask.app import Flask
from starlette.testclient import TestClient

import spiffworkflow_backend
from spiffworkflow_backend.helpers.public_process_instance_id import CONFIG_KEY
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.services.process_instance_public_id_service import ProcessInstancePublicIdService
from spiffworkflow_backend.services.process_instance_public_id_service import resolve_handler
from spiffworkflow_backend.services.process_model_service import ProcessModelService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest

UUID_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class TestProcessInstancePublicIds(BaseTest):
    def _start_manual_task_instance(self, client: TestClient, user: UserModel) -> tuple[str, ProcessInstanceModel]:
        process_model, process_instance_id = self.create_and_run_process_instance(
            client=client,
            user=user,
            process_group_id="public_ids",
            process_model_id="manual_task",
            bpmn_file_location="manual_task",
        )
        process_instance = ProcessInstanceModel.query.filter_by(id=process_instance_id).first()
        assert process_instance is not None
        return self.modify_process_identifier_for_path_param(process_model.id), process_instance

    def test_numeric_ids_are_hidden_when_enabled(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        modified_model_id, process_instance = self._start_manual_task_instance(client, with_super_admin_user)
        guid = process_instance.guid
        assert guid is not None
        headers = self.logged_in_headers(with_super_admin_user)

        with self.app_config_mock(app, CONFIG_KEY, True):
            # the numeric id no longer works in paths, the guid does
            response = client.get(f"/v1.0/process-instances/{modified_model_id}/{process_instance.id}", headers=headers)
            assert response.status_code == 404
            response = client.get(f"/v1.0/process-instances/{modified_model_id}/{guid}", headers=headers)
            assert response.status_code == 200
            assert response.json()["id"] == guid

            response = client.get(f"/v1.0/process-instances/find-by-id/{guid}", headers=headers)
            assert response.status_code == 200
            assert response.json()["process_instance"]["id"] == guid
            response = client.get(f"/v1.0/process-instances/find-by-id/{process_instance.id}", headers=headers)
            assert response.status_code == 404

            # the instance must belong to the model in the path: permissions are granted on that path
            response = client.get(f"/v1.0/process-instances/other:model/{guid}", headers=headers)
            assert response.status_code == 404
            response = client.delete(f"/v1.0/process-instances/reports/{guid}", headers=headers)
            assert response.status_code == 404
            assert ProcessInstanceModel.query.filter_by(id=process_instance.id).first() is not None

            # non-canonical and unknown guids name nothing
            for bad_id in [guid.upper(), "00000000-0000-4000-8000-000000000000", "not-a-guid"]:
                response = client.get(f"/v1.0/process-instances/{modified_model_id}/{bad_id}", headers=headers)
                assert response.status_code == 404, bad_id

            # list responses carry guids, not numbers
            response = client.get(f"/v1.0/tasks?process_instance_id={guid}", headers=headers)
            assert response.status_code == 200
            results = response.json()["results"]
            assert len(results) == 1
            assert results[0]["process_instance_id"] == guid
            task_guid = results[0]["id"]

            response = client.get(f"/v1.0/tasks?process_instance_id={process_instance.id}", headers=headers)
            assert response.status_code == 404

            response = client.get(f"/v1.0/tasks/{guid}/{task_guid}", headers=headers)
            assert response.status_code == 200
            assert response.json()["process_instance_id"] == guid

            response = self.post_to_process_instance_list(client, with_super_admin_user)
            assert [r["id"] for r in response.json()["results"]] == [guid]

            response = client.get(f"/v1.0/logs/{modified_model_id}/{guid}?events=true", headers=headers)
            assert response.status_code == 200
            logs = response.json()["results"]
            assert len(logs) > 0
            assert {log["process_instance_id"] for log in logs} == {guid}

            response = client.put(f"/v1.0/tasks/{guid}/{task_guid}", headers=headers, json={})
            assert response.status_code == 200
            assert response.json()["process_instance_id"] == guid

            # starting an instance: create and run both answer with the guid
            response = self.create_process_instance_from_process_model_id_with_api(
                client, self.un_modify_modified_process_identifier_for_path_param(modified_model_id), headers
            )
            new_guid = response.json()["id"]
            assert UUID_PATTERN.match(new_guid)
            response = client.post(f"/v1.0/process-instances/{modified_model_id}/{new_guid}/run", headers=headers)
            assert response.status_code == 200
            assert response.json()["id"] == new_guid

    def test_report_with_oldest_open_task_uses_internal_id(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        _, process_instance = self._start_manual_task_instance(client, with_super_admin_user)
        report_metadata = self.empty_report_metadata_body()
        report_metadata["filter_by"] = [{"field_name": "with_oldest_open_task", "field_value": True, "operator": "equals"}]
        with self.app_config_mock(app, CONFIG_KEY, True):
            response = self.post_to_process_instance_list(client, with_super_admin_user, report_metadata=report_metadata)
        results = response.json()["results"]
        assert len(results) == 1
        assert results[0]["id"] == process_instance.guid
        assert results[0]["task_title"] is not None or results[0]["task_name"] is not None

    def test_disabled_keeps_numeric_ids(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        modified_model_id, process_instance = self._start_manual_task_instance(client, with_super_admin_user)
        headers = self.logged_in_headers(with_super_admin_user)
        response = client.get(f"/v1.0/process-instances/{modified_model_id}/{process_instance.id}", headers=headers)
        assert response.status_code == 200
        assert response.json()["id"] == process_instance.id
        response = client.get(f"/v1.0/process-instances/{modified_model_id}/{process_instance.guid}", headers=headers)
        assert response.status_code == 404
        response = client.get(f"/v1.0/tasks?process_instance_id={process_instance.id}", headers=headers)
        assert response.json()["results"][0]["process_instance_id"] == process_instance.id

    def test_rows_without_a_guid_get_one(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        _, process_instance = self._start_manual_task_instance(client, with_super_admin_user)
        other_process_instance = self.create_process_instance_from_process_model(
            process_model=ProcessModelService.get_process_model(process_instance.process_model_identifier),
            user=with_super_admin_user,
        )
        existing_guid = other_process_instance.guid
        process_instance.guid = None
        db.session.commit()

        with self.app_config_mock(app, CONFIG_KEY, True):
            # a row the backfill has not reached yet shows no id: never the numeric one
            response = self.post_to_process_instance_list(client, with_super_admin_user)
            ids = sorted([r["id"] for r in response.json()["results"]], key=str)
            assert ids == sorted([existing_guid, None], key=str)

            # building a link (inside the engine) gives the row its guid instead of failing the task
            link_guid = ProcessInstancePublicIdService.public_id_for_url(process_instance.id)
            assert UUID_PATTERN.match(str(link_guid))
            assert ProcessInstancePublicIdService.public_id_for_url(process_instance.id) == link_guid
            db.session.rollback()

        assert ProcessInstancePublicIdService.backfill_guids(batch_size=1) == 1
        assert ProcessInstancePublicIdService.backfill_guids(batch_size=1) == 0
        db.session.expire_all()
        assert UUID_PATTERN.match(str(ProcessInstanceModel.query.filter_by(id=process_instance.id).one().guid))
        assert other_process_instance.guid == existing_guid

    @pytest.mark.parametrize("enabled", [True, False])
    def test_internal_id(self, app: Flask, with_db_and_bpmn_file_cleanup: None, enabled: bool) -> None:
        with self.app_config_mock(app, CONFIG_KEY, enabled):
            with pytest.raises(Exception) as exception:
                ProcessInstancePublicIdService.internal_id("12abc")
            assert getattr(exception.value, "status_code", None) == 404
            if not enabled:
                assert ProcessInstancePublicIdService.internal_id("12") == 12


def _spec() -> dict:
    with open(Path(spiffworkflow_backend.__file__).parent / "api.yml") as f:
        spec: dict = yaml.safe_load(f)
    return spec


def _operations(path_item: dict) -> dict:
    return {method: operation for method, operation in path_item.items() if method != "parameters"}


def test_every_process_instance_id_param_is_a_string_and_resolved() -> None:
    """api.yml declares process_instance_id params as strings (so a guid reaches the resolver), and every handler
    that takes one is wrapped by the resolver."""
    checked = 0
    for path, path_item in _spec()["paths"].items():
        for method, operation in _operations(path_item).items():
            params = path_item.get("parameters", []) + operation.get("parameters", [])
            if not any(p["name"] == "process_instance_id" for p in params):
                continue
            for param in params:
                if param["name"] == "process_instance_id":
                    assert param["schema"]["type"] == "string", f"{method} {path}"
            operation_id = operation["operationId"]
            function = get_function_from_name(operation_id)
            resolved = resolve_handler(operation_id)
            if operation_id.endswith("authentication_controller.login"):
                assert resolved is function
            else:
                assert resolved is not function, f"{operation_id} is not wrapped"
                assert resolved.__name__ == function.__name__
                assert resolved.__module__ == function.__module__
            checked += 1
    assert checked > 30


def test_no_process_instance_id_route_hides_a_later_route() -> None:
    """connexion routes requests in api.yml order, and a string {process_instance_id} matches any segment.

    So a route with a literal where an earlier route has {process_instance_id} (like /process-instances/reports/columns
    after /process-instances/{modified_process_model_identifier}/{process_instance_id}) must come first.
    """
    paths = list(_spec()["paths"].items())
    for index, (earlier_path, earlier_item) in enumerate(paths):
        earlier_segments = earlier_path.strip("/").split("/")
        if "{process_instance_id}" not in earlier_segments:
            continue
        for later_path, later_item in paths[index + 1 :]:
            later_segments = later_path.strip("/").split("/")
            if len(later_segments) != len(earlier_segments):
                continue
            if not set(_operations(earlier_item)) & set(_operations(later_item)):
                continue
            hidden = True
            literal_under_instance_id = False
            for earlier_segment, later_segment in zip(earlier_segments, later_segments, strict=True):
                if earlier_segment == later_segment:
                    continue
                if earlier_segment.startswith("{") and not later_segment.startswith("{"):
                    literal_under_instance_id = literal_under_instance_id or earlier_segment == "{process_instance_id}"
                    continue
                hidden = False
                break
            assert not (hidden and literal_under_instance_id), f"{earlier_path} hides {later_path}"
