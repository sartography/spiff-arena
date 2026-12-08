import os
import re
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import Flask
from lxml import etree  # type: ignore

from spiffworkflow_backend.models.process_group import ProcessGroup
from spiffworkflow_backend.services.authorization_service import AuthorizationService
from spiffworkflow_backend.services.file_system_service import FileSystemService
from spiffworkflow_backend.services.process_model_service import ProcessModelService
from spiffworkflow_backend.services.process_model_service import ProcessModelWithInstancesNotDeletableError
from spiffworkflow_backend.services.user_service import UserService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec


class TestProcessModelService(BaseTest):
    def test_get_process_groups_rejects_paths_outside_root(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        root_path = tmp_path / "root"
        escaped_group = tmp_path / "outside" / "escaped_group"
        root_path.mkdir()
        escaped_group.mkdir(parents=True)
        (escaped_group / ProcessModelService.PROCESS_GROUP_JSON_FILE).write_text('{"display_name": "escaped"}')
        monkeypatch.setattr(FileSystemService, "root_path", staticmethod(lambda: str(root_path)))

        assert ProcessModelService.get_process_groups(str(tmp_path / "outside")) == []
        assert ProcessModelService.get_process_groups(os.path.join("..", "outside")) == []

    def test_get_process_groups_returns_empty_when_process_group_id_is_a_file(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        os.makedirs(ProcessModelService.root_path(), exist_ok=True)
        file_valued_process_group_id = "file_valued_process_group"
        with open(os.path.join(ProcessModelService.root_path(), file_valued_process_group_id), "w"):
            pass

        assert ProcessModelService.get_process_groups(file_valued_process_group_id) == []

    def test_get_process_groups_user_has_permissions_to_avoids_quadratic_permission_scans(
        self,
        app: Flask,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        branch_count = 50
        process_groups = [
            ProcessGroup(
                id="root",
                display_name="root",
                process_groups=[
                    ProcessGroup(
                        id=f"root/branch_{branch_index:03d}",
                        display_name=f"root/branch_{branch_index:03d}",
                        process_groups=[
                            ProcessGroup(
                                id=f"root/branch_{branch_index:03d}/leaf",
                                display_name=f"root/branch_{branch_index:03d}/leaf",
                            )
                        ],
                    )
                    for branch_index in range(branch_count)
                ],
            )
        ]

        permission_assignments = []
        for branch_index in range(branch_count):
            modified_branch_identifier = f"root:branch_{branch_index:03d}"
            permission_assignments.append(
                SimpleNamespace(
                    permission="read",
                    grant_type="permit",
                    permission_target=SimpleNamespace(uri=f"/process-models/{modified_branch_identifier}:leaf:model"),
                )
            )
            if branch_index % 2 == 1:
                permission_assignments.append(
                    SimpleNamespace(
                        permission="read",
                        grant_type="deny",
                        permission_target=SimpleNamespace(uri=f"/process-groups/{modified_branch_identifier}"),
                    )
                )

        matcher_call_count = 0
        original_matcher = AuthorizationService.target_uri_matches_actual_uri

        def counted_matcher(target_uri: str, actual_uri: str) -> bool:
            nonlocal matcher_call_count
            matcher_call_count += 1
            return original_matcher(target_uri, actual_uri)

        monkeypatch.setattr(AuthorizationService, "target_uri_matches_actual_uri", counted_matcher)

        with app.app_context():
            permitted_groups = ProcessModelService.get_process_groups_user_has_permissions_to(
                process_groups=process_groups,
                permission_assignments=permission_assignments,
                permission_to_check="read",
                permission_base_uri="/process-groups",
            )

        assert [group.id for group in permitted_groups] == ["root"]
        assert [group.id for group in permitted_groups[0].process_groups] == [
            f"root/branch_{branch_index:03d}" for branch_index in range(branch_count) if branch_index % 2 == 0
        ]
        assert [group.id for group in permitted_groups[0].process_groups[0].process_groups] == ["root/branch_000/leaf"]
        assert matcher_call_count <= 500

    def test_process_group_delete_bulk_checks_nested_models_for_instances(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.create_process_group("bulk_delete_group")

        nested_models = [
            SimpleNamespace(id="bulk_delete_group/model_one"),
            SimpleNamespace(id="bulk_delete_group/model_two"),
            SimpleNamespace(id="bulk_delete_group/model_three"),
        ]

        class QueryStub:
            def __init__(self) -> None:
                self.filter_call_count = 0
                self.filtered_identifiers: list[str] = []

            def with_entities(self, *_args: object) -> "QueryStub":
                return self

            def filter(self, criterion: object) -> "QueryStub":
                self.filter_call_count += 1
                right_value = getattr(getattr(criterion, "right", None), "value", None)
                if isinstance(right_value, list):
                    self.filtered_identifiers = right_value
                elif right_value is not None:
                    self.filtered_identifiers = [right_value]
                return self

            def all(self) -> list[tuple[str]]:
                if "bulk_delete_group/model_two" in self.filtered_identifiers:
                    return [("bulk_delete_group/model_two",)]
                return []

        query_stub = QueryStub()
        monkeypatch.setattr(ProcessModelService, "_ProcessModelService__get_all_nested_models", lambda _path: nested_models)
        monkeypatch.setattr(
            __import__("spiffworkflow_backend.models.process_instance", fromlist=["ProcessInstanceModel"]).ProcessInstanceModel,
            "query",
            query_stub,
        )

        with pytest.raises(ProcessModelWithInstancesNotDeletableError, match="bulk_delete_group"):
            ProcessModelService.process_group_delete("bulk_delete_group")

        assert query_stub.filter_call_count == 1
        assert query_stub.filtered_identifiers == [model.id for model in nested_models]

    def test_can_update_specified_attributes(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            "test_group/hello_world",
            bpmn_file_name="hello_world.bpmn",
            process_model_source_directory="hello_world",
        )
        assert process_model.display_name == "test_group/hello_world"

        primary_process_id = process_model.primary_process_id
        assert primary_process_id == "Process_HelloWorld"

        ProcessModelService.update_process_model(process_model, {"display_name": "new_name"})

        assert process_model.display_name == "new_name"
        assert process_model.primary_process_id == primary_process_id

    def test_can_get_file_contents(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            "test_group/hello_world",
            bpmn_file_name="hello_world.bpmn",
            process_model_source_directory="hello_world",
        )
        assert process_model.display_name == "test_group/hello_world"

        primary_process_id = process_model.primary_process_id
        assert primary_process_id == "Process_HelloWorld"

        process_models = ProcessModelService.get_process_models(recursive=True, include_files=True)
        assert len(process_models) == 1

        pm_string = app.json.dumps(process_models[0])
        pm_dict = app.json.loads(pm_string)
        assert len(pm_dict["files"]) == 1
        file = pm_dict["files"][0]
        assert re.search("hello", file["file_contents"]) is not None

    def test_can_get_sub_process_groups_when_no_permission_to_parent(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        user = self.find_or_create_user(username="user_one")
        user_group = UserService.find_or_create_group("group_one")
        noread = "DENY:read"
        UserService.add_user_to_group(user, user_group)
        AuthorizationService.add_permission_from_uri_or_macro(user_group.identifier, "read", "PG:a1:b2:c2")
        AuthorizationService.add_permission_from_uri_or_macro(user_group.identifier, "read", "PG:a1:b2:c3:d1")
        AuthorizationService.add_permission_from_uri_or_macro(user_group.identifier, noread, "PG:a1:b2:c4")
        AuthorizationService.add_permission_from_uri_or_macro(user_group.identifier, "read", "PG:a1:b2:c4:d1")

        self.create_process_group("a1")
        self.create_process_group("a1/b1")
        self.create_process_group("a1/b2")
        self.create_process_group("a1/b3")
        self.create_process_group("a1/b2/c1")
        self.create_process_group("a1/b2/c2")
        self.create_process_group("a1/b2/c3")
        self.create_process_group("a1/b2/c4")
        self.create_process_group("a1/b2/c3/d1")
        self.create_process_group("a1/b2/c4/d1")

        process_groups = ProcessModelService.get_process_groups_for_api(user=user)
        assert len(process_groups) == 1
        assert process_groups[0].id == "a1"

        process_groups = ProcessModelService.get_process_groups_for_api("a1", user=user)
        assert len(process_groups) == 1
        assert process_groups[0].id == "a1/b2"

        process_groups = ProcessModelService.get_process_groups_for_api("a1/b2", user=user)
        pg_identifiers = [pg.id for pg in process_groups]
        assert len(pg_identifiers) == 2
        assert pg_identifiers == ["a1/b2/c2", "a1/b2/c3"]

        process_groups = ProcessModelService.get_process_groups_for_api("a1/b2/c4", user=user)
        assert len(process_groups) == 0
        process_groups = ProcessModelService.get_process_groups_for_api("a1/b2/c4/d1", user=user)
        assert len(process_groups) == 0

    def test_can_get_sub_process_models_when_no_permission_to_parent(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        user = self.find_or_create_user(username="user_one")
        user_group = UserService.find_or_create_group("group_one")
        noread = "DENY:read"
        UserService.add_user_to_group(user, user_group)
        AuthorizationService.add_permission_from_uri_or_macro(user_group.identifier, "read", "PM:a1:b2:pm3")
        AuthorizationService.add_permission_from_uri_or_macro(user_group.identifier, noread, "PM:a1:b2:pm4")
        AuthorizationService.add_permission_from_uri_or_macro(user_group.identifier, "DENY:read", "PM:a1:b3:c2")

        self.create_process_group("a1")
        self.create_process_group("a1/b1")
        self.create_process_group("a1/b2")
        self.create_process_group("a1/b3")
        self.create_process_model("a1/b2/pm1")
        self.create_process_model("a1/b2/pm2")
        self.create_process_model("a1/b2/pm3")
        self.create_process_model("a1/b2/pm4")
        self.create_process_group("a1/b3/c2")
        self.create_process_group("a1/b3/c2/pm1")

        process_groups = ProcessModelService.get_process_groups_for_api(user=user)
        assert len(process_groups) == 1
        assert process_groups[0].id == "a1"

        process_groups = ProcessModelService.get_process_groups_for_api("a1", user=user)
        pg_identifiers = [pg.id for pg in process_groups]
        assert len(pg_identifiers) == 1
        assert process_groups[0].id == "a1/b2"

    def test_get_process_models_for_api(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        user = BaseTest.create_user_with_permission("super_admin")
        process_model = load_test_spec(
            "test_group/hello_world",
            bpmn_file_name="hello_world.bpmn",
            process_model_source_directory="hello_world",
        )
        assert process_model.display_name == "test_group/hello_world"

        primary_process_id = process_model.primary_process_id
        assert primary_process_id == "Process_HelloWorld"

        process_models = ProcessModelService.get_process_models_for_api(user=user, recursive=True, filter_runnable_by_user=True)
        assert len(process_models) == 1
        assert process_model.primary_process_id == primary_process_id

        process_model = load_test_spec(
            "test_group/sample",
            bpmn_file_name="sample.bpmn",
            process_model_source_directory="sample",
        )

        # this model should not show up in results because it has no primary_file_name
        ProcessModelService.update_process_model(process_model, {"primary_file_name": None})
        process_models = ProcessModelService.get_process_models_for_api(user=user, recursive=True, filter_runnable_by_user=True)
        assert len(process_models) == 1

        process_model = load_test_spec(
            "non_executable/non_executable",
            bpmn_file_name="non_executable.bpmn",
            process_model_source_directory="non_executable",
        )

        # this model should not show up in results because it is not executable
        process_models = ProcessModelService.get_process_models_for_api(user=user, recursive=True, filter_runnable_by_user=True)
        assert len(process_models) == 1

    def test_process_model_identifiers_with_permission_for_user_respects_deny(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        user = self.find_or_create_user("deny_user")
        UserService.add_user_to_group_by_group_identifier(user, "deny_group")
        AuthorizationService.add_permission_from_uri_or_macro("deny_group", "create", "/process-instances/*")
        AuthorizationService.add_permission_from_uri_or_macro("deny_group", "DENY:create", "/process-instances/a:denied")

        permitted = ProcessModelService.process_model_identifiers_with_permission_for_user(
            user=user,
            permission_to_check="create",
            permission_base_uri="/v1.0/process-instances",
            process_model_identifiers=["a/allowed", "a/denied"],
        )
        assert permitted == ["a/allowed"]

    def test_permission_fast_paths_need_a_grant_that_covers_every_id(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        user = self.find_or_create_user("prefix_user")
        UserService.add_user_to_group_by_group_identifier(user, "prefix_group")
        # a partial prefix: it covers ids starting with "a", not every id
        AuthorizationService.add_permission_from_uri_or_macro("prefix_group", "create", "/process-instances/a*")
        AuthorizationService.add_permission_from_uri_or_macro("prefix_group", "read", "/process-groups/a*")
        for process_group_id in ["a_group", "b_group"]:
            self.create_process_group(process_group_id)

        # a sample id that starts with "a" used to make the fast path return every id
        with patch("uuid.uuid4", return_value=uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")):
            permitted = ProcessModelService.process_model_identifiers_with_permission_for_user(
                user=user,
                permission_to_check="create",
                permission_base_uri="/v1.0/process-instances",
                process_model_identifiers=["a/allowed", "b/not_allowed"],
            )
            process_groups = ProcessModelService.get_process_groups_for_api(user=user)
        assert permitted == ["a/allowed"]
        # the per-group check only counts wildcards that end at a ":" boundary, so neither group is listed
        assert "b_group" not in [process_group.id for process_group in process_groups]

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="tmp file path is not valid xml for windows and it doesn't matter",
    )
    def test_does_not_evaluate_entities(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        string_replacement = b"THIS_STRING_SHOULD_NOT_EXIST_ITS_SECRET"
        tmp_file = os.path.normpath(self.get_test_data_file_full_path("file_to_inject", "xml_with_entity"))
        file_contents = self.get_test_data_file_contents("invoice.bpmn", "xml_with_entity")
        file_contents = file_contents.decode("utf-8").replace("{{FULL_PATH_TO_FILE}}", tmp_file).encode()
        etree_element = ProcessModelService.get_etree_from_xml_bytes(file_contents)
        assert string_replacement not in etree.tostring(etree_element)
