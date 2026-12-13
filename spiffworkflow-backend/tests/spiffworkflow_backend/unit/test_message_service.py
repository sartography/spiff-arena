import time
from typing import Any
from typing import Protocol
from typing import cast
from unittest.mock import patch
from uuid import UUID

import pytest
from flask import Flask
from flask import g
from prometheus_client import REGISTRY
from sqlalchemy import event
from starlette.testclient import TestClient

from spiffworkflow_backend.background_processing.celery_tasks.process_instance_task import (
    celery_task_process_instance_start_from_message,
)
from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.helpers.spiff_enum import ProcessInstanceExecutionMode
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.message_instance import MessageInstanceModel
from spiffworkflow_backend.models.message_instance import MessageStatuses
from spiffworkflow_backend.models.message_instance import MessageTypes
from spiffworkflow_backend.models.message_instance_correlation import MessageInstanceCorrelationRuleModel
from spiffworkflow_backend.models.message_triggerable_process_model import MessageTriggerableProcessModel
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.models.process_instance import ProcessInstanceStatus
from spiffworkflow_backend.models.process_instance_queue import ProcessInstanceQueueModel
from spiffworkflow_backend.services.message_instrumentation_service import MessageSendInstrumentation
from spiffworkflow_backend.services.message_service import MessageService
from spiffworkflow_backend.services.process_instance_queue_service import ProcessInstanceIsAlreadyLockedError
from spiffworkflow_backend.services.process_instance_queue_service import ProcessInstanceQueueService
from spiffworkflow_backend.services.process_instance_runtime import ProcessInstanceRuntime
from spiffworkflow_backend.services.process_instance_script_engine import CustomBpmnScriptEngine
from spiffworkflow_backend.services.process_instance_service import ProcessInstanceService
from spiffworkflow_backend.services.spec_file_service import SpecFileService
from spiffworkflow_backend.services.workflow_execution_service import WorkflowExecutionServiceError
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec


class SupportsCeleryStartFromMessageTaskRun(Protocol):
    def run(
        self,
        process_instance_id: int,
        message_instance_id: int,
        message_triggerable_process_model_id: int,
    ) -> dict[str, Any]: ...


