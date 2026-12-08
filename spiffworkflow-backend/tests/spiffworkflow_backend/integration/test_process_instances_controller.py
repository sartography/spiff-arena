import os

from flask.app import Flask
from starlette.testclient import TestClient

from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.models.process_instance import ProcessInstanceStatus
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.services.authorization_service import AuthorizationService
from spiffworkflow_backend.services.process_instance_runtime import ProcessInstanceRuntime
from spiffworkflow_backend.services.spec_file_service import SpecFileService
from spiffworkflow_backend.services.user_service import UserService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec


class TestProcessInstancesController(BaseTest):
    def test_find_by_id(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        user_one = self.create_user_with_permission(username="user_one", target_uri="/process-instances/find-by-id/*")
        user_two = self.create_user_with_permission(username="user_two", target_uri="/process-instances/find-by-id/*")

        process_model = load_test_spec(
            process_model_id="group/sample",
            process_model_source_directory="sample",
        )
        process_instance = self.create_process_instance_from_process_model(process_model=process_model, user=user_one)

        response = client.get(
            f"/v1.0/process-instances/find-by-id/{process_instance.id}",
            headers=self.logged_in_headers(user_one),
        )
        assert response.status_code == 200
        assert response.json()
        assert "process_instance" in response.json()
        assert response.json()["process_instance"]["id"] == process_instance.id
        assert response.json()["uri_type"] == "for-me"

        response = client.get(
            f"/v1.0/process-instances/find-by-id/{process_instance.id}",
            headers=self.logged_in_headers(user_two),
        )
        assert response.status_code == 400

        response = client.get(
            f"/v1.0/process-instances/find-by-id/{process_instance.id}",
            headers=self.logged_in_headers(with_super_admin_user),
        )
        assert response.status_code == 200
        assert response.json()
        assert "process_instance" in response.json()
        assert response.json()["process_instance"]["id"] == process_instance.id
        assert response.json()["uri_type"] is None

    def test_process_instance_migrate(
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
        runtime = ProcessInstanceRuntime(process_instance)
        assert "manual_task_two" not in runtime.bpmn_process_instance.spec.task_specs

        human_task_one = process_instance.active_human_tasks[0]
        assert human_task_one.task_model.task_definition.bpmn_identifier == "manual_task_one"

        new_file_path = os.path.join(
            app.instance_path,
            "..",
            "..",
            "tests",
            "data",
            "migration-test-with-subprocess",
            "migration-new.bpmn",
        )
        with open(new_file_path) as f:
            new_contents = f.read().encode()

        SpecFileService.update_file(
            process_model_info=process_model,
            file_name="migration-initial.bpmn",
            binary_data=new_contents,
            update_process_cache_only=True,
        )

        runtime.suspend()
        response = client.post(
            f"/v1.0/process-instance-migrate/{self.modify_process_identifier_for_path_param(process_instance.process_model_identifier)}/{process_instance_id}",
            headers=self.logged_in_headers(with_super_admin_user),
        )
        assert response.status_code == 200
        assert response.json() is not None

        runtime = ProcessInstanceRuntime(process_instance)
        human_task_one = process_instance.active_human_tasks[0]
        assert human_task_one.task_model.task_definition.bpmn_identifier == "manual_task_one"
        self.complete_next_manual_task(runtime)

        human_task_one = process_instance.active_human_tasks[0]
        assert human_task_one.task_model.task_definition.bpmn_identifier == "manual_task_two"
        self.complete_next_manual_task(runtime)

        assert process_instance.status == ProcessInstanceStatus.complete.value

    def test_process_instance_check_can_migrate(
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
        runtime = ProcessInstanceRuntime(process_instance)
        assert "manual_task_two" not in runtime.bpmn_process_instance.spec.task_specs

        human_task_one = process_instance.active_human_tasks[0]
        assert human_task_one.task_model.task_definition.bpmn_identifier == "manual_task_one"

        new_file_path = os.path.join(
            app.instance_path,
            "..",
            "..",
            "tests",
            "data",
            "migration-test-with-subprocess",
            "migration-new.bpmn",
        )
        with open(new_file_path) as f:
            new_contents = f.read().encode()

        SpecFileService.update_file(
            process_model_info=process_model,
            file_name="migration-initial.bpmn",
            binary_data=new_contents,
            update_process_cache_only=True,
        )

        response = client.get(
            f"/v1.0/process-instances/{self.modify_process_identifier_for_path_param(process_instance.process_model_identifier)}/{process_instance_id}/check-can-migrate",
            headers=self.logged_in_headers(with_super_admin_user),
        )
        assert response.status_code == 200
        assert response.json() is not None
        assert response.json()["can_migrate"] is True
        assert response.json()["process_instance_id"] == process_instance.id
        assert response.json()["current_bpmn_process_hash"] is not None

        # this can actually be None if the process model repo is not git at all
        # such as when running the docker container ci tests.
        assert "current_git_revision" in response.json()

    def test_unique_milestone_name_list(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        process_model_id = "runs_without_input/sample"
        bpmn_file_location = "sample"
        process_model = load_test_spec(
            process_model_id,
            process_model_source_directory=bpmn_file_location,
        )

        # Create process instances with different last milestones
        process_instance_1 = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=with_super_admin_user
        )
        process_instance_1.last_milestone_bpmn_name = "Milestone A"

        process_instance_2 = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=with_super_admin_user
        )
        process_instance_2.last_milestone_bpmn_name = "Milestone B"

        process_instance_3 = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=with_super_admin_user
        )
        process_instance_3.last_milestone_bpmn_name = "Milestone A"  # Duplicate of Milestone A

        process_instance_4 = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=with_super_admin_user
        )
        process_instance_4.last_milestone_bpmn_name = "Milestone C"

        process_instance_5 = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=with_super_admin_user
        )
        process_instance_5.last_milestone_bpmn_name = None  # Test with None value

        process_instance_6 = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=with_super_admin_user
        )
        process_instance_6.last_milestone_bpmn_name = ""  # Test with empty string

        db.session.commit()

        # Call the endpoint and check the response
        response = client.get(
            "/v1.0/process-instances/unique-milestone-names",
            headers=self.logged_in_headers(with_super_admin_user),
        )
        assert response.status_code == 200

        # Verify that the response contains the unique milestone names (A, B, C)
        milestone_names = response.json()
        assert isinstance(milestone_names, list)
        assert "Milestone A" in milestone_names
        assert "Milestone B" in milestone_names
        assert "Milestone C" in milestone_names

        # Check that the names are unique (no duplicates)
        assert len(milestone_names) == len(set(milestone_names))

        assert None not in milestone_names
        assert "" not in milestone_names

    def test_unique_milestone_name_list_is_scoped_to_requesting_user_relation(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            "runs_without_input/sample",
            process_model_source_directory="sample",
        )
        user_one = self.create_user_with_permission(
            username="user_one",
            target_uri="/process-instances/unique-milestone-names",
            permission_names=["read"],
        )
        user_two = self.find_or_create_user(username="user_two")

        user_one_instance = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=user_one
        )
        user_one_instance.last_milestone_bpmn_name = "User One Milestone"

        user_two_instance = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=user_two
        )
        user_two_instance.last_milestone_bpmn_name = "User Two Milestone"
        db.session.commit()

        response = client.get(
            "/v1.0/process-instances/unique-milestone-names",
            headers=self.logged_in_headers(user_one),
        )
        assert response.status_code == 200
        milestone_names = response.json()
        assert "User One Milestone" in milestone_names
        assert "User Two Milestone" not in milestone_names

    def test_unique_milestone_name_list_returns_all_for_users_with_global_instance_access(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            "runs_without_input/sample",
            process_model_source_directory="sample",
        )
        privileged_user = self.create_user_with_permission(
            username="privileged_user",
            target_uri="/process-instances/unique-milestone-names",
            permission_names=["read"],
        )
        self.add_permissions_to_user(
            privileged_user,
            target_uri="/process-instances",
            permission_names=["read"],
        )
        other_user = self.find_or_create_user(username="other_user")

        privileged_instance = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=privileged_user
        )
        privileged_instance.last_milestone_bpmn_name = "Privileged Milestone"

        other_instance = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=other_user
        )
        other_instance.last_milestone_bpmn_name = "Other Milestone"
        db.session.commit()

        response = client.get(
            "/v1.0/process-instances/unique-milestone-names",
            headers=self.logged_in_headers(privileged_user),
        )
        assert response.status_code == 200
        milestone_names = response.json()
        assert "Privileged Milestone" in milestone_names
        assert "Other Milestone" in milestone_names

    def test_unique_milestone_name_list_can_be_scoped_for_privileged_users(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            "runs_without_input/sample",
            process_model_source_directory="sample",
        )
        privileged_user = self.create_user_with_permission(
            username="privileged_user_scoped",
            target_uri="/process-instances/unique-milestone-names",
            permission_names=["read"],
        )
        self.add_permissions_to_user(
            privileged_user,
            target_uri="/process-instances",
            permission_names=["read"],
        )
        other_user = self.find_or_create_user(username="other_user_scoped")

        privileged_instance = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=privileged_user
        )
        privileged_instance.last_milestone_bpmn_name = "Privileged Scoped Milestone"

        other_instance = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=other_user
        )
        other_instance.last_milestone_bpmn_name = "Other Scoped Milestone"
        db.session.commit()

        response = client.get(
            "/v1.0/process-instances/unique-milestone-names?with_relation_to_me=true",
            headers=self.logged_in_headers(privileged_user),
        )
        assert response.status_code == 200
        milestone_names = response.json()
        assert "Privileged Scoped Milestone" in milestone_names
        assert "Other Scoped Milestone" not in milestone_names

    def test_unique_milestone_name_list_can_be_filtered_to_a_process_model(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        first_process_model = load_test_spec(
            "runs_without_input/sample",
            process_model_source_directory="sample",
        )
        second_process_model = load_test_spec(
            "runs_without_input/random_fact",
            process_model_source_directory="random_fact",
        )
        privileged_user = self.create_user_with_permission(
            username="privileged_user_filtered",
            target_uri="/process-instances/unique-milestone-names",
            permission_names=["read"],
        )
        self.add_permissions_to_user(
            privileged_user,
            target_uri="/process-instances",
            permission_names=["read"],
        )

        first_instance = self.create_process_instance_from_process_model(
            process_model=first_process_model, status="complete", user=privileged_user
        )
        first_instance.last_milestone_bpmn_name = "First Model Milestone"

        second_instance = self.create_process_instance_from_process_model(
            process_model=second_process_model, status="complete", user=privileged_user
        )
        second_instance.last_milestone_bpmn_name = "Second Model Milestone"
        db.session.commit()

        response = client.get(
            "/v1.0/process-instances/unique-milestone-names?process_model_identifier=runs_without_input/sample",
            headers=self.logged_in_headers(privileged_user),
        )
        assert response.status_code == 200
        milestone_names = response.json()
        assert "First Model Milestone" in milestone_names
        assert "Second Model Milestone" not in milestone_names

    def test_unique_milestone_name_list_uses_model_scoped_read_permission(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            "runs_without_input/sample",
            process_model_source_directory="sample",
        )
        privileged_user = self.create_user_with_permission(
            username="privileged_user_model_scoped",
            target_uri="/process-instances/unique-milestone-names",
            permission_names=["read"],
        )
        self.add_permissions_to_user(
            privileged_user,
            target_uri="/process-instances/runs_without_input:sample/*",
            permission_names=["read"],
        )
        other_user = self.find_or_create_user(username="other_user_model_scoped")

        privileged_instance = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=privileged_user
        )
        privileged_instance.last_milestone_bpmn_name = "Privileged Model Scoped Milestone"

        other_instance = self.create_process_instance_from_process_model(
            process_model=process_model, status="complete", user=other_user
        )
        other_instance.last_milestone_bpmn_name = "Other Model Scoped Milestone"
        db.session.commit()

        response = client.get(
            "/v1.0/process-instances/unique-milestone-names?process_model_identifier=runs_without_input/sample",
            headers=self.logged_in_headers(privileged_user),
        )
        assert response.status_code == 200
        milestone_names = response.json()
        assert "Privileged Model Scoped Milestone" in milestone_names
        assert "Other Model Scoped Milestone" in milestone_names

    def test_process_instance_list_for_process_model_or_group(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        for process_group_id in ["list_group", "list_group/sub_group", "list_group_x", "listXgroup", "LIST_GROUP"]:
            self.create_process_group(process_group_id)
        model_in_group = load_test_spec(process_model_id="list_group/model_a", process_model_source_directory="sample")
        model_in_subgroup = load_test_spec(
            process_model_id="list_group/sub_group/model_b", process_model_source_directory="hello_world"
        )
        # same prefix as list_group but a different group
        model_in_other_group = load_test_spec(
            process_model_id="list_group_x/model_c", process_model_source_directory="simple_script"
        )
        # these would match list_group with a LIKE pattern: "_" is a wildcard and sqlite LIKE ignores case
        model_in_wildcard_group = load_test_spec(
            process_model_id="listXgroup/model_d", process_model_source_directory="manual_task"
        )
        model_in_upper_case_group = load_test_spec(
            process_model_id="LIST_GROUP/model_e", process_model_source_directory="simple_form"
        )

        initiator = self.find_or_create_user("initiator")
        instance_a = self.create_process_instance_from_process_model(process_model=model_in_group, user=initiator)
        instance_b = self.create_process_instance_from_process_model(process_model=model_in_subgroup, user=initiator)
        instance_c = self.create_process_instance_from_process_model(process_model=model_in_other_group, user=initiator)
        self.create_process_instance_from_process_model(process_model=model_in_wildcard_group, user=initiator)
        self.create_process_instance_from_process_model(process_model=model_in_upper_case_group, user=initiator)
        # differs from list_group/model_a only in case, which MySQL's default collation would treat as equal
        case_variant_instance = self.create_process_instance_from_process_model(process_model=model_in_group, user=initiator)
        case_variant_instance.process_model_identifier = "LIST_GROUP/model_a"
        db.session.add(case_variant_instance)
        db.session.commit()

        support_user = self.find_or_create_user("support_user")
        UserService.add_user_to_group_by_group_identifier(support_user, "list_group_support")
        AuthorizationService.add_permission_from_uri_or_macro("list_group_support", "all", "PG:list_group:sub_group")
        restricted_user = self.find_or_create_user("restricted_user")
        UserService.add_user_to_group_by_group_identifier(restricted_user, "list_group_restricted")
        AuthorizationService.add_permission_from_uri_or_macro("list_group_restricted", "all", "PG:list_group")
        AuthorizationService.add_permission_from_uri_or_macro(
            "list_group_restricted", "DENY:create", "/process-instance-list/list_group:model_a"
        )
        starter = self.find_or_create_user("starter")
        UserService.add_user_to_group_by_group_identifier(starter, "list_group_starters")
        AuthorizationService.add_permission_from_uri_or_macro("list_group_starters", "start", "PG:list_group")

        def list_ids(user: UserModel, identifier: str, report_metadata: dict | None = None) -> list[int]:
            response = client.post(
                f"/v1.0/process-instance-list/{identifier}",
                headers=self.logged_in_headers(user, additional_headers={"Content-type": "application/json"}),
                json={"report_metadata": report_metadata or self.empty_report_metadata_body()},
            )
            assert response.status_code == 200, response.text
            return sorted(r["id"] for r in response.json()["results"])

        # a process group includes models in sub groups, but not a sibling group with the same prefix
        assert list_ids(with_super_admin_user, "list_group") == sorted([instance_a.id, instance_b.id])
        assert list_ids(with_super_admin_user, "list_group:model_a") == [instance_a.id]
        assert list_ids(with_super_admin_user, "list_group_x") == [instance_c.id]

        # pagination is within the scope
        response = client.post(
            "/v1.0/process-instance-list/list_group?page=2&per_page=1",
            headers=self.logged_in_headers(with_super_admin_user, additional_headers={"Content-type": "application/json"}),
            json={"report_metadata": {"filter_by": [], "columns": [], "order_by": ["id"]}},
        )
        assert response.status_code == 200
        assert [r["id"] for r in response.json()["results"]] == [max(instance_a.id, instance_b.id)]
        assert response.json()["pagination"] == {"count": 1, "total": 2, "pages": 2}

        # report filters can narrow the list but not widen it
        other_model_filter = {
            "filter_by": [{"field_name": "process_model_identifier", "field_value": model_in_other_group.id}],
            "columns": [],
            "order_by": [],
        }
        assert list_ids(with_super_admin_user, "list_group", other_model_filter) == []

        # PG all permissions give access to the list for that group and models in it, and nothing above it
        assert list_ids(support_user, "list_group:sub_group") == [instance_b.id]
        assert list_ids(support_user, "list_group:sub_group:model_b") == [instance_b.id]
        for identifier in ["list_group", "list_group:model_a", "list_group_x"]:
            response = client.post(
                f"/v1.0/process-instance-list/{identifier}",
                headers=self.logged_in_headers(support_user, additional_headers={"Content-type": "application/json"}),
                json={"report_metadata": self.empty_report_metadata_body()},
            )
            assert response.status_code == 403

        # a deny on one model also removes it from the list of its group
        assert list_ids(restricted_user, "list_group") == [instance_b.id]

        # a grant on list_group does not cover look-alikes that the request-level SQL LIKE check can match:
        # "_" matches any character there, and sqlite and MySQL's default collation ignore case
        for identifier in ["listXgroup:model_d", "LIST_GROUP:model_e"]:
            response = client.post(
                f"/v1.0/process-instance-list/{identifier}",
                headers=self.logged_in_headers(restricted_user, additional_headers={"Content-type": "application/json"}),
                json={"report_metadata": self.empty_report_metadata_body()},
            )
            assert response.status_code == 403, identifier
        for identifier in ["listXgroup", "LIST_GROUP"]:
            response = client.post(
                f"/v1.0/process-instance-list/{identifier}",
                headers=self.logged_in_headers(restricted_user, additional_headers={"Content-type": "application/json"}),
                json={"report_metadata": self.empty_report_metadata_body()},
            )
            # the request-level check may let a case variant through, but then no model in it is listed
            assert response.status_code == 403 or response.json()["results"] == [], identifier

        # start permissions do not give access to the list
        response = client.post(
            "/v1.0/process-instance-list/list_group:model_a",
            headers=self.logged_in_headers(starter, additional_headers={"Content-type": "application/json"}),
            json={"report_metadata": self.empty_report_metadata_body()},
        )
        assert response.status_code == 403

        for identifier in ["does_not_exist", "list_group:..:list_group_x", "list_group:"]:
            response = client.post(
                f"/v1.0/process-instance-list/{identifier}",
                headers=self.logged_in_headers(with_super_admin_user, additional_headers={"Content-type": "application/json"}),
                json={"report_metadata": self.empty_report_metadata_body()},
            )
            assert response.status_code == 404
