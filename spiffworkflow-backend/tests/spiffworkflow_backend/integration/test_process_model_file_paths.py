import os

import pytest
from flask.app import Flask
from starlette.testclient import TestClient

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.models.reference_cache import ReferenceCacheModel
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.services.file_system_service import FileSystemService
from spiffworkflow_backend.services.spec_file_service import SpecFileService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest


class TestProcessModelFilePaths(BaseTest):
    def test_file_name_cannot_leave_process_model_directory(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        model_a = self.create_group_and_model_with_bpmn(
            client, with_super_admin_user, "group-a", "model-a", "hello_world.bpmn", "hello_world"
        )
        model_b = self.create_group_and_model_with_bpmn(
            client, with_super_admin_user, "group-b", "model-b", "random_fact.bpmn", "random_fact"
        )
        user = self.find_or_create_user("model_a_editor")
        for target_uri in ["/v1.0/process-models/group-a:model-a", "/v1.0/process-models/group-a:model-a/*"]:
            self.add_permissions_to_user(user, target_uri=target_uri, permission_names=["create", "read", "update"])

        root_path = FileSystemService.root_path()
        model_b_json_path = os.path.join(root_path, "group-b", "model-b", "process_model.json")
        with open(model_b_json_path) as f:
            model_b_json_before = f.read()
        outside_root_path = os.path.abspath(os.path.join(root_path, "..", "outside_spec_root", "planted.json"))

        bad_file_names = [
            "../../group-b/model-b/process_model.json",
            "../../../outside_spec_root/planted.json",
            "/../../group-b/model-b/planted.json",
            "subdir/../../../group-b/model-b/planted.json",
        ]
        for file_name in bad_file_names:
            response = client.post(
                "/v1.0/process-models/group-a:model-a/files",
                files=[("file", (file_name, b'{"display_name": "changed"}'))],
                headers=self.logged_in_headers(user),
            )
            assert response.status_code == 400, file_name
            assert response.json()["error_code"] == "invalid_file_name"

            # PUT uses the multipart file name, not the one in the url
            response = client.put(
                "/v1.0/process-models/group-a:model-a/files/whatever.json",
                files=[("file", (file_name, b'{"display_name": "changed"}'))],
                headers=self.logged_in_headers(user),
            )
            assert response.status_code == 400, file_name
            assert response.json()["error_code"] == "invalid_file_name"

        with open(model_b_json_path) as f:
            assert f.read() == model_b_json_before
        assert not os.path.exists(os.path.join(root_path, "group-b", "model-b", "planted.json"))
        assert not os.path.exists(outside_root_path)
        assert not os.path.exists(os.path.dirname(outside_root_path))

        # a bpmn file that escapes must fail before its references are cached
        with open(os.path.join(root_path, "group-b", "model-b", "random_fact.bpmn"), "rb") as f:
            bpmn_contents = f.read().replace(b'id="Process_1ds61df"', b'id="planted_process"')
        with pytest.raises(ApiError) as exception:
            SpecFileService.update_file(model_a, "../../group-b/model-b/planted.bpmn", bpmn_contents)
        assert exception.value.error_code == "invalid_file_name"
        assert ReferenceCacheModel.query.filter_by(identifier="planted_process").first() is None

        # names that stay inside the model directory still work
        with pytest.raises(ApiError):
            FileSystemService.full_file_path(model_b, ".")
        assert FileSystemService.full_file_path(model_b, "sub/../random_fact.bpmn") == os.path.join(
            root_path, "group-b", "model-b", "random_fact.bpmn"
        )
        response = client.post(
            "/v1.0/process-models/group-a:model-a/files",
            files=[("file", ("notes.json", b"{}"))],
            headers=self.logged_in_headers(user),
        )
        assert response.status_code == 201
        assert os.path.isfile(os.path.join(root_path, "group-a", "model-a", "notes.json"))