class TestMessageService(BaseTest):
    def test_can_claim_ready_message_instance_only_once(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        for message_type in (MessageTypes.send.value, MessageTypes.receive.value):
            message_instance = MessageInstanceModel(
                message_type=message_type,
                name=f"{message_type}_message",
                payload={},
                status=MessageStatuses.ready.value,
            )
            db.session.add(message_instance)
            db.session.commit()

            assert MessageService._claim_ready_message_instance(message_instance) is True
            assert message_instance.status == MessageStatuses.running.value

            assert MessageService._claim_ready_message_instance(message_instance) is False
            assert message_instance.status == MessageStatuses.running.value

    def test_correlate_all_logs_each_waiting_send_message_once(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        message_instance = MessageInstanceModel(
            message_type=MessageTypes.send.value,
            name="waiting_message",
            payload={},
            status=MessageStatuses.ready.value,
        )
        db.session.add(message_instance)
        db.session.commit()

        with (
            patch.object(MessageService, "_waiting_send_message_ids_logged", set()),
            patch.object(MessageService, "correlate_send_message"),
            patch.object(app.logger, "info") as log_info,
        ):
            MessageService.correlate_all_message_instances()
            MessageService.correlate_all_message_instances()

        waiting_logs = [call for call in log_info.call_args_list if "Runtime waiting send messages" in call.args[0]]
        assert len(waiting_logs) == 1
        assert f"message id {message_instance.id}." in waiting_logs[0].args[0]

    def test_correlate_all_does_not_mark_unreached_waiting_messages_as_logged(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        message_instances = []
        for name in ("first_waiting_message", "second_waiting_message"):
            message_instance = MessageInstanceModel(
                message_type=MessageTypes.send.value,
                name=name,
                payload={},
                status=MessageStatuses.ready.value,
            )
            db.session.add(message_instance)
            message_instances.append(message_instance)
        db.session.commit()
        first_id, second_id = sorted(message_instance.id for message_instance in message_instances)

        with (
            patch.object(MessageService, "_waiting_send_message_ids_logged", set()),
            patch.object(app.logger, "info") as log_info,
        ):
            with patch.object(MessageService, "correlate_send_message", side_effect=RuntimeError("correlation failed")):
                with pytest.raises(RuntimeError):
                    MessageService.correlate_all_message_instances()
            with patch.object(MessageService, "correlate_send_message"):
                MessageService.correlate_all_message_instances()

        waiting_logs = [call.args[0] for call in log_info.call_args_list if "Runtime waiting send messages" in call.args[0]]
        assert len(waiting_logs) == 2
        assert f"message id {first_id}." in waiting_logs[0]
        assert f"message id {second_id}." in waiting_logs[1]

    def test_correlate_send_message_does_not_requeue_already_claimed_send(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        message_instance = MessageInstanceModel(
            message_type=MessageTypes.send.value,
            name="already_claimed_message",
            payload={},
            status=MessageStatuses.ready.value,
        )
        db.session.add(message_instance)
        db.session.commit()
        assert MessageService._claim_ready_message_instance(message_instance) is True

        with patch.object(MessageService, "expire_ready_send_messages", wraps=MessageService.expire_ready_send_messages) as sweep:
            assert MessageService.correlate_send_message(message_instance) is None
            sweep.assert_called_once_with()

        db.session.refresh(message_instance)
        assert message_instance.status == MessageStatuses.running.value

    def test_mark_send_message_not_accepted_does_not_overwrite_claimed_message(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        message_instance = MessageInstanceModel(
            message_type=MessageTypes.send.value,
            name="claimed_message",
            payload={},
            status=MessageStatuses.running.value,
        )
        db.session.add(message_instance)
        db.session.commit()

        marked_not_accepted = MessageService._mark_send_message_not_accepted(message_instance, "no receiver")

        assert marked_not_accepted is False
        assert message_instance.status == MessageStatuses.running.value
        assert message_instance.failure_cause is None

    def test_run_process_model_from_message_owns_send_before_correlating(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        load_test_spec(
            "test_group/simple-message-receive",
            process_model_source_directory="simple-message-send-receive",
            bpmn_file_name="message_start_event.bpmn",
        )
        g.user = self.find_or_create_user()
        original_correlate_send_message = MessageService.correlate_send_message
        observed_statuses: list[tuple[str, int, bool | None]] = []

        def observing_correlate_send_message(
            message_instance: MessageInstanceModel,
            execution_mode: str | None = None,
            receiving_process_instance_id: int | None = None,
            runtime_receive: ProcessInstanceRuntime | None = None,
            claim_message_instance: bool = True,
            instrumentation: MessageSendInstrumentation | None = None,
            *,
            sweep_expired_messages: bool = True,
            requeue_unmatched: bool = True,
        ) -> MessageInstanceModel | None:
            ready_message_count = int(
                MessageInstanceModel.query.filter_by(
                    id=message_instance.id,
                    status=MessageStatuses.ready.value,
                ).count()
            )
            observed_statuses.append(
                (
                    message_instance.status,
                    ready_message_count,
                    claim_message_instance,
                )
            )
            return original_correlate_send_message(
                message_instance,
                execution_mode=execution_mode,
                receiving_process_instance_id=receiving_process_instance_id,
                runtime_receive=runtime_receive,
                claim_message_instance=claim_message_instance,
                instrumentation=instrumentation,
                sweep_expired_messages=sweep_expired_messages,
                requeue_unmatched=requeue_unmatched,
            )

        with patch.object(MessageService, "correlate_send_message", side_effect=observing_correlate_send_message):
            receiver_message = MessageService.run_process_model_from_message(
                "message_one",
                {},
                ProcessInstanceExecutionMode.synchronous.value,
            )

        assert receiver_message.status == MessageStatuses.completed.value
        assert observed_statuses == [(MessageStatuses.running.value, 0, False)]

    def test_asynchronous_message_start_reserves_process_before_initializing_runtime(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        load_test_spec(
            "test_group/simple-message-receive",
            process_model_source_directory="simple-message-send-receive",
            bpmn_file_name="message_start_event.bpmn",
        )
        g.user = self.find_or_create_user()

        with (
            self.app_config_mock(app, "SPIFFWORKFLOW_BACKEND_CELERY_ENABLED", True),
            patch("spiffworkflow_backend.services.message_service.queue_message_start_process_instance") as queue_message_start,
        ):
            send_message = MessageService.run_process_model_from_message(
                "message_one",
                {"payload": "hello"},
                ProcessInstanceExecutionMode.asynchronous.value,
            )

        process_instance = ProcessInstanceModel.query.filter_by(id=send_message.process_instance_id).first()
        assert process_instance is not None
        assert process_instance.status == ProcessInstanceStatus.not_started.value
        assert process_instance.bpmn_process_definition_id is None
        assert process_instance.bpmn_process_id is None
        assert process_instance.process_instance_queue[0].status == ProcessInstanceQueueService.MESSAGE_START_PENDING_STATUS
        assert process_instance.id not in ProcessInstanceQueueService.peek_many(
            ProcessInstanceStatus.not_started.value,
            round(time.time()),
        )
        assert send_message.status == MessageStatuses.running.value
        assert MessageInstanceModel.query.filter_by(message_type=MessageTypes.receive.value).count() == 0

        message_trigger = MessageTriggerableProcessModel.query.filter_by(message_name="message_one").one()
        queue_message_start.assert_called_once_with(
            process_instance.id,
            send_message.id,
            message_trigger.id,
        )

        with (
            self.app_config_mock(app, "SPIFFWORKFLOW_BACKEND_CELERY_ENABLED", True),
            patch(
                "spiffworkflow_backend.services.message_service.queue_process_instance_if_appropriate"
            ) as queue_process_instance,
        ):
            worker_result = cast(
                SupportsCeleryStartFromMessageTaskRun,
                celery_task_process_instance_start_from_message,
            ).run(
                process_instance.id,
                send_message.id,
                message_trigger.id,
            )

        db.session.expire_all()
        started_process_instance = ProcessInstanceModel.query.filter_by(id=process_instance.id).one()
        receiver_message = MessageInstanceModel.query.filter_by(id=worker_result["receiver_message_instance_id"]).one()
        db.session.refresh(send_message)
        assert worker_result["process_instance_id"] == started_process_instance.id
        assert started_process_instance.status == ProcessInstanceStatus.complete.value
        assert started_process_instance.bpmn_process_definition_id is not None
        assert started_process_instance.bpmn_process_id is not None
        assert send_message.status == MessageStatuses.completed.value
        assert receiver_message.status == MessageStatuses.completed.value
        assert receiver_message.process_instance_id == started_process_instance.id
        queue_process_instance.assert_not_called()

    def test_run_process_model_from_message_keeps_not_accepted_send_for_debugging(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        g.user = self.find_or_create_user()

        with pytest.raises(ApiError) as exception_info:
            MessageService.run_process_model_from_message(
                "message_without_receiver",
                {"reference_id": 1001},
                ProcessInstanceExecutionMode.asynchronous.value,
            )

        assert exception_info.value.error_code == "message_not_accepted"
        message_instance = MessageInstanceModel.query.filter_by(name="message_without_receiver").first()
        assert message_instance is not None
        assert message_instance.status == MessageStatuses.not_accepted.value
        assert message_instance.payload == {"reference_id": 1001}
        assert message_instance.failure_cause == exception_info.value.message

    def test_retried_not_accepted_message_instance_uuid_returns_same_error(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        g.user = self.find_or_create_user()
        message_instance_uuid = "55555555-5555-4555-8555-555555555555"

        with pytest.raises(ApiError) as first_exception_info:
            MessageService.run_process_model_from_message(
                "message_without_receiver",
                {"reference_id": 1001},
                ProcessInstanceExecutionMode.asynchronous.value,
                message_instance_uuid=message_instance_uuid,
            )

        with pytest.raises(ApiError) as second_exception_info:
            MessageService.run_process_model_from_message(
                "message_without_receiver",
                {"reference_id": 1001},
                ProcessInstanceExecutionMode.asynchronous.value,
                message_instance_uuid=message_instance_uuid,
            )

        assert first_exception_info.value.error_code == "message_not_accepted"
        assert second_exception_info.value.error_code == "message_not_accepted"
        assert second_exception_info.value.message == first_exception_info.value.message
        assert MessageInstanceModel.query.filter_by(message_instance_uuid=message_instance_uuid).count() == 1

    def test_messages_feb_24(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        """Test messages between two different running processes using a single conversation.

        Check that communication between two processes works the same as making a call through the API, here
        we have two process instances that are communicating with each other using one conversation
        """

        # Load up the definition for the receiving process
        load_test_spec(
            "test_group/message_test_1",
            process_model_source_directory="message_feb24",
            bpmn_file_name="message-test-1.bpmn",
        )

        process_model = load_test_spec(
            "test_group/test_message_process",
            process_model_source_directory="message_feb24",
            bpmn_file_name="test-message-process.bpmn",
        )

        process_instance = self.create_process_instance_from_process_model(process_model)
        runtime_send_receive = ProcessInstanceRuntime(process_instance)
        runtime_send_receive.do_engine_steps(save=True)

        # This is typically called in a background cron process, so we will manually call it
        # here in the tests
        # The first time it is called, it will instantiate a new instance of the message_recieve process
        MessageService.correlate_all_message_instances()

        # The second time we call ths process_message_isntances (again it would typically be running on cron)
        # it will deliver the message that was sent from the receiver back to the original sender.
        MessageService.correlate_all_message_instances()

        # Assure that the messages all have correlation keys.
        message_instances = MessageInstanceModel.query.filter_by(message_type="receive").all()
        uid = message_instances[0].correlation_keys["MainCorrelationKey"]["uid"]
        assert len(message_instances) == 4
        for message_instance in message_instances:
            assert message_instance.correlation_keys == {"MainCorrelationKey": {"uid": uid}}

    def test_receive_message_will_have_correlation_keys(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            "test_group/test_message_process",
            process_model_source_directory="message",
            bpmn_file_name="message-receive.bpmn",
        )

        process_instance = self.create_process_instance_from_process_model(process_model)
        runtime_send_receive = ProcessInstanceRuntime(process_instance)
        runtime_send_receive.do_engine_steps(save=True)

        # This is typically called in a background cron process, so we will manually call it
        MessageService.correlate_all_message_instances()
        MessageService.correlate_all_message_instances()

        # Assure that we have one message receive waiting, and that it's correlations are properly set.
        message_instances = MessageInstanceModel.query.all()
        assert len(message_instances) == 1
        assert message_instances[0].correlation_keys == {"MainCorrelationKey": {"uid": 1}}

    def test_receive_message_is_canceled_if_process_is_no_longer_waiting(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model = load_test_spec(
            "test_group/test_message_process",
            process_model_source_directory="message",
            bpmn_file_name="message-receive-cancel.bpmn",
        )
        user = self.find_or_create_user("initiator_user")
        process_instance = self.create_process_instance_from_process_model(process_model, user=user)
        runtime = ProcessInstanceRuntime(process_instance)
        runtime.do_engine_steps(save=True)

        # This is typically called in a background cron process, so we will manually call it
        MessageService.correlate_all_message_instances()
        MessageService.correlate_all_message_instances()

        # Assure that we have one message receive waiting
        message_instances = MessageInstanceModel.query.filter_by(message_type="receive", status="ready").all()
        assert len(message_instances) == 1

        # Complete the manual task, which means the message should no longer be waiting.
        assert len(process_instance.active_human_tasks) == 1
        human_task_one = process_instance.active_human_tasks[0]
        spiff_manual_task = runtime.bpmn_process_instance.get_task_from_id(UUID(human_task_one.task_id))
        assert len(process_instance.active_human_tasks) == 1, "expected 1 active human task"
        ProcessInstanceService.complete_form_task(runtime, spiff_manual_task, {}, user, human_task_one)

        # Assure that we no longer have a message waiting.
        message_instances = MessageInstanceModel.query.filter_by(message_type="receive", status="ready").all()
        assert len(message_instances) == 0

    def test_single_conversation_between_two_processes(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        """Test messages between two different running processes using a single conversation.

        Assure that communication between two processes works the same as making a call through the API, here
        we have two process instances that are communicating with each other using one conversation about an
        Invoice whose details are defined in the following message payload
        """
        payload = {
            "customer_id": "Sartography",
            "po_number": 1001,
            "description": "We built a new feature for messages!",
            "amount": "100.00",
        }

        # Load up the definition for the receiving process
        # It has a message start event that should cause it to fire when a unique message comes through
        # Fire up the first process
        load_test_spec(
            "test_group/message_receive",
            process_model_source_directory="message_send_one_conversation",
            bpmn_file_name="message_receiver.bpmn",
        )

        # Now start the main process
        process_instance = self.start_sender_process(client, payload, "test_between_processes")
        self.assure_a_message_was_sent(process_instance, payload)

        # This is typically called in a background cron process, so we will manually call it
        # here in the tests
        # The first time it is called, it will instantiate a new instance of the message_recieve process
        MessageService.correlate_all_message_instances()

        # The sender process should still be waiting on a message to be returned to it ...
        self.assure_there_is_a_process_waiting_on_a_message(process_instance)

        # The second time we call ths process_message_isntances (again it would typically be running on cron)
        # it will deliver the message that was sent from the receiver back to the original sender.
        MessageService.correlate_all_message_instances()

        # But there should be no send message waiting for delivery, because
        # the message receiving process should pick it up instantly via
        # it's start event.
        waiting_messages = (
            MessageInstanceModel.query.filter_by(message_type="receive")
            .filter_by(status="ready")
            .filter_by(process_instance_id=process_instance.id)
            .order_by(MessageInstanceModel.id)
            .all()
        )
        assert len(waiting_messages) == 0
        MessageService.correlate_all_message_instances()
        MessageService.correlate_all_message_instances()
        MessageService.correlate_all_message_instances()
        assert len(waiting_messages) == 0

        # The message sender process is complete
        assert process_instance.status == "complete"

        # The message receiver process is also complete
        message_receiver_process = (
            ProcessInstanceModel.query.filter_by(process_model_identifier="test_group/message_receive")
            .order_by(ProcessInstanceModel.id)
            .first()
        )
        assert message_receiver_process.status == "complete"

        message_instances = MessageInstanceModel.query.all()
        assert len(message_instances) == 4
        for message_instance in message_instances:
            assert message_instance.correlation_keys == {"invoice": {"po_number": 1001, "customer_id": "Sartography"}}

    def test_delivering_to_a_waiting_receiver_queues_its_run_after_releasing_the_lock(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # A worker that picked the run up while the delivery still held the lock got
        # ProcessInstanceIsAlreadyLockedError and dropped it, leaving the receiver's next tasks READY forever.
        payload = {"customer_id": "Sartography", "po_number": 1001, "description": "lock order", "amount": "100.00"}
        load_test_spec(
            "test_group/message_receive",
            process_model_source_directory="message_send_one_conversation",
            bpmn_file_name="message_receiver.bpmn",
        )
        sender = self.start_sender_process(client, payload, "test_between_processes")
        MessageService.correlate_all_message_instances()
        self.assure_there_is_a_process_waiting_on_a_message(sender)

        lock_holders_when_queued: list[str | None] = []

        def record_lock_holder(process_instance: ProcessInstanceModel, **_kwargs: Any) -> bool:
            queue_entry = ProcessInstanceQueueModel.query.filter_by(process_instance_id=process_instance.id).one()
            db.session.refresh(queue_entry)
            lock_holders_when_queued.append(queue_entry.locked_by)
            return True

        with (
            self.app_config_mock(app, "SPIFFWORKFLOW_BACKEND_CELERY_ENABLED", True),
            patch(
                "spiffworkflow_backend.services.message_service.queue_process_instance_if_appropriate",
                side_effect=record_lock_holder,
            ) as queue_process_instance,
        ):
            MessageService.correlate_all_message_instances()

        queue_process_instance.assert_called_once()
        assert queue_process_instance.call_args.args[0].id == sender.id
        assert lock_holders_when_queued == [None]

    def test_message_sent_before_receiver_waits_is_delivered_by_correlation_property(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # The receiver matches on a process-variable correlation property with no correlation key,
        # and only starts waiting after the sender's message is already queued.
        process_model_receive = load_test_spec(
            "test_group/message_receive",
            process_model_source_directory="message_basic_test",
            bpmn_file_name="testreceive.bpmn",
        )
        process_model_send = load_test_spec(
            "test_group/message",
            process_model_source_directory="message_basic_test",
            bpmn_file_name="testsender.bpmn",
        )

        process_instance_send = self.create_process_instance_from_process_model(process_model_send)
        ProcessInstanceRuntime(process_instance_send).do_engine_steps(save=True)
        send_messages = MessageInstanceModel.query.filter_by(
            message_type="send", process_instance_id=process_instance_send.id
        ).all()
        assert len(send_messages) == 1
        assert send_messages[0].name == "Test_message"
        assert send_messages[0].payload == {"orderId": 22}
        assert send_messages[0].status == "ready"

        process_instance_receive = self.create_process_instance_from_process_model(process_model_receive)
        ProcessInstanceRuntime(process_instance_receive).do_engine_steps(save=True)
        receive_messages = MessageInstanceModel.query.filter_by(
            message_type="receive", status="ready", process_instance_id=process_instance_receive.id
        ).all()
        assert len(receive_messages) == 1

        MessageService.correlate_all_message_instances()

        db.session.refresh(process_instance_send)
        db.session.refresh(process_instance_receive)
        assert process_instance_send.status == "complete"
        assert process_instance_receive.status == "complete"
        message_instances = MessageInstanceModel.query.all()
        assert len(message_instances) == 2
        assert {m.status for m in message_instances} == {"completed"}
        # SpiffWorkflow files a property that has no correlation key under its default key.
        for message_instance in message_instances:
            assert message_instance.correlation_keys == {"MainCorrelationKey": {"orderId": 22}}

    def test_expired_send_message_records_why_no_waiting_receiver_got_it(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model_receive = load_test_spec(
            "test_group/message_receive",
            process_model_source_directory="message_basic_test",
            bpmn_file_name="testreceive.bpmn",
        )
        process_instance_receive = self.create_process_instance_from_process_model(process_model_receive)
        ProcessInstanceRuntime(process_instance_receive).do_engine_steps(save=True)

        expires_at_in_seconds = round(time.time()) + 5
        message_instance_send = MessageInstanceModel(
            message_type=MessageTypes.send.value,
            name="Test_message",
            payload={"orderId": 99},
            status=MessageStatuses.ready.value,
            message_instance_uuid="44444444-4444-4444-8444-444444444444",
            expires_at_in_seconds=expires_at_in_seconds,
        )
        db.session.add(message_instance_send)
        db.session.commit()

        with patch("spiffworkflow_backend.services.message_instrumentation_service.log_message_send_expired") as record_expired:
            MessageService.expire_ready_send_messages(now_in_seconds=expires_at_in_seconds + 1)
            MessageService.expire_ready_send_messages(now_in_seconds=expires_at_in_seconds + 1)

        db.session.refresh(message_instance_send)
        assert message_instance_send.status == "expired"
        assert message_instance_send.failure_cause == (
            "Expired before any process instance received it."
            " 1 receive event(s) were waiting for message 'Test_message' at expiry cleanup,"
            " but it was not delivered to any of them."
            " Sampled correlation values of this message: orderId=99."
        )
        record_expired.assert_called_once_with(
            "Test_message",
            message_instance_send.id,
            "44444444-4444-4444-8444-444444444444",
            "waiting_receiver_not_delivered",
        )
        db.session.refresh(process_instance_receive)
        assert process_instance_receive.status == "waiting"

    def test_expired_send_message_increments_metric_with_reason(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        metric_name = "spiff_message_send_expired_total"
        labels = {"reason": "no_waiting_receiver"}
        before = REGISTRY.get_sample_value(metric_name, labels) or 0.0

        expires_at_in_seconds = round(time.time()) + 5
        message_instance_send = MessageInstanceModel(
            message_type=MessageTypes.send.value,
            name="Test_message_without_receiver",
            payload={"orderId": 99},
            status=MessageStatuses.ready.value,
            expires_at_in_seconds=expires_at_in_seconds,
        )
        db.session.add(message_instance_send)
        db.session.commit()

        MessageService.expire_ready_send_messages(now_in_seconds=expires_at_in_seconds + 1)

        db.session.refresh(message_instance_send)
        assert message_instance_send.status == "expired"
        assert REGISTRY.get_sample_value(metric_name, labels) == before + 1

    @pytest.mark.parametrize("from_status", ["ready", "running"])
    def test_expiry_is_reported_only_after_commit(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, from_status: str
    ) -> None:
        message = MessageInstanceModel(message_type="send", name="expiry", payload={}, status=from_status)
        db.session.add(message)
        db.session.commit()
        with patch("spiffworkflow_backend.services.message_instrumentation_service.log_message_send_expired") as record:
            MessageService._expire_send_message(message, from_status, commit=False)
            assert message.status == "expired"
            record.assert_not_called()
            db.session.rollback()
            assert message.status == from_status
            db.session.commit()
            record.assert_not_called()

            MessageService._expire_send_message(message, from_status, commit=False)
            # A second attempt must not record an already-expired message again.
            MessageService._expire_send_message(message, from_status, commit=False)
            record.assert_not_called()
            db.session.commit()
            record.assert_called_once_with("expiry", message.id, None, "no_waiting_receiver")

    @pytest.mark.parametrize("rollback_savepoint", [False, True])
    @pytest.mark.parametrize("rollback_outer", [False, True])
    def test_expiry_reporting_respects_savepoints(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, rollback_savepoint: bool, rollback_outer: bool
    ) -> None:
        message = MessageInstanceModel(message_type="send", name="expiry", payload={}, status="ready")
        db.session.add(message)
        db.session.commit()
        with patch("spiffworkflow_backend.services.message_instrumentation_service.log_message_send_expired") as record:
            with db.session.begin_nested() as savepoint:
                MessageService._expire_send_message(message, "ready", commit=False)
                if rollback_savepoint:
                    savepoint.rollback()
            record.assert_not_called()
            if rollback_outer:
                db.session.rollback()
            else:
                db.session.commit()
            rolled_back = rollback_savepoint or rollback_outer
            assert record.call_count == (0 if rolled_back else 1)
            assert message.status == ("ready" if rolled_back else "expired")
            assert "message_send_expiries" not in db.session.info

    def test_expiry_reporting_is_discarded_when_session_closes(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        message = MessageInstanceModel(message_type="send", name="expiry", payload={}, status="ready")
        db.session.add(message)
        db.session.commit()
        message_id = message.id
        with patch("spiffworkflow_backend.services.message_instrumentation_service.log_message_send_expired") as record:
            MessageService._expire_send_message(message, "ready", commit=False)
            db.session.close()
            db.session.commit()
            record.assert_not_called()
            assert "message_send_expiries" not in db.session.info
            assert MessageInstanceModel.query.filter_by(id=message_id).one().status == "ready"

    @pytest.mark.parametrize("from_status", ["ready", "running"])
    @pytest.mark.parametrize("sweep_expired_messages", [False, True])
    def test_send_expiring_before_correlation_is_not_delivered(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, from_status: str, sweep_expired_messages: bool
    ) -> None:
        message = MessageInstanceModel(
            message_type="send", name="expiry", payload={}, status=from_status, expires_at_in_seconds=1
        )
        db.session.add(message)
        db.session.commit()
        with (
            patch("spiffworkflow_backend.services.message_instrumentation_service.log_message_send_expired") as record,
            patch.object(MessageService, "_try_correlate_with_existing_receiver") as correlate,
            patch.object(MessageService, "_try_start_new_process_for_message") as start,
        ):
            assert (
                MessageService.correlate_send_message(
                    message,
                    claim_message_instance=from_status == "ready",
                    sweep_expired_messages=sweep_expired_messages,
                )
                is None
            )
            assert message.status == "expired"
            record.assert_called_once_with("expiry", message.id, None, "no_waiting_receiver")
            correlate.assert_not_called()
            start.assert_not_called()

    def test_message_send_sweeps_once_and_expires_before_uuid_replay(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        g.user = self.find_or_create_user()
        message_uuid = "44444444-4444-4444-8444-444444444444"
        with (
            patch.object(MessageService, "current_time_in_seconds", return_value=100) as clock,
            patch.object(MessageService, "expire_ready_send_messages", wraps=MessageService.expire_ready_send_messages) as sweep,
            patch.object(MessageService, "_try_correlate_with_existing_receiver", return_value=None) as correlate,
            patch.object(MessageService, "_try_start_new_process_for_message", return_value=None) as start,
        ):
            message = MessageService.run_process_model_from_message(
                "expiry", {}, time_to_live_in_seconds=1, message_instance_uuid=message_uuid
            )
            assert message.status == "ready"
            sweep.assert_called_once_with(now_in_seconds=100)
            sweep.reset_mock()

            clock.return_value = 101
            replay = MessageService.run_process_model_from_message(
                "expiry", {}, time_to_live_in_seconds=1, message_instance_uuid=message_uuid
            )
            assert replay.id == message.id
            assert replay.status == "expired"
            sweep.assert_called_once_with(now_in_seconds=101)
            correlate.assert_called_once()
            start.assert_called_once()

    @pytest.mark.parametrize("process_instance_only", [False, True])
    def test_batch_correlation_sweeps_once_but_checks_each_message_deadline(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, process_instance_only: bool
    ) -> None:
        process_model = load_test_spec(
            "test_group/message_receive",
            process_model_source_directory="message_basic_test",
            bpmn_file_name="testreceive.bpmn",
        )
        process_instance = self.create_process_instance_from_process_model(process_model)
        runtime = ProcessInstanceRuntime(process_instance)
        messages = [
            MessageInstanceModel(message_type="send", name="expiry", payload={}, status="ready", expires_at_in_seconds=deadline)
            for deadline in (1, 3, 3)
        ]
        db.session.add_all(messages)
        db.session.commit()

        with (
            patch.object(MessageService, "current_time_in_seconds", return_value=2) as clock,
            patch.object(MessageService, "expire_ready_send_messages", wraps=MessageService.expire_ready_send_messages) as sweep,
            patch.object(MessageService, "_try_correlate_with_existing_receiver", return_value=None) as correlate,
            patch.object(MessageService, "_try_start_new_process_for_message", return_value=None) as start,
        ):

            def advance_clock(*args: Any, **kwargs: Any) -> None:
                # The next message expires while the first eligible message is being processed.
                clock.return_value = 4

            correlate.side_effect = advance_clock
            if process_instance_only:
                MessageService.correlate_ready_send_messages_for_process_instance(["expiry"], process_instance, runtime)
            else:
                MessageService.correlate_all_message_instances()

            sweep.assert_called_once_with()
            correlate.assert_called_once()
            assert correlate.call_args.args[0].id == messages[1].id
            start.assert_called_once()

        assert [message.status for message in messages] == ["expired", "ready", "expired"]

    def test_expiry_cleanup_commits_batch_once(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        messages = [
            MessageInstanceModel(message_type="send", name="expiry", payload={}, status="ready", expires_at_in_seconds=1)
            for _ in range(3)
        ]
        db.session.add_all(messages)
        db.session.commit()
        with patch.object(db.session, "commit", wraps=db.session.commit) as commit:
            MessageService.expire_ready_send_messages(now_in_seconds=2)
            commit.assert_called_once()
        assert all(message.status == "expired" for message in messages)

    def test_expiry_diagnostics_are_bounded_and_do_not_mutate_payload(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None
    ) -> None:
        payload = {"values": ["秘密" * 40000]}
        process_instance = ProcessInstanceModel(
            process_model_identifier="test_group/expiry",
            process_model_display_name="expiry",
            process_initiator_id=self.find_or_create_user().id,
            status=ProcessInstanceStatus.waiting.value,
        )
        db.session.add(process_instance)
        db.session.flush()
        message = MessageInstanceModel(message_type="send", name="expiry", payload=payload, status="ready")
        receiver = MessageInstanceModel(
            message_type="receive", name="expiry", status="ready", process_instance_id=process_instance.id
        )
        db.session.add_all([message, receiver])
        db.session.flush()
        db.session.add_all(
            [
                MessageInstanceCorrelationRuleModel(
                    message_instance_id=receiver.id,
                    name=f"property_{index}",
                    retrieval_expression=f"values.pop() # {index}",
                )
                for index in range(30)
            ]
        )
        db.session.commit()
        MessageService._expire_send_message(message, "ready")
        assert message.status == "expired"
        assert len(message.failure_cause.encode("utf-8")) <= 8192
        assert "秘密" in message.failure_cause
        assert "..." in message.failure_cause
        assert message.payload == payload

    def test_start_process_with_message_when_failure(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        """Assure we get a valid error when trying to start a process, and that process fails for some reason."""

        # Load up the definition for the receiving process
        # It has a message start event that should cause it to fire when a unique message comes through
        # Fire up the first process
        load_test_spec(
            "test_group/message-start-with-error",
            process_model_source_directory="message-start-with-error",
            bpmn_file_name="message-start-with-error.bpmn",
        )

        # Now send in the message
        user = self.find_or_create_user()
        message_triggerable_process_model = MessageTriggerableProcessModel.query.filter_by(
            message_name="test_bad_process"
        ).first()
        assert message_triggerable_process_model is not None

        MessageInstanceModel(
            message_type="send",
            name="test_bad_process",
            payload={},
            user_id=user.id,
        )
        g.user = user
        try:
            MessageService.run_process_model_from_message("test_bad_process", {}, ProcessInstanceExecutionMode.synchronous.value)
        except WorkflowExecutionServiceError as e:
            process_instance = ProcessInstanceModel.query.filter_by(status=ProcessInstanceStatus.error.value).first()
            assert process_instance is not None
            assert f"The process instance {process_instance.id} encountered an error and failed after starting." in e.notes

    def test_can_send_message_to_multiple_process_models(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # self.create_process_group_with_api(client, with_super_admin_user, process_group_id, process_group_id)

        process_model_sender = load_test_spec(
            "test_group/message_sender",
            process_model_source_directory="message_send_two_conversations",
            bpmn_file_name="message_sender",
        )
        load_test_spec(
            "test_group/message_receiver_one",
            process_model_source_directory="message_send_two_conversations",
            bpmn_file_name="message_receiver_one",
        )
        load_test_spec(
            "test_group/message_receiver_two",
            process_model_source_directory="message_send_two_conversations",
            bpmn_file_name="message_receiver_two",
        )

        user = self.find_or_create_user()

        process_instance_sender = ProcessInstanceService.create_process_instance_from_process_model_identifier(
            process_model_sender.id, user
        )

        runtime_sender = ProcessInstanceRuntime(process_instance_sender)
        runtime_sender.do_engine_steps()
        runtime_sender.save()

        # At this point, the message_sender process has fired two different messages but those
        # processes have not started, and it is now paused, waiting for to receive a message. so
        # we should have two sends and a receive.
        assert MessageInstanceModel.query.filter_by(process_instance_id=process_instance_sender.id).count() == 3
        assert MessageInstanceModel.query.count() == 3  # all messages are related to the instance
        orig_send_messages = MessageInstanceModel.query.filter_by(message_type="send").all()
        assert len(orig_send_messages) == 2
        assert MessageInstanceModel.query.filter_by(message_type="receive").count() == 1

        # process message instances
        MessageService.correlate_all_message_instances()
        # Once complete the original send messages should be completed and two new instances
        # should now exist, one for each of the process instances ...
        #        for osm in orig_send_messages:
        #            assert osm.status == "completed"

        process_instance_result = ProcessInstanceModel.query.all()
        assert len(process_instance_result) == 3
        process_instance_receiver_one = (
            ProcessInstanceModel.query.filter_by(process_model_identifier="test_group/message_receiver_one")
            .order_by(ProcessInstanceModel.id)
            .first()
        )
        assert process_instance_receiver_one is not None
        process_instance_receiver_two = (
            ProcessInstanceModel.query.filter_by(process_model_identifier="test_group/message_receiver_two")
            .order_by(ProcessInstanceModel.id)
            .first()
        )
        assert process_instance_receiver_two is not None

        # just make sure it's a different process instance
        assert process_instance_receiver_one.process_model_identifier == "test_group/message_receiver_one"
        assert process_instance_receiver_one.id != process_instance_sender.id
        assert process_instance_receiver_one.status == "complete"
        assert process_instance_receiver_two.process_model_identifier == "test_group/message_receiver_two"
        assert process_instance_receiver_two.id != process_instance_sender.id
        assert process_instance_receiver_two.status == "complete"

        message_instance_result = (
            MessageInstanceModel.query.order_by(MessageInstanceModel.id).order_by(MessageInstanceModel.id).all()
        )
        assert len(message_instance_result) == 7

        message_instance_receiver_one = [
            x for x in message_instance_result if x.process_instance_id == process_instance_receiver_one.id
        ][0]
        message_instance_receiver_two = [
            x for x in message_instance_result if x.process_instance_id == process_instance_receiver_two.id
        ][0]
        assert message_instance_receiver_one is not None
        assert message_instance_receiver_two is not None

        # Cause a currelation event
        MessageService.correlate_all_message_instances()
        # We have to run it a second time because instances are firing
        # more messages that need to be picked up.
        MessageService.correlate_all_message_instances()

        message_instance_result = (
            MessageInstanceModel.query.order_by(MessageInstanceModel.id).order_by(MessageInstanceModel.id).all()
        )
        assert len(message_instance_result) == 8
        for message_instance in message_instance_result:
            assert message_instance.status == "completed"

        process_instance_result = ProcessInstanceModel.query.order_by(ProcessInstanceModel.id).all()
        assert len(process_instance_result) == 3
        for process_instance in process_instance_result:
            assert process_instance.status == "complete"

    def test_can_send_to_correct_start_event_if_there_are_multiple(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        load_test_spec(
            "test_group/multiple_message_start_events",
            process_model_source_directory="multiple_message_start_events",
        )
        user = self.find_or_create_user()
        message_triggerable_process_model = MessageTriggerableProcessModel.query.filter_by(
            message_name="travel_start_test_v2"
        ).first()
        assert message_triggerable_process_model is not None

        MessageService.start_process_with_message(message_triggerable_process_model, user)
        message_instances = MessageInstanceModel.query.all()
        assert len(message_instances) == 1
        assert message_instances[0].name == "travel_start_test_v2"

    def test_can_send_a_message_with_non_persistent_process_instance(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model_sender = load_test_spec(
            "test_group/simple-message-send",
            process_model_source_directory="simple-message-send-receive",
            bpmn_file_name="simple-message-send-receive.bpmn",
        )
        load_test_spec(
            "test_group/simple-message-receive",
            process_model_source_directory="simple-message-send-receive",
            bpmn_file_name="message_start_event.bpmn",
        )

        message_triggerable_process_model = MessageTriggerableProcessModel.query.filter_by(message_name="message_one").first()
        assert message_triggerable_process_model is not None

        runtime = ProcessInstanceService.create_and_run_process_instance(
            process_model=process_model_sender,
            persistence_level="none",
        )
        assert runtime.process_instance_model.process_model_identifier == "test_group/simple-message-send"

        # ensure we commit the message instances
        db.session.commit()

        message_instances = MessageInstanceModel.query.all()
        assert len(message_instances) == 1

        MessageService.correlate_all_message_instances()

        process_instances = ProcessInstanceModel.query.all()
        assert len(process_instances) == 1
        assert process_instances[0].status == ProcessInstanceStatus.complete.value
        assert process_instances[0].process_model_identifier == "test_group/simple-message-receive"

        message_instances = MessageInstanceModel.query.all()
        assert len(message_instances) == 2
        mi_statuses = [mi.status for mi in message_instances]
        assert mi_statuses == ["completed", "completed"]

    def test_can_delete_message_start_events_from_database_if_model_no_longer_references_it(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        process_model_without_message_start_event = load_test_spec(
            "test_group/sample",
            process_model_source_directory="sample",
        )
        old_message_triggerable_process = MessageTriggerableProcessModel(
            message_name="travel_start_test_v2",
            process_model_identifier=process_model_without_message_start_event.id,
            file_name=process_model_without_message_start_event.primary_file_name,
        )
        db.session.add(old_message_triggerable_process)
        db.session.commit()
        message_triggerable_process_model = MessageTriggerableProcessModel.query.filter_by(
            message_name="travel_start_test_v2"
        ).first()
        assert message_triggerable_process_model is not None
        assert message_triggerable_process_model.process_model_identifier == process_model_without_message_start_event.id

        assert process_model_without_message_start_event.primary_file_name is not None
        primary_file_contents = SpecFileService.get_data(
            process_model_without_message_start_event, process_model_without_message_start_event.primary_file_name
        )
        SpecFileService.update_file(
            process_model_without_message_start_event,
            process_model_without_message_start_event.primary_file_name,
            primary_file_contents,
        )
        message_triggerable_process_model = MessageTriggerableProcessModel.query.filter_by(
            message_name="travel_start_test_v2"
        ).first()
        assert message_triggerable_process_model is None

    def test_correlate_can_handle_process_instance_already_locked(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # self.create_process_group_with_api(client, with_super_admin_user, process_group_id, process_group_id)

        process_model_sender = load_test_spec(
            "test_group/message_sender",
            process_model_source_directory="message_send_two_conversations",
            bpmn_file_name="message_sender",
        )
        load_test_spec(
            "test_group/message_receiver_one",
            process_model_source_directory="message_send_two_conversations",
            bpmn_file_name="message_receiver_one",
        )
        load_test_spec(
            "test_group/message_receiver_two",
            process_model_source_directory="message_send_two_conversations",
            bpmn_file_name="message_receiver_two",
        )

        user = self.find_or_create_user()

        process_instance = ProcessInstanceService.create_process_instance_from_process_model_identifier(
            process_model_sender.id, user
        )

        runtime_sender = ProcessInstanceRuntime(process_instance)
        runtime_sender.do_engine_steps(save=True)

        # At this point, the message_sender process has fired two different messages but those
        # processes have not started, and it is now paused, waiting for to receive a message. so
        # we should have two sends and a receive.
        assert MessageInstanceModel.query.filter_by(process_instance_id=process_instance.id).count() == 3
        assert MessageInstanceModel.query.count() == 3  # all messages are related to the instance
        orig_send_messages = MessageInstanceModel.query.filter_by(message_type="send").all()
        assert len(orig_send_messages) == 2
        assert MessageInstanceModel.query.filter_by(message_type="receive").count() == 1

        queue_entry = ProcessInstanceQueueModel.query.filter_by(process_instance_id=process_instance.id).first()
        assert queue_entry is not None
        queue_entry.locked_by = "test:test_waiting"
        queue_entry.locked_at_seconds = round(time.time())
        db.session.add(queue_entry)
        db.session.commit()

        MessageService.correlate_all_message_instances()

        assert ProcessInstanceModel.query.count() == 3
        MessageService.correlate_all_message_instances()

        message_send_instances = MessageInstanceModel.query.filter_by(name="Message Response Two", message_type="send").all()
        assert len(message_send_instances) == 1
        message_send_instance = message_send_instances[0]
        assert message_send_instance.status == "ready"
        assert message_send_instance.failure_cause is None

        message_receive_instances = MessageInstanceModel.query.filter_by(
            name="Message Response Two", message_type="receive"
        ).all()
        assert len(message_receive_instances) == 1
        message_receive_instance = message_receive_instances[0]
        assert message_receive_instance.status == "ready"
        assert message_receive_instance.failure_cause is None

        g.user = user
        with pytest.raises(ApiError) as rejected:
            MessageService.run_process_model_from_message(
                message_send_instance.name,
                message_send_instance.payload,
            )
        assert rejected.value.error_code == "message_not_accepted"
        assert rejected.value.status_code == 400
        assert isinstance(rejected.value.__cause__, ProcessInstanceIsAlreadyLockedError)

    def _create_correlating_receivers(self, statuses: list[str]) -> MessageInstanceModel:
        user = self.find_or_create_user()
        for status in statuses:
            process_instance = ProcessInstanceModel(
                process_model_identifier="test_group/booking",
                process_model_display_name="booking",
                process_initiator_id=user.id,
                status=status,
            )
            db.session.add(process_instance)
            db.session.flush()
            ProcessInstanceQueueService.enqueue_new_process_instance(process_instance, 0)
            receive = MessageInstanceModel(
                process_instance_id=process_instance.id,
                message_type=MessageTypes.receive.value,
                name="booking_message",
                status=MessageStatuses.ready.value,
                correlation_keys={"booking_key": {"booking_id": 7}},
            )
            db.session.add(receive)
            db.session.add(
                MessageInstanceCorrelationRuleModel(
                    message_instance=receive,
                    name="booking_id",
                    retrieval_expression="booking_id",
                    correlation_key_names=["booking_key"],
                )
            )
        send = MessageInstanceModel(
            message_type=MessageTypes.send.value,
            name="booking_message",
            status=MessageStatuses.running.value,
            payload={"booking_id": 7},
        )
        db.session.add(send)
        db.session.commit()
        return send

    def test_receivers_of_instances_that_cannot_receive_are_skipped_without_locking(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # The query filters on active_statuses(); it must agree with can_receive_message() for every status.
        for status in ProcessInstanceStatus.list():
            assert ProcessInstanceModel(status=status).can_receive_message() == (status in ProcessInstanceModel.active_statuses())
        cannot_receive = [
            status for status in ProcessInstanceStatus.list() if status not in ProcessInstanceModel.active_statuses()
        ]
        assert set(cannot_receive) == {"complete", "error", "terminated", "suspended"}
        send = self._create_correlating_receivers(cannot_receive * 5)

        with patch.object(ProcessInstanceQueueService, "dequeued") as dequeued:
            assert MessageService._try_correlate_with_existing_receiver(send, None) is None

        dequeued.assert_not_called()
        assert MessageInstanceModel.query.filter_by(status=MessageStatuses.ready.value).count() == len(cannot_receive) * 5

    def test_receiver_is_still_rechecked_under_the_lock(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # The instance can be terminated between the query and taking its lock.
        send = self._create_correlating_receivers([ProcessInstanceStatus.waiting.value])
        process_instance = ProcessInstanceModel.query.one()
        original_dequeue = ProcessInstanceQueueService._dequeue

        def terminate_then_dequeue(instance: ProcessInstanceModel) -> None:
            ProcessInstanceModel.query.filter_by(id=instance.id).update({"status": "terminated"})
            db.session.commit()
            db.session.refresh(instance)
            original_dequeue(instance)

        with patch.object(ProcessInstanceQueueService, "_dequeue", side_effect=terminate_then_dequeue) as dequeue:
            assert MessageService._try_correlate_with_existing_receiver(send, None) is None

        dequeue.assert_called_once()
        receive = MessageInstanceModel.query.filter_by(process_instance_id=process_instance.id).one()
        assert receive.status == MessageStatuses.ready.value

    def test_retrieval_expressions_are_evaluated_once_per_send(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # Every receiver correlates on a different booking, so none matches and all are compared.
        send = self._create_correlating_receivers([ProcessInstanceStatus.waiting.value] * 20)
        for index, receive in enumerate(MessageInstanceModel.query.filter_by(message_type="receive").all()):
            receive.correlation_keys = {"booking_key": {"booking_id": 100 + index}}
        db.session.commit()

        evaluations: list[str] = []
        original_engine = CustomBpmnScriptEngine

        def counting_engine() -> CustomBpmnScriptEngine:
            engine = original_engine()
            original_evaluate = engine.environment.evaluate

            def evaluate(expression: str, context: dict) -> Any:
                evaluations.append(expression)
                return original_evaluate(expression, context)

            engine.environment.evaluate = evaluate
            return engine

        with patch("spiffworkflow_backend.services.message_service.CustomBpmnScriptEngine", side_effect=counting_engine):
            assert MessageService._try_correlate_with_existing_receiver(send, None) is None

        assert evaluations == ["booking_id"]

    def test_failing_retrieval_expression_does_not_correlate_and_is_cached(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        send = self._create_correlating_receivers([ProcessInstanceStatus.waiting.value] * 3)
        send.payload = {"other": 1}
        db.session.commit()
        retrieval_results: dict[str, Any] = {}
        engine = CustomBpmnScriptEngine()
        receives = MessageInstanceModel.query.filter_by(message_type="receive").all()
        with patch.object(engine.environment, "evaluate", side_effect=NameError("booking_id")) as evaluate:
            assert not any(receive.correlates(send, engine, retrieval_results=retrieval_results) for receive in receives)
        assert evaluate.call_count == 1

    def test_unmatched_send_without_ttl_is_never_requeued_for_the_scheduler(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # Before the send is rejected, the scheduled correlation job tries to claim it. It must not get it:
        # if it could, it would requeue the send after the rejection missed, and retry it forever.
        g.user = self.find_or_create_user()
        original_mark_not_accepted = MessageService._mark_send_message_not_accepted
        scheduler_claims: list[bool] = []

        def scheduler_runs_first(message_instance: MessageInstanceModel, *args: Any, **kwargs: Any) -> bool:
            scheduler_claims.append(MessageService._claim_ready_message_instance(message_instance))
            return original_mark_not_accepted(message_instance, *args, **kwargs)

        with (
            patch.object(MessageService, "_mark_send_message_not_accepted", side_effect=scheduler_runs_first),
            pytest.raises(ApiError) as exception_info,
        ):
            MessageService.run_process_model_from_message(
                "message_without_receiver",
                {"reference_id": 1001},
                ProcessInstanceExecutionMode.asynchronous.value,
            )

        assert exception_info.value.error_code == "message_not_accepted"
        assert scheduler_claims == [False]
        message_instance = MessageInstanceModel.query.filter_by(name="message_without_receiver").one()
        assert message_instance.status == MessageStatuses.not_accepted.value

    def test_a_locked_match_does_not_reload_the_other_receivers(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        # Taking a lock commits, which expires every loaded receiver. Receivers that do not match must
        # already have been ruled out by then, or each would be reloaded with its own queries.
        send = self._create_correlating_receivers([ProcessInstanceStatus.waiting.value] * 50)
        receives = MessageInstanceModel.query.filter_by(message_type="receive").order_by(MessageInstanceModel.id).all()
        for index, receive in enumerate(receives[1:]):
            receive.correlation_keys = {"booking_key": {"booking_id": 100 + index}}
        ProcessInstanceQueueModel.query.filter_by(process_instance_id=receives[0].process_instance_id).update(
            {"locked_by": "another worker", "locked_at_in_seconds": round(time.time())}
        )
        db.session.commit()
        db.session.expire_all()

        statements: list[str] = []

        def record_statement(*args: Any) -> None:
            statements.append(args[2])

        engine = db.engine
        event.listen(engine, "before_cursor_execute", record_statement)  # type: ignore[no-untyped-call]
        try:
            assert MessageService._try_correlate_with_existing_receiver(send, None) is None
        finally:
            event.remove(engine, "before_cursor_execute", record_statement)  # type: ignore[no-untyped-call]

        assert len(statements) < 20, statements

    def test_expiry_diagnostics_ignore_receivers_of_instances_that_cannot_receive(
        self,
        app: Flask,
        with_db_and_bpmn_file_cleanup: None,
    ) -> None:
        self._create_correlating_receivers([ProcessInstanceStatus.terminated.value] * 3)
        expires_at_in_seconds = round(time.time()) + 5
        expiring_send = MessageInstanceModel(
            message_type=MessageTypes.send.value,
            name="booking_message",
            payload={"booking_id": 7},
            status=MessageStatuses.ready.value,
            message_instance_uuid="77777777-7777-4777-8777-777777777777",
            expires_at_in_seconds=expires_at_in_seconds,
        )
        db.session.add(expiring_send)
        db.session.commit()

        MessageService.expire_ready_send_messages(now_in_seconds=expires_at_in_seconds + 1)

        db.session.refresh(expiring_send)
        assert expiring_send.status == MessageStatuses.expired.value
        assert "No receive event was waiting for message 'booking_message'" in expiring_send.failure_cause
