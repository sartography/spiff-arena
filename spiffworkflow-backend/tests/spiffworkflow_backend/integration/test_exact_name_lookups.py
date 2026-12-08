import pytest
from flask.app import Flask
from starlette.testclient import TestClient

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.kkv_data_store import KKVDataStoreModel
from spiffworkflow_backend.models.message_triggerable_process_model import MessageTriggerableProcessModel
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.services.authorization_service import AuthorizationService
from spiffworkflow_backend.services.message_service import MessageService
from spiffworkflow_backend.services.secret_service import SecretService
from spiffworkflow_backend.services.user_service import UserService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest

# Each name differs from the stored one only in ways a case and accent insensitive collation ignores,
# such as MySQL's default utf8mb4_0900_ai_ci. These lookups must not find the stored row, or a deny on
# the real name could be bypassed. On postgres, sqlite and case sensitive mysql they pass either way.
SPELLING_VARIANTS = ["mykey", "MYKEY", "MyKéy", "MyKey "]


class TestExactNameLookups(BaseTest):
    def test_secret_lookups_only_find_the_exact_key(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        SecretService.add_secret("MyKey", "the_value", with_super_admin_user.id)
        SecretService.add_secret("Œuvre", "other_value", with_super_admin_user.id)
        # ø does not decompose, so it is not covered by the broader deny matching, but MySQL's default collation
        # still treats tøken and token as equal
        SecretService.add_secret("token", "token_value", with_super_admin_user.id)
        assert SecretService.get_secret("MyKey").key == "MyKey"

        for key in [*SPELLING_VARIANTS, "oeuvre", "OEuvre", "tøken"]:
            with pytest.raises(ApiError):
                SecretService.get_secret(key)
            with pytest.raises(ApiError):
                SecretService.update_secret(key, "changed", with_super_admin_user.id)
        assert SecretService._decrypt(SecretService.get_secret("MyKey").value) == "the_value"

        # a deny on the real key cannot be bypassed by asking for another spelling
        user = self.find_or_create_user("secret_reader")
        UserService.add_user_to_group_by_group_identifier(user, "secret_readers")
        AuthorizationService.add_permission_from_uri_or_macro("secret_readers", "read", "/secrets/*")
        AuthorizationService.add_permission_from_uri_or_macro("secret_readers", "DENY:read", "/secrets/show-value/Œuvre")
        response = client.get("/v1.0/secrets/show-value/Œuvre", headers=self.logged_in_headers(user))
        assert response.status_code == 403
        response = client.get("/v1.0/secrets/show-value/oeuvre", headers=self.logged_in_headers(user))
        assert response.status_code != 200
        assert "other_value" not in response.text
        AuthorizationService.add_permission_from_uri_or_macro("secret_readers", "DENY:read", "/secrets/show-value/token")
        response = client.get("/v1.0/secrets/show-value/tøken", headers=self.logged_in_headers(user))
        assert response.status_code != 200
        assert "token_value" not in response.text

    def test_data_store_and_message_lookups_only_find_the_exact_name(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        db.session.add(
            KKVDataStoreModel(
                name="My Store",
                identifier="MyKey",
                location="group",
                schema={},
                updated_at_in_seconds=0,
                created_at_in_seconds=0,
            )
        )
        db.session.add(
            MessageTriggerableProcessModel(
                message_name="MyKey",
                process_model_identifier="group/model",
                updated_at_in_seconds=0,
                created_at_in_seconds=0,
            )
        )
        db.session.commit()

        headers = self.logged_in_headers(with_super_admin_user)
        response = client.get("/v1.0/data-stores/kkv/MyKey?process_group_identifier=group", headers=headers)
        assert response.status_code == 200, response.text
        response = client.get("/v1.0/data-stores/kkv/MyKey/items?location=group", headers=headers)
        assert response.status_code == 200, response.text
        assert MessageService.find_message_triggerable_process_model("MyKey").message_name == "MyKey"

        for name in SPELLING_VARIANTS:
            response = client.get(f"/v1.0/data-stores/kkv/{name}?process_group_identifier=group", headers=headers)
            assert response.status_code != 200, name
            response = client.get(f"/v1.0/data-stores/kkv/{name}/items?location=group", headers=headers)
            assert response.status_code == 404, name
            with pytest.raises(ApiError):
                MessageService.find_message_triggerable_process_model(name)
