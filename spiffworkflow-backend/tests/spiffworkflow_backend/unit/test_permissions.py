from flask.app import Flask
from starlette.testclient import TestClient

from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.group import GroupModel
from spiffworkflow_backend.models.permission_assignment import PermissionAssignmentModel
from spiffworkflow_backend.models.permission_target import PermissionTargetModel
from spiffworkflow_backend.models.principal import PrincipalModel
from spiffworkflow_backend.services.authorization_service import AuthorizationService
from spiffworkflow_backend.services.user_service import UserService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec

# we think we can get the list of roles for a user.
# spiff needs a way to determine what each role allows.


# user role allows list and read of all process groups/models
# super-admin role allows create, update, and delete of all process groups/models
#  * super-admins users maybe conventionally get the user role as well
# finance-admin role allows create, update, and delete of all models under the finance group
class TestPermissions(BaseTest):
    def test_user_can_be_given_permission_to_administer_process_group(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_group_id = "group-a"
        load_test_spec(
            "group-a/timer_intermediate_catch_event",
            bpmn_file_name="timer_intermediate_catch_event.bpmn",
            process_model_source_directory="timer_intermediate_catch_event",
        )
        dan = self.find_or_create_user()
        principal = dan.principal

        permission_target = PermissionTargetModel(uri=f"/{process_group_id}")
        db.session.add(permission_target)
        db.session.commit()

        permission_assignment = PermissionAssignmentModel(
            permission_target_id=permission_target.id,
            principal_id=principal.id,
            permission="delete",
            grant_type="permit",
        )
        db.session.add(permission_assignment)
        db.session.commit()

    def test_group_a_admin_needs_to_stay_away_from_group_b(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_group_ids = ["group-a", "group-b"]
        process_group_a_id = process_group_ids[0]
        process_group_b_id = process_group_ids[1]
        load_test_spec(
            f"{process_group_a_id}/timer_intermediate_catch_event",
            bpmn_file_name="timer_intermediate_catch_event",
            process_model_source_directory="timer_intermediate_catch_event",
        )
        load_test_spec(
            f"{process_group_b_id}/hello_world",
            process_model_source_directory="hello_world",
        )
        group_a_admin = self.find_or_create_user()

        permission_target = PermissionTargetModel(uri=f"/{process_group_a_id}")
        db.session.add(permission_target)
        db.session.commit()

        permission_assignment = PermissionAssignmentModel(
            permission_target_id=permission_target.id,
            principal_id=group_a_admin.principal.id,
            permission="update",
            grant_type="permit",
        )
        db.session.add(permission_assignment)
        db.session.commit()

        self.assert_user_has_permission(group_a_admin, "update", f"/{process_group_a_id}")
        self.assert_user_has_permission(group_a_admin, "update", f"/{process_group_b_id}", expected_result=False)

    def test_user_can_be_granted_access_through_a_group(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_group_ids = ["group-a", "group-b"]
        process_group_a_id = process_group_ids[0]
        load_test_spec(
            f"{process_group_a_id}/timer_intermediate_catch_event",
            bpmn_file_name="timer_intermediate_catch_event",
            process_model_source_directory="timer_intermediate_catch_event",
        )
        load_test_spec(
            f"{process_group_ids[1]}/hello_world",
            process_model_source_directory="hello_world",
        )
        user = self.find_or_create_user()
        group = GroupModel(identifier="groupA")
        db.session.add(group)
        db.session.commit()

        UserService.add_user_to_group(user, group)

        permission_target = PermissionTargetModel(uri=f"/{process_group_a_id}")
        db.session.add(permission_target)
        db.session.commit()

        principal = PrincipalModel(group_id=group.id)
        db.session.add(principal)
        db.session.commit()

        permission_assignment = PermissionAssignmentModel(
            permission_target_id=permission_target.id,
            principal_id=group.principal.id,
            permission="update",
            grant_type="permit",
        )
        db.session.add(permission_assignment)
        db.session.commit()

        self.assert_user_has_permission(user, "update", f"/{process_group_a_id}")

    def test_user_can_be_read_models_with_global_permission(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_group_ids = ["group-a", "group-b"]
        process_group_a_id = process_group_ids[0]
        process_group_b_id = process_group_ids[1]
        load_test_spec(
            f"{process_group_a_id}/timer_intermediate_catch_event",
            bpmn_file_name="timer_intermediate_catch_event",
            process_model_source_directory="timer_intermediate_catch_event",
        )
        load_test_spec(
            f"{process_group_b_id}/hello_world",
            process_model_source_directory="hello_world",
        )
        group_a_admin = self.find_or_create_user()

        permission_target = PermissionTargetModel(uri="/%")
        db.session.add(permission_target)
        db.session.commit()

        permission_assignment = PermissionAssignmentModel(
            permission_target_id=permission_target.id,
            principal_id=group_a_admin.principal.id,
            permission="update",
            grant_type="permit",
        )
        db.session.add(permission_assignment)
        db.session.commit()

        self.assert_user_has_permission(group_a_admin, "update", f"/{process_group_a_id}")
        self.assert_user_has_permission(group_a_admin, "update", f"/{process_group_b_id}")

    def test_user_can_access_base_path_when_given_wildcard_permission(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        group_a_admin = self.find_or_create_user()

        permission_target = PermissionTargetModel(uri="/process-models/%")
        db.session.add(permission_target)
        db.session.commit()

        permission_assignment = PermissionAssignmentModel(
            permission_target_id=permission_target.id,
            principal_id=group_a_admin.principal.id,
            permission="update",
            grant_type="permit",
        )
        db.session.add(permission_assignment)
        db.session.commit()

        self.assert_user_has_permission(group_a_admin, "update", "/process-models/hey")
        self.assert_user_has_permission(group_a_admin, "update", "/process-models/")
        self.assert_user_has_permission(group_a_admin, "update", "/process-models")
        self.assert_user_has_permission(group_a_admin, "update", "/process-modelshey", expected_result=False)

    def test_wildcard_and_case_lookalikes_do_not_match_permission_targets(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        user = self.find_or_create_user("list_group_admin")
        UserService.add_user_to_group_by_group_identifier(user, "list_group_admins")
        AuthorizationService.add_permission_from_uri_or_macro("list_group_admins", "all", "PG:list_group")
        AuthorizationService.add_permission_from_uri_or_macro("list_group_admins", "read", "/process-groups/a_b")
        AuthorizationService.add_permission_from_uri_or_macro(
            "list_group_admins", "DENY:read", "/process-models/list_group:no_read"
        )

        # the grants still match their own targets
        self.assert_user_has_permission(user, "read", "/process-groups/list_group")
        self.assert_user_has_permission(user, "read", "/process-groups/list_group:sub")
        self.assert_user_has_permission(user, "read", "/v1.0/process-models/list_group:model")
        self.assert_user_has_permission(user, "read", "/process-groups/a_b")

        # in SQL LIKE, "_" matches any character, and some databases and collations ignore case
        for target_uri in [
            "/process-groups/listXgroup",
            "/process-groups/listXgroup:sub",
            "/process-models/list-group:model",
            "/process-groups/LIST_GROUP",
            "/process-groups/LIST_GROUP:sub",
            "/process-groups/aXb",
            "/process-groups/A_B",
        ]:
            self.assert_user_has_permission(user, "read", target_uri, expected_result=False)

        # a deny applies to its own target and not to look-alikes
        self.assert_user_has_permission(user, "read", "/process-models/list_group:no_read", expected_result=False)
        self.assert_user_has_permission(user, "read", "/process-models/list_group:noXread")

        # the request-level check uses the same matching. a match would get past it and fail later as not found
        for path in ["/v1.0/process-models/listXgroup:model", "/v1.0/process-models/list_group:no_read"]:
            response = client.get(path, headers=self.logged_in_headers(user))
            assert response.status_code == 403, path

    def test_denies_also_match_case_and_accent_variants(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        # secrets are looked up with database equality, so with a case and accent insensitive collation
        # these spellings can all reach the same secret. a deny on one spelling must cover the others.
        user = self.find_or_create_user("secret_reader")
        UserService.add_user_to_group_by_group_identifier(user, "secret_readers")
        AuthorizationService.add_permission_from_uri_or_macro("secret_readers", "read", "/secrets/*")
        AuthorizationService.add_permission_from_uri_or_macro("secret_readers", "DENY:read", "/secrets/MyKey")
        AuthorizationService.add_permission_from_uri_or_macro("secret_readers", "DENY:read", "/secrets/team:*")

        for target_uri in [
            "/secrets/MyKey",
            "/secrets/mykey",
            "/secrets/MYKEY",
            "/secrets/MyKéy",
            "/secrets/MyKey ",
            "/secrets/team:one",
            "/secrets/TEAM:one",
        ]:
            self.assert_user_has_permission(user, "read", target_uri, expected_result=False)
        self.assert_user_has_permission(user, "read", "/secrets/OtherKey")

        # the frontend permission check uses the same matching
        permission_assignments = AuthorizationService.all_permission_assignments_for_user(user)
        assert not AuthorizationService.permission_assignments_include(permission_assignments, "read", "/secrets/mykey")
        assert AuthorizationService.permission_assignments_include(permission_assignments, "read", "/secrets/OtherKey")

    def test_permission_targets_that_differ_only_in_case_are_stored_separately(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        upper = AuthorizationService.find_or_create_permission_target("/process-models/team:Foo/*")
        lower = AuthorizationService.find_or_create_permission_target("/process-models/team:foo/*")
        assert upper.id != lower.id
        assert upper.uri == "/process-models/team:Foo/%"
        assert lower.uri == "/process-models/team:foo/%"
        assert AuthorizationService.find_or_create_permission_target("/process-models/team:foo/*").id == lower.id

        # a PAD SPACE collation would treat these as the same target
        no_space = AuthorizationService.find_or_create_permission_target("/secrets/key")
        trailing_space = AuthorizationService.find_or_create_permission_target("/secrets/key ")
        assert no_space.id != trailing_space.id
        assert trailing_space.uri == "/secrets/key "

        # a grant on one spelling does not cover the other
        user = self.find_or_create_user("foo_editor")
        UserService.add_user_to_group_by_group_identifier(user, "foo_editors")
        AuthorizationService.add_permission_from_uri_or_macro("foo_editors", "update", "/process-models/team:Foo/*")
        self.assert_user_has_permission(user, "update", "/process-models/team:Foo")
        self.assert_user_has_permission(user, "update", "/process-models/team:foo", expected_result=False)
