from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask.app import Flask
from starlette.testclient import TestClient

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.json_data_store import JSONDataStoreModel
from spiffworkflow_backend.models.kkv_data_store import KKVDataStoreModel
from spiffworkflow_backend.models.message_instance import MessageInstanceModel
from spiffworkflow_backend.models.message_triggerable_process_model import MessageTriggerableProcessModel
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.models.typeahead import TypeaheadModel
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.services.authorization_service import AuthorizationService
from spiffworkflow_backend.services.message_service import MessageService
from spiffworkflow_backend.services.secret_service import SecretService
from spiffworkflow_backend.services.user_service import UserService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec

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

    def test_message_send_only_reaches_the_exact_message_name(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        # a model that starts on message_one, and an instance of another model waiting to receive message_one
        self.create_group_and_model_with_bpmn(
            client,
            with_super_admin_user,
            process_group_id="test_group",
            process_model_id="simple-message-receive",
            bpmn_file_location="simple-message-send-receive",
            bpmn_file_name="message_start_event.bpmn",
        )
        waiting_model = load_test_spec("test_group/waiting", process_model_source_directory="hello_world")
        waiting_instance = self.create_process_instance_from_process_model(waiting_model)
        waiting_receive = MessageInstanceModel(
            process_instance_id=waiting_instance.id,
            user_id=with_super_admin_user.id,
            message_type="receive",
            name="message_one",
            status="ready",
        )
        db.session.add(waiting_receive)
        db.session.commit()
        process_instance_count = ProcessInstanceModel.query.count()

        headers = self.logged_in_headers(with_super_admin_user)
        for index, name in enumerate(["MESSAGE_ONE", "Message_One", "message_öne", "message_one "]):
            response = client.post(f"/v1.0/messages/{name}", headers=headers, json={})
            assert response.status_code != 200, name
            assert ProcessInstanceModel.query.count() == process_instance_count, name
            db.session.refresh(waiting_receive)
            assert waiting_receive.status == "ready", name

            # a buffered send stays ready for the background sweep, which must not match it loosely either
            message_instance_uuid = f"11111111-1111-4111-8111-{index:012d}"
            response = client.post(
                f"/v1.0/messages/{name}?time_to_live_in_seconds=60&message_instance_uuid={message_instance_uuid}",
                headers=headers,
                json={},
            )
            assert response.status_code == 202, name
            buffered_send = MessageInstanceModel.query.filter_by(id=response.json()["message_instance"]["id"]).first()
            assert buffered_send is not None
            assert buffered_send.status == "ready", name

            MessageService.correlate_all_message_instances()
            assert ProcessInstanceModel.query.count() == process_instance_count, name
            db.session.refresh(waiting_receive)
            assert waiting_receive.status == "ready", name

    def test_json_data_store_and_typeahead_only_find_the_exact_name(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        with_super_admin_user: UserModel,
    ) -> None:
        db.session.add(
            JSONDataStoreModel(
                name="MyKey",
                identifier="MyKey",
                location="group",
                schema={},
                data={"secret": "json_value"},
                updated_at_in_seconds=0,
                created_at_in_seconds=0,
            )
        )
        db.session.add(
            TypeaheadModel(
                category="MyKey",
                search_term="abc",
                result={"local": "typeahead_value"},
                updated_at_in_seconds=0,
                created_at_in_seconds=0,
            )
        )
        db.session.commit()
        headers = self.logged_in_headers(with_super_admin_user)

        # without a location, json store items are looked up by name
        response = client.get("/v1.0/data-stores/json/MyKey/items", headers=headers)
        assert "json_value" in response.text
        response = client.get("/v1.0/connector-proxy/typeahead/MyKey?prefix=a&limit=10", headers=headers)
        assert "typeahead_value" in response.text

        remote_response = SimpleNamespace(status_code=200, text="[]")
        with patch("spiffworkflow_backend.routes.connector_proxy_controller.safe_requests.get", return_value=remote_response):
            for name in SPELLING_VARIANTS:
                response = client.get(f"/v1.0/data-stores/json/{name}/items", headers=headers)
                assert "json_value" not in response.text, name
                response = client.get(f"/v1.0/connector-proxy/typeahead/{name}?prefix=a&limit=10", headers=headers)
                assert "typeahead_value" not in response.text, name
