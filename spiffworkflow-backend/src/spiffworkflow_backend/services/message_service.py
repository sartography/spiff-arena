import contextlib
import time
from collections.abc import Generator
from collections.abc import Iterable
from copy import deepcopy
from reprlib import Repr
from typing import Any
from typing import NoReturn
from typing import cast
from uuid import UUID

from flask import current_app
from flask import g
from SpiffWorkflow.bpmn import BpmnEvent  # type: ignore
from SpiffWorkflow.bpmn.specs.event_definitions.message import CorrelationProperty  # type: ignore
from SpiffWorkflow.bpmn.specs.mixins import StartEventMixin  # type: ignore
from SpiffWorkflow.exceptions import SpiffWorkflowException  # type: ignore
from SpiffWorkflow.spiff.specs.event_definitions import MessageEventDefinition  # type: ignore
from sqlalchemy.orm import selectinload

from spiffworkflow_backend.background_processing.celery_tasks.process_instance_task_producer import (
    queue_message_start_process_instance,
)
from spiffworkflow_backend.background_processing.celery_tasks.process_instance_task_producer import (
    queue_process_instance_if_appropriate,
)
from spiffworkflow_backend.background_processing.celery_tasks.process_instance_task_producer import should_queue_process_instance
from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.helpers.schema_validation_helper import validate_instance_against_schema
from spiffworkflow_backend.helpers.spiff_enum import ProcessInstanceExecutionMode
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.message_instance import MessageInstanceModel
from spiffworkflow_backend.models.message_instance import MessageStatuses
from spiffworkflow_backend.models.message_instance import MessageTypes
from spiffworkflow_backend.models.message_model import MessageModel
from spiffworkflow_backend.models.message_triggerable_process_model import MessageTriggerableProcessModel
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.services.bpmn_process_service import BpmnProcessService
from spiffworkflow_backend.services.error_handling_service import ErrorHandlingService
from spiffworkflow_backend.services.message_instrumentation_service import MessageSendExpiry
from spiffworkflow_backend.services.message_instrumentation_service import MessageSendInstrumentation
from spiffworkflow_backend.services.model_sources import ModelSources
from spiffworkflow_backend.services.process_instance_queue_service import ProcessInstanceIsAlreadyLockedError
from spiffworkflow_backend.services.process_instance_queue_service import ProcessInstanceQueueService
from spiffworkflow_backend.services.process_instance_runtime import ProcessInstanceRuntime
from spiffworkflow_backend.services.process_instance_script_engine import CustomBpmnScriptEngine
from spiffworkflow_backend.services.process_instance_service import ProcessInstanceService
from spiffworkflow_backend.services.upsearch_service import UpsearchService
from spiffworkflow_backend.services.user_service import UserService
from spiffworkflow_backend.services.workflow_execution_service import TaskRunnability
from spiffworkflow_backend.utils.db_utils import exact_string_match


class MessageServiceError(Exception):
    pass


class MessageService:
    MAX_TIME_TO_LIVE_SECONDS = 300
    _waiting_send_message_ids_logged: set[int] = set()

    @classmethod
    def current_time_in_seconds(cls) -> int:
        return round(time.time())

    @classmethod
    def _validated_message_instance_uuid(cls, message_instance_uuid: str | None) -> str | None:
        if message_instance_uuid is None:
            return None
        if len(message_instance_uuid) > 40:
            raise ApiError(
                error_code="invalid_message_instance_uuid",
                message="message_instance_uuid must be 40 characters or fewer.",
                status_code=400,
            )
        try:
            parsed_uuid = UUID(message_instance_uuid)
        except ValueError as exception:
            raise ApiError(
                error_code="invalid_message_instance_uuid",
                message="message_instance_uuid must be a valid UUID.",
                status_code=400,
            ) from exception
        if str(parsed_uuid) != message_instance_uuid.lower():
            raise ApiError(
                error_code="invalid_message_instance_uuid",
                message="message_instance_uuid must be a valid UUID.",
                status_code=400,
            )
        return str(parsed_uuid)

    @classmethod
    def _validated_time_to_live(
        cls,
        time_to_live_in_seconds: int | None,
        message_instance_uuid: str | None,
    ) -> int:
        ttl = time_to_live_in_seconds or 0
        if ttl < 0:
            raise ApiError(
                error_code="invalid_time_to_live",
                message="time_to_live_in_seconds must be greater than or equal to 0.",
                status_code=400,
            )
        if ttl > cls.MAX_TIME_TO_LIVE_SECONDS:
            raise ApiError(
                error_code="invalid_time_to_live",
                message=f"time_to_live_in_seconds must be less than or equal to {cls.MAX_TIME_TO_LIVE_SECONDS}.",
                status_code=400,
            )
        if ttl > 0 and not message_instance_uuid:
            raise ApiError(
                error_code="message_instance_uuid_required",
                message="message_instance_uuid is required when time_to_live_in_seconds is greater than 0.",
                status_code=400,
            )
        return ttl

    @classmethod
    def _find_message_with_uuid(
        cls,
        message_instance_uuid: str | None,
    ) -> MessageInstanceModel | None:
        if not message_instance_uuid:
            return None
        return cast(
            MessageInstanceModel | None,
            MessageInstanceModel.query.filter_by(
                message_type=MessageTypes.send.value,
                message_instance_uuid=message_instance_uuid,
            )
            .order_by(MessageInstanceModel.id)
            .first(),
        )

    @classmethod
    def expire_ready_send_messages(cls, now_in_seconds: int | None = None, commit: bool = True) -> None:
        now = now_in_seconds if now_in_seconds is not None else cls.current_time_in_seconds()
        expired_messages = (
            MessageInstanceModel.query.filter_by(
                message_type=MessageTypes.send.value,
                status=MessageStatuses.ready.value,
            )
            .filter(cast(Any, MessageInstanceModel.expires_at_in_seconds).isnot(None))
            .filter(cast(Any, MessageInstanceModel.expires_at_in_seconds) <= now)
            .order_by(MessageInstanceModel.id)
            .all()
        )
        for message_instance in expired_messages:
            cls._expire_send_message(message_instance, MessageStatuses.ready.value, commit=False)
        if expired_messages and commit:
            db.session.commit()

    @classmethod
    def _expire_send_message(cls, message_instance_send: MessageInstanceModel, from_status: str, commit: bool = True) -> None:
        failure_cause, reason = cls._expired_send_message_failure_cause_and_reason(message_instance_send)
        # Guard on the status so that two processes expiring the same message record it once.
        rows_updated = (
            db.session.query(MessageInstanceModel)
            .filter(
                MessageInstanceModel.id == message_instance_send.id,
                MessageInstanceModel.status == from_status,
            )
            .update(
                {
                    "status": MessageStatuses.expired.value,
                    "failure_cause": failure_cause,
                    "updated_at_in_seconds": cls.current_time_in_seconds(),
                },
                synchronize_session=False,
            )
        )
        if rows_updated:
            MessageSendExpiry(
                message_instance_send.name,
                message_instance_send.id,
                message_instance_send.message_instance_uuid,
                reason,
            ).record_after_commit(db.session())
        db.session.expire(message_instance_send)
        if commit:
            db.session.commit()

    @classmethod
    def _expired_send_message_failure_cause_and_reason(cls, message_instance_send: MessageInstanceModel) -> tuple[str, str]:
        """Returns why nothing received the message and a low-cardinality reason for the expiry metric.

        This is a snapshot at cleanup time, not proof of a correlation mismatch: a matching
        receiver may have been locked or unable to receive the message before its TTL elapsed.
        """
        failure_cause = "Expired before any process instance received it."
        waiting_receive_messages_query = cls._receivable_ready_receive_messages_query().filter(
            MessageInstanceModel.name == message_instance_send.name
        )
        waiting_count = waiting_receive_messages_query.count()
        if waiting_count == 0:
            return (
                f"{failure_cause} No receive event was waiting for message '{message_instance_send.name}' at expiry cleanup.",
                "no_waiting_receiver",
            )

        # Receivers of one message normally share their correlation properties, so a few are enough to
        # find the expressions that pick the correlation values out of this message's payload.
        waiting_receive_messages = (
            waiting_receive_messages_query.options(selectinload(MessageInstanceModel.correlation_rules))
            .order_by(MessageInstanceModel.id.desc())  # type: ignore
            .limit(10)
            .all()
        )
        retrieval_expressions = sorted(
            {
                correlation_rule.retrieval_expression
                for waiting_receive_message in waiting_receive_messages
                for correlation_rule in waiting_receive_message.correlation_rules
                if correlation_rule.retrieval_expression
            }
        )
        failure_cause = (
            f"{failure_cause} {waiting_count} receive event(s) were waiting for message"
            f" '{message_instance_send.name}' at expiry cleanup, but it was not delivered to any of them."
        )
        if retrieval_expressions:
            expression_engine = CustomBpmnScriptEngine()
            correlation_values = []
            bounded_repr = Repr()
            bounded_repr.maxstring = 256
            # Diagnostics must not mutate the buffered payload or overflow MySQL's TEXT column.
            for retrieval_expression in retrieval_expressions[:20]:
                try:
                    value = bounded_repr.repr(
                        expression_engine.environment.evaluate(retrieval_expression, deepcopy(message_instance_send.payload))
                    )
                except Exception:
                    value = "<could not evaluate>"
                expression_label = (
                    retrieval_expression if len(retrieval_expression) <= 256 else retrieval_expression[:253] + "..."
                )
                correlation_values.append(f"{expression_label}={value}")
            failure_cause = f"{failure_cause} Sampled correlation values of this message: {', '.join(correlation_values)}."
        if len(failure_cause.encode("utf-8")) > 8192:
            failure_cause = failure_cause.encode("utf-8")[:8189].decode("utf-8", errors="ignore") + "..."
        return failure_cause, "waiting_receiver_not_delivered"

    @classmethod
    def correlate_send_message(
        cls,
        message_instance_send: MessageInstanceModel,
        execution_mode: str | None = None,
        receiving_process_instance_id: int | None = None,
        runtime_receive: ProcessInstanceRuntime | None = None,
        claim_message_instance: bool = True,
        instrumentation: MessageSendInstrumentation | None = None,
        *,
        sweep_expired_messages: bool = True,
        requeue_unmatched: bool = True,
    ) -> MessageInstanceModel | None:
        """Connects the given send message to a 'receive' message if possible.

        :param message_instance_send:
        :param sweep_expired_messages: Disable when the caller already swept expired messages.
            The individual message's TTL is still checked before correlation.
        :param requeue_unmatched: Put an unmatched send back to ready so the scheduled correlation job
            retries it. Disable when the caller will settle an unmatched send itself; it is then left running.
        :return: the message instance that received this message.
        """
        if sweep_expired_messages:
            with (
                instrumentation.phase("correlate_expire_ready_send_messages")
                if instrumentation is not None
                else contextlib.nullcontext()
            ):
                cls.expire_ready_send_messages()

        if claim_message_instance:
            with instrumentation.phase("claim_send_message") if instrumentation is not None else contextlib.nullcontext():
                claimed_send_message = cls._claim_ready_message_instance(message_instance_send)
            if not claimed_send_message:
                return None
        elif message_instance_send.status != MessageStatuses.running.value:
            raise MessageServiceError(
                f"Message instance {message_instance_send.id} must be running when claim_message_instance is False."
            )

        if (
            message_instance_send.expires_at_in_seconds is not None
            and message_instance_send.expires_at_in_seconds <= cls.current_time_in_seconds()
        ):
            cls._expire_send_message(message_instance_send, MessageStatuses.running.value)
            return None

        message_instance_receive: MessageInstanceModel | None = None

        # Let the methods handle the exceptions to ensure the proper variables are set so we do not lose errors

        # First, try to find an existing process instance waiting for this message
        with instrumentation.phase("correlate_existing_receiver") if instrumentation is not None else contextlib.nullcontext():
            message_instance_receive = cls._try_correlate_with_existing_receiver(
                message_instance_send,
                execution_mode,
                receiving_process_instance_id=receiving_process_instance_id,
                runtime_receive=runtime_receive,
                instrumentation=instrumentation,
            )
        if message_instance_receive is not None:
            if instrumentation is not None:
                instrumentation.set_correlation_result("existing_receive")
            return message_instance_receive

        if message_instance_send.status == MessageStatuses.not_accepted.value:
            return None

        # No existing receiver found, try to start a new process
        with instrumentation.phase("correlate_message_start") if instrumentation is not None else contextlib.nullcontext():
            message_instance_receive = cls._try_start_new_process_for_message(
                message_instance_send,
                execution_mode,
                instrumentation=instrumentation,
            )
        if message_instance_receive is not None:
            if instrumentation is not None:
                instrumentation.set_correlation_result("message_start")
            return message_instance_receive

        if message_instance_send.status == MessageStatuses.not_accepted.value:
            return None

        if not requeue_unmatched:
            return None

        # No match found - reset send message to ready so it can be tried again later
        with instrumentation.phase("reset_unmatched_send_message") if instrumentation is not None else contextlib.nullcontext():
            message_instance_send.status = MessageStatuses.ready.value
            db.session.add(message_instance_send)
            db.session.commit()
        return None

    @classmethod
    def correlate_ready_send_messages_for_process_instance(
        cls,
        message_names: Iterable[str],
        receiving_process_instance: ProcessInstanceModel,
        runtime_receive: ProcessInstanceRuntime,
        execution_mode: str | None = None,
    ) -> None:
        cls.expire_ready_send_messages()
        names = list(set(message_names))
        if not names:
            return

        message_instances_send: list[MessageInstanceModel] = (
            MessageInstanceModel.query.filter_by(
                message_type=MessageTypes.send.value,
                status=MessageStatuses.ready.value,
            )
            .filter(MessageInstanceModel.name.in_(names))  # type: ignore
            .filter(cast(Any, MessageInstanceModel.expires_at_in_seconds).isnot(None))
            .order_by(MessageInstanceModel.id)
            .all()
        )

        for message_instance_send in message_instances_send:
            cls.correlate_send_message(
                message_instance_send,
                execution_mode=execution_mode,
                receiving_process_instance_id=receiving_process_instance.id,
                runtime_receive=runtime_receive,
                sweep_expired_messages=False,
            )

    @classmethod
    def _message_name_matches(cls, column: Any, message_instance_send: MessageInstanceModel) -> Any:
        """Filter for receivers of this send by message name.

        A send without a process instance came from outside a workflow, such as POST /messages or the public form.
        Permissions checked its name as spelled in the url, so it must only reach messages with exactly that name,
        even with a case and accent insensitive collation. Sends thrown by a workflow keep the database's comparison.
        """
        # the model types process_instance_id as int, but the column is nullable
        if not message_instance_send.process_instance_id:
            return exact_string_match(column, message_instance_send.name)
        return column == message_instance_send.name

    @classmethod
    def _receivable_ready_receive_messages_query(cls) -> Any:
        """Ready receive messages whose process instance can take a message now.

        active_statuses() are exactly the statuses where can_receive_message() is true. Terminated instances
        keep their ready receive messages, so without this filter they count as waiting receivers.
        """
        return (
            MessageInstanceModel.query.join(
                ProcessInstanceModel, ProcessInstanceModel.id == MessageInstanceModel.process_instance_id
            )
            .filter(MessageInstanceModel.status == MessageStatuses.ready.value)
            .filter(MessageInstanceModel.message_type == MessageTypes.receive.value)
            .filter(ProcessInstanceModel.status.in_(ProcessInstanceModel.active_statuses()))  # type: ignore
        )

    @classmethod
    def _try_correlate_with_existing_receiver(
        cls,
        message_instance_send: MessageInstanceModel,
        execution_mode: str | None,
        receiving_process_instance_id: int | None = None,
        runtime_receive: ProcessInstanceRuntime | None = None,
        instrumentation: MessageSendInstrumentation | None = None,
    ) -> MessageInstanceModel | None:
        """Try to find and correlate with an existing process instance waiting for this message."""
        # Skip receivers whose process instance cannot take the message. Each receiver that correlates costs
        # a lock round trip before can_receive_message is checked, so leaving them in this query made every
        # send slower. can_receive_message is checked again under the lock: the status can change meanwhile.
        available_receive_messages_query = (
            cls._receivable_ready_receive_messages_query()
            .options(selectinload(MessageInstanceModel.correlation_rules))
            .filter(cls._message_name_matches(MessageInstanceModel.name, message_instance_send))
            .order_by(MessageInstanceModel.id)
        )
        if receiving_process_instance_id is not None:
            available_receive_messages_query = available_receive_messages_query.filter(
                MessageInstanceModel.process_instance_id == receiving_process_instance_id
            )
        available_receive_messages: list[MessageInstanceModel] = available_receive_messages_query.all()

        receiving_process_instance: ProcessInstanceModel | None = None
        message_instance_receive: MessageInstanceModel | None = None

        # One engine and one evaluation per retrieval expression for this send, however many receivers it is
        # compared against: the expressions read only the send's payload.
        expression_engine = CustomBpmnScriptEngine()
        retrieval_results: dict[str, Any] = {}
        try:
            # Match every candidate before taking any lock. Taking a lock commits, and a commit expires all
            # loaded receivers, so comparing the rest afterwards would reload them one query at a time.
            correlating_receive_messages = [
                candidate
                for candidate in available_receive_messages
                if candidate.correlates(message_instance_send, expression_engine, retrieval_results=retrieval_results)
            ]
            for message_instance_receive in correlating_receive_messages:
                receiving_process_instance = cls.get_process_instance_for_message_instance(message_instance_receive)

                try:
                    with ProcessInstanceQueueService.dequeued(receiving_process_instance, max_attempts=1):
                        if not receiving_process_instance.can_receive_message():
                            continue

                        # Reject only the send, before claiming the receiver. Do not raise inside
                        # dequeued(): that context treats exceptions as process execution failures.
                        if not cls._validate_external_message_for_receiver(
                            message_instance_send, receiving_process_instance.process_model_identifier
                        ):
                            return None

                        if not cls._claim_ready_message_instance(message_instance_receive):
                            continue

                        runtime_receive_to_use = None
                        if (
                            runtime_receive is not None
                            and runtime_receive.process_instance_model.id == receiving_process_instance.id
                        ):
                            runtime_receive_to_use = runtime_receive

                        cls.process_message_receive(
                            receiving_process_instance,
                            message_instance_receive,
                            message_instance_send,
                            execution_mode=execution_mode,
                            runtime_receive=runtime_receive_to_use,
                            instrumentation=instrumentation,
                        )
                        cls._mark_messages_completed(message_instance_send, message_instance_receive)
                        if runtime_receive_to_use is not None:
                            runtime_receive_to_use.save()
                        else:
                            db.session.commit()

                except ProcessInstanceIsAlreadyLockedError as exception:
                    # Keep looking, but preserve contention if no receiver accepts the message.
                    if instrumentation is not None:
                        instrumentation.correlation_lock_error = exception
                    continue

                # Publish only after dequeued() released the lock: a worker that picks the job up while
                # this request still holds it gets ProcessInstanceIsAlreadyLockedError, and the tasks the
                # message made ready would wait for a run nobody else schedules.
                if should_queue_process_instance(execution_mode=execution_mode):
                    queue_process_instance_if_appropriate(receiving_process_instance, execution_mode=execution_mode)

                return message_instance_receive
        except Exception as exception:
            cls._handle_correlation_failure(
                exception,
                message_instance_send,
                message_instance_receive,
                receiving_process_instance,
            )
            raise

        return None

    @classmethod
    def _claim_ready_message_instance(cls, message_instance: MessageInstanceModel) -> bool:
        """Atomically claim a ready message instance before delivery."""
        return cls._transition_message_instance_status(
            message_instance,
            MessageStatuses.ready.value,
            MessageStatuses.running.value,
        )

    @classmethod
    def _transition_message_instance_status(
        cls,
        message_instance: MessageInstanceModel,
        from_status: str,
        to_status: str,
    ) -> bool:
        rows_updated = (
            db.session.query(MessageInstanceModel)
            .filter(
                MessageInstanceModel.id == message_instance.id,
                MessageInstanceModel.status == from_status,
            )
            .update(
                {
                    "status": to_status,
                    "updated_at_in_seconds": cls.current_time_in_seconds(),
                },
                synchronize_session=False,
            )
        )
        db.session.commit()
        if rows_updated == 0:
            db.session.expire(message_instance)
            return False

        db.session.refresh(message_instance)
        return True

    @classmethod
    def _try_start_new_process_for_message(
        cls,
        message_instance_send: MessageInstanceModel,
        execution_mode: str | None,
        instrumentation: MessageSendInstrumentation | None = None,
    ) -> MessageInstanceModel | None:
        """Try to start a new process instance that can receive this message."""

        receiving_process_instance: ProcessInstanceModel | None = None
        message_instance_receive: MessageInstanceModel | None = None

        try:
            message_triggerable_process_model: MessageTriggerableProcessModel | None = (
                MessageTriggerableProcessModel.query.filter(
                    cls._message_name_matches(MessageTriggerableProcessModel.message_name, message_instance_send)
                ).first()
            )

            if message_triggerable_process_model is None:
                return None

            # Validate before creating/reserving a process, including asynchronous starts.
            if not cls._validate_external_message_for_receiver(
                message_instance_send, message_triggerable_process_model.process_model_identifier
            ):
                return None

            user: UserModel = (
                message_instance_send.user if message_instance_send.user is not None else UserService.find_or_create_system_user()
            )

            if execution_mode == ProcessInstanceExecutionMode.asynchronous.value and should_queue_process_instance(
                execution_mode=execution_mode
            ):
                receiving_process_instance = cls._reserve_process_instance_for_async_message_start(
                    message_instance_send,
                    message_triggerable_process_model,
                    user,
                    instrumentation,
                )
                cls._enqueue_reserved_process_instance_for_message_start(
                    receiving_process_instance,
                    message_instance_send,
                    message_triggerable_process_model,
                    instrumentation,
                )
                return message_instance_send

            with cls._started_process_with_message(
                message_triggerable_process_model,
                user,
                message_instance_send=message_instance_send,
                execution_mode=execution_mode,
                instrumentation=instrumentation,
            ) as (receiving_process_instance, runtime_receive):
                message_instance_receive = cls._deliver_message_to_started_process(
                    receiving_process_instance,
                    message_instance_send,
                    runtime_receive,
                    execution_mode=execution_mode,
                    instrumentation=instrumentation,
                )

            if should_queue_process_instance(execution_mode=execution_mode):
                queue_process_instance_if_appropriate(receiving_process_instance, execution_mode=execution_mode)

            return message_instance_receive

        except Exception as exception:
            cls._handle_correlation_failure(
                exception,
                message_instance_send,
                message_instance_receive,
                receiving_process_instance,
            )
            raise

    @classmethod
    def _reserve_process_instance_for_async_message_start(
        cls,
        message_instance_send: MessageInstanceModel,
        message_triggerable_process_model: MessageTriggerableProcessModel,
        user: UserModel,
        instrumentation: MessageSendInstrumentation | None,
    ) -> ProcessInstanceModel:
        reserve_phase = (
            instrumentation.phase("reserve_message_start_process_instance")
            if instrumentation is not None
            else contextlib.nullcontext()
        )
        with reserve_phase:
            receiving_process_instance = ProcessInstanceService.reserve_process_instance_from_process_model_identifier(
                message_triggerable_process_model.process_model_identifier,
                user,
                commit_db=False,
            )
            message_instance_send.process_instance_id = receiving_process_instance.id
            db.session.add(message_instance_send)
            db.session.commit()
        return receiving_process_instance

    @classmethod
    def _enqueue_reserved_process_instance_for_message_start(
        cls,
        receiving_process_instance: ProcessInstanceModel,
        message_instance_send: MessageInstanceModel,
        message_triggerable_process_model: MessageTriggerableProcessModel,
        instrumentation: MessageSendInstrumentation | None,
    ) -> None:
        queue_phase = (
            instrumentation.phase("queue_message_start_process_instance")
            if instrumentation is not None
            else contextlib.nullcontext()
        )
        with queue_phase:
            queue_message_start_process_instance(
                receiving_process_instance.id,
                message_instance_send.id,
                message_triggerable_process_model.id,
            )

    @classmethod
    def _deliver_message_to_started_process(
        cls,
        receiving_process_instance: ProcessInstanceModel,
        message_instance_send: MessageInstanceModel,
        runtime_receive: ProcessInstanceRuntime,
        execution_mode: str | None,
        instrumentation: MessageSendInstrumentation | None = None,
    ) -> MessageInstanceModel:
        receive_message_phase = (
            instrumentation.phase("find_started_process_receive_message")
            if instrumentation is not None
            else contextlib.nullcontext()
        )
        with receive_message_phase:
            message_instance_receive = MessageInstanceModel.query.filter_by(
                process_instance_id=receiving_process_instance.id,
                message_type=MessageTypes.receive.value,
                status=MessageStatuses.ready.value,
            ).first()

        if message_instance_receive is None:
            raise MessageServiceError(
                f"Expected to find a receive message instance for newly started process {receiving_process_instance.id}"
            )

        with instrumentation.phase("claim_receive_message") if instrumentation is not None else contextlib.nullcontext():
            claimed_receive_message = cls._claim_ready_message_instance(message_instance_receive)
        if not claimed_receive_message:
            raise MessageServiceError(f"Could not claim receive message instance {message_instance_receive.id}")

        cls.process_message_receive(
            receiving_process_instance,
            message_instance_receive,
            message_instance_send,
            execution_mode=execution_mode,
            runtime_receive=runtime_receive,
            instrumentation=instrumentation,
        )
        cls._mark_messages_completed(message_instance_send, message_instance_receive)
        runtime_receive.save()
        return cast(MessageInstanceModel, message_instance_receive)

    @classmethod
    def _mark_messages_completed(
        cls,
        message_instance_send: MessageInstanceModel,
        message_instance_receive: MessageInstanceModel,
    ) -> None:
        """Mark both send and receive messages as completed and link them."""
        message_instance_receive.status = MessageStatuses.completed.value
        message_instance_receive.counterpart_id = message_instance_send.id
        db.session.add(message_instance_receive)

        message_instance_send.status = MessageStatuses.completed.value
        message_instance_send.counterpart_id = message_instance_receive.id
        db.session.add(message_instance_send)

    @classmethod
    def _handle_correlation_failure(
        cls,
        exception: Exception,
        message_instance_send: MessageInstanceModel,
        message_instance_receive: MessageInstanceModel | None,
        receiving_process_instance: ProcessInstanceModel | None = None,
    ) -> None:
        """Handle failure during message correlation by marking messages as failed."""
        # Don't rollback - the message failed and we need to preserve the failure state
        failure_cause = str(exception)

        message_instance_send.status = MessageStatuses.failed.value
        message_instance_send.failure_cause = failure_cause
        db.session.add(message_instance_send)

        if message_instance_receive is not None:
            message_instance_receive.status = MessageStatuses.failed.value
            message_instance_receive.failure_cause = failure_cause
            db.session.add(message_instance_receive)

        db.session.commit()

        if receiving_process_instance is not None:
            ErrorHandlingService.handle_error(receiving_process_instance, exception)

        if isinstance(exception, SpiffWorkflowException):
            if receiving_process_instance is not None:
                exception.add_note(
                    f"The process instance {receiving_process_instance.id} encountered an error and failed after starting."
                )
            else:
                exception.add_note("The process instance encountered an error and failed after starting.")

    @classmethod
    def _mark_send_message_not_accepted(
        cls,
        message_instance_send: MessageInstanceModel,
        failure_cause: str,
        from_status: str = MessageStatuses.ready.value,
    ) -> bool:
        rows_updated = (
            db.session.query(MessageInstanceModel)
            .filter(
                MessageInstanceModel.id == message_instance_send.id,
                MessageInstanceModel.status == from_status,
            )
            .update(
                {
                    "status": MessageStatuses.not_accepted.value,
                    "failure_cause": failure_cause,
                    "updated_at_in_seconds": cls.current_time_in_seconds(),
                },
                synchronize_session=False,
            )
        )
        db.session.commit()
        if rows_updated == 0:
            db.session.expire(message_instance_send)
            return False

        db.session.refresh(message_instance_send)
        return True

    @classmethod
    def _message_not_accepted_message(cls, modified_message_name: str) -> str:
        return (
            "No running process instances correlate with the given message"
            f" name of '{modified_message_name}'.  And this message name is not"
            " currently associated with any process Start Event. Nothing"
            " to do."
        )

    @classmethod
    def _raise_message_not_accepted(cls, message: str, cause: Exception | None = None) -> NoReturn:
        raise ApiError(
            error_code="message_not_accepted",
            message=message,
            status_code=400,
        ) from cause

    @classmethod
    def correlate_all_message_instances(
        cls,
        execution_mode: str | None = None,
    ) -> None:
        """Look at ALL the Send and Receive Messages and attempt to find correlations."""
        cls.expire_ready_send_messages()
        message_instances_send: list[MessageInstanceModel] = MessageInstanceModel.query.filter_by(
            message_type=MessageTypes.send.value,
            status=MessageStatuses.ready.value,
        ).all()

        # This runs every few seconds, so log each waiting message once rather than on every pass.
        ready_ids = {message_instance_send.id for message_instance_send in message_instances_send}
        cls._waiting_send_message_ids_logged = cls._waiting_send_message_ids_logged & ready_ids
        for message_instance_send in message_instances_send:
            if message_instance_send.id not in cls._waiting_send_message_ids_logged:
                current_app.logger.info(
                    f"Runtime waiting send messages: Processing message id {message_instance_send.id}. "
                    f"Name: '{message_instance_send.name}'"
                )
                cls._waiting_send_message_ids_logged.add(message_instance_send.id)
            cls.correlate_send_message(message_instance_send, execution_mode=execution_mode, sweep_expired_messages=False)

    @classmethod
    def start_process_with_message(
        cls,
        message_triggerable_process_model: MessageTriggerableProcessModel,
        user: UserModel,
        message_instance_send: MessageInstanceModel | None = None,
        execution_mode: str | None = None,
        instrumentation: MessageSendInstrumentation | None = None,
    ) -> tuple[ProcessInstanceModel, ProcessInstanceRuntime]:
        """Start up a process instance, so it is ready to catch the event."""
        with cls._started_process_with_message(
            message_triggerable_process_model,
            user,
            message_instance_send=message_instance_send,
            execution_mode=execution_mode,
            instrumentation=instrumentation,
        ) as result:
            return result

    @classmethod
    @contextlib.contextmanager
    def _started_process_with_message(
        cls,
        message_triggerable_process_model: MessageTriggerableProcessModel,
        user: UserModel,
        message_instance_send: MessageInstanceModel | None = None,
        execution_mode: str | None = None,
        instrumentation: MessageSendInstrumentation | None = None,
    ) -> Generator[tuple[ProcessInstanceModel, ProcessInstanceRuntime], None, None]:
        with instrumentation.phase("create_process_instance") if instrumentation is not None else contextlib.nullcontext():
            receiving_process_instance = ProcessInstanceService.create_process_instance_from_process_model_identifier(
                message_triggerable_process_model.process_model_identifier,
                user,
                commit_db=False,
                instrumentation=instrumentation,
            )
            db.session.flush()
        with cls._initialized_process_with_message(
            receiving_process_instance,
            message_triggerable_process_model,
            message_instance_send=message_instance_send,
            execution_mode=execution_mode,
            instrumentation=instrumentation,
        ) as runtime_receive:
            yield (receiving_process_instance, runtime_receive)

    @classmethod
    @contextlib.contextmanager
    def _initialized_process_with_message(
        cls,
        receiving_process_instance: ProcessInstanceModel,
        message_triggerable_process_model: MessageTriggerableProcessModel,
        message_instance_send: MessageInstanceModel | None = None,
        execution_mode: str | None = None,
        instrumentation: MessageSendInstrumentation | None = None,
    ) -> Generator[ProcessInstanceRuntime, None, None]:
        with ProcessInstanceQueueService.dequeued(receiving_process_instance):
            initialize_runtime_phase = (
                instrumentation.phase("initialize_process_instance_runtime")
                if instrumentation is not None
                else contextlib.nullcontext()
            )
            with initialize_runtime_phase:
                runtime_receive = ProcessInstanceRuntime(receiving_process_instance)
                cls._cancel_non_matching_start_events(runtime_receive, message_triggerable_process_model)

            execution_strategy_name = None
            if execution_mode == ProcessInstanceExecutionMode.synchronous.value:
                execution_strategy_name = "greedy"

            # Add correlations to the BPMN instance if needed so receive messages can use them later.
            if (
                message_instance_send is not None
                and message_instance_send.correlation_keys
                and not runtime_receive.bpmn_process_instance.correlations
            ):
                runtime_receive.bpmn_process_instance.correlations = message_instance_send.correlation_keys

            # Persist the new receiver before it handles the message. A message-triggered service task can expose a callback
            # URL immediately, and that callback runs in another request.
            with instrumentation.phase("initial_engine_steps") if instrumentation is not None else contextlib.nullcontext():
                runtime_receive.do_engine_steps(save=True, execution_strategy_name=execution_strategy_name, needs_dequeue=False)
            yield runtime_receive

    @classmethod
    def start_reserved_process_from_message(
        cls,
        receiving_process_instance: ProcessInstanceModel,
        message_instance_send: MessageInstanceModel,
        message_triggerable_process_model: MessageTriggerableProcessModel,
    ) -> MessageInstanceModel:
        counterpart = cls._completed_counterpart_for_reserved_message(message_instance_send)
        if counterpart is not None:
            return counterpart

        cls._validate_reserved_message_start(receiving_process_instance, message_instance_send)

        message_instance_receive: MessageInstanceModel | None = None
        try:
            cls._prepare_reserved_process_for_message_start(receiving_process_instance)
            with cls._reserved_process_with_delivered_message(
                receiving_process_instance,
                message_instance_send,
                message_triggerable_process_model,
            ) as (message_instance_receive, runtime_receive):
                task_runnability = runtime_receive.do_engine_steps(
                    save=True,
                    execution_strategy_name="queue_instructions_for_end_user",
                    needs_dequeue=False,
                )
            if task_runnability == TaskRunnability.has_ready_tasks:
                queue_process_instance_if_appropriate(
                    receiving_process_instance,
                    execution_mode=ProcessInstanceExecutionMode.asynchronous.value,
                )
            return message_instance_receive
        except Exception as exception:
            cls._handle_correlation_failure(
                exception,
                message_instance_send,
                message_instance_receive,
                receiving_process_instance,
            )
            raise

    @classmethod
    def _completed_counterpart_for_reserved_message(
        cls,
        message_instance_send: MessageInstanceModel,
    ) -> MessageInstanceModel | None:
        if message_instance_send.status != MessageStatuses.completed.value:
            return None

        counterpart = cast(
            MessageInstanceModel | None,
            MessageInstanceModel.query.filter_by(id=message_instance_send.counterpart_id).first(),
        )
        if counterpart is None:
            raise MessageServiceError(
                f"Completed send message instance {message_instance_send.id} has no receive-message counterpart"
            )
        return counterpart

    @classmethod
    def _validate_reserved_message_start(
        cls,
        receiving_process_instance: ProcessInstanceModel,
        message_instance_send: MessageInstanceModel,
    ) -> None:
        if message_instance_send.status != MessageStatuses.running.value:
            raise MessageServiceError(
                f"Reserved send message instance {message_instance_send.id} has unexpected status "
                f"{message_instance_send.status!r}"
            )
        if message_instance_send.process_instance_id != receiving_process_instance.id:
            raise MessageServiceError(
                f"Reserved send message instance {message_instance_send.id} is not associated with process instance "
                f"{receiving_process_instance.id}"
            )

    @classmethod
    def _prepare_reserved_process_for_message_start(
        cls,
        receiving_process_instance: ProcessInstanceModel,
    ) -> None:
        specs = ModelSources.for_instance(receiving_process_instance).specs(receiving_process_instance.process_model_identifier)
        BpmnProcessService.persist_bpmn_process_definition(
            receiving_process_instance.process_model_identifier,
            specs=specs,
        )

    @classmethod
    @contextlib.contextmanager
    def _reserved_process_with_delivered_message(
        cls,
        receiving_process_instance: ProcessInstanceModel,
        message_instance_send: MessageInstanceModel,
        message_triggerable_process_model: MessageTriggerableProcessModel,
    ) -> Generator[tuple[MessageInstanceModel, ProcessInstanceRuntime], None, None]:
        with cls._initialized_process_with_message(
            receiving_process_instance,
            message_triggerable_process_model,
            message_instance_send=message_instance_send,
            execution_mode=ProcessInstanceExecutionMode.asynchronous.value,
        ) as runtime_receive:
            message_instance_receive = cls._deliver_message_to_started_process(
                receiving_process_instance,
                message_instance_send,
                runtime_receive,
                execution_mode=ProcessInstanceExecutionMode.asynchronous.value,
            )
            yield message_instance_receive, runtime_receive

    @staticmethod
    def process_message_receive(
        receiving_process_instance: ProcessInstanceModel,
        message_instance_receive: MessageInstanceModel,
        message_instance_send: MessageInstanceModel,
        execution_mode: str | None = None,
        runtime_receive: ProcessInstanceRuntime | None = None,
        instrumentation: MessageSendInstrumentation | None = None,
    ) -> None:
        correlation_properties = []
        for cr in message_instance_receive.correlation_rules:
            correlation_properties.append(
                CorrelationProperty(
                    name=cr.name,
                    retrieval_expression=cr.retrieval_expression,
                    correlation_keys=cr.correlation_key_names,
                )
            )
        bpmn_message = MessageEventDefinition(
            name=message_instance_send.name,
            correlation_properties=correlation_properties,
        )
        with instrumentation.phase("calculate_message_correlations") if instrumentation is not None else contextlib.nullcontext():
            correlations = bpmn_message.calculate_correlations(
                CustomBpmnScriptEngine(), bpmn_message.correlation_properties, message_instance_send.payload
            )
        bpmn_event = BpmnEvent(
            event_definition=bpmn_message,
            payload=message_instance_send.payload,
            correlations=correlations,
        )

        runtime_receive_to_use: ProcessInstanceRuntime
        save_engine_steps: bool
        if runtime_receive is not None:
            runtime_receive_to_use = runtime_receive
            save_engine_steps = False
        else:
            runtime_receive_to_use = ProcessInstanceRuntime(receiving_process_instance)
            save_engine_steps = True

        with instrumentation.phase("send_bpmn_message_event") if instrumentation is not None else contextlib.nullcontext():
            runtime_receive_to_use.bpmn_process_instance.send_event(bpmn_event)

        if should_queue_process_instance(execution_mode=execution_mode):
            # even if we are queueing, we ran a "send_event" call up above, and it updated some tasks.
            # we need to serialize these task updates to the db. do_engine_steps with save does that.
            with instrumentation.phase("receive_engine_steps") if instrumentation is not None else contextlib.nullcontext():
                runtime_receive_to_use.do_engine_steps(
                    save=save_engine_steps, execution_strategy_name="run_current_ready_tasks", needs_dequeue=save_engine_steps
                )
        elif not ProcessInstanceQueueService.is_enqueued_to_run_in_the_future(receiving_process_instance):
            execution_strategy_name = None
            if execution_mode == ProcessInstanceExecutionMode.synchronous.value:
                execution_strategy_name = "greedy"
            with instrumentation.phase("receive_engine_steps") if instrumentation is not None else contextlib.nullcontext():
                runtime_receive_to_use.do_engine_steps(
                    save=save_engine_steps, execution_strategy_name=execution_strategy_name, needs_dequeue=save_engine_steps
                )

        with instrumentation.phase("complete_receive_message") if instrumentation is not None else contextlib.nullcontext():
            message_instance_receive.status = MessageStatuses.completed.value
            db.session.add(message_instance_receive)
            if save_engine_steps:
                db.session.commit()

    @classmethod
    def find_message_triggerable_process_model(cls, modified_message_name: str) -> MessageTriggerableProcessModel:
        message_name, process_group_identifier = MessageInstanceModel.split_modified_message_name(modified_message_name)
        potential_matches: list[MessageTriggerableProcessModel] = MessageTriggerableProcessModel.query.filter(
            exact_string_match(MessageTriggerableProcessModel.message_name, message_name)
        ).all()
        actual_matches = []
        for potential_match in potential_matches:
            pgi, _ = potential_match.process_model_identifier.rsplit("/", 1)
            if pgi.startswith(process_group_identifier):
                actual_matches.append(potential_match)

        if len(actual_matches) == 0:
            raise ApiError(
                error_code="message_triggerable_process_model_not_found",
                message=(
                    f"Could not find a message triggerable process model for {modified_message_name} in the scope of group"
                    f" {process_group_identifier}"
                ),
                status_code=400,
            )

        if len(actual_matches) > 1:
            message_names = [f"{m.process_model_identifier} - {m.message_name}" for m in actual_matches]
            raise ApiError(
                error_code="multiple_message_triggerable_process_models_found",
                message=f"Found {len(actual_matches)}. Expected 1. Found entries: {message_names}",
                status_code=400,
            )
        mtp: MessageTriggerableProcessModel = actual_matches[0]
        return mtp

    @classmethod
    def validate_message_body(cls, message_name: str, body: dict[str, Any], process_model_identifier: str) -> None:
        if not current_app.config.get("SPIFFWORKFLOW_BACKEND_VALIDATE_MESSAGE_BODY_AGAINST_SCHEMA", False):
            return

        # The selected receiver supplies the scope, never the caller's optional URL prefix.
        locations = UpsearchService.upsearch_locations(process_model_identifier)
        messages = MessageModel.query.filter(
            MessageModel.identifier == message_name,
            MessageModel.location.in_(locations),  # type: ignore
        ).all()
        if not messages:
            return
        message = min(messages, key=lambda model: locations.index(model.location))
        validate_instance_against_schema(
            instance=body,
            schema=message.schema,
            error_code="message_data_validation_error",
            error_prefix=f"Message data validation failed for '{message_name}' at '{message.location or '/'}'",
        )

    @classmethod
    def _validate_external_message_for_receiver(
        cls, message_instance_send: MessageInstanceModel, process_model_identifier: str
    ) -> bool:
        # Only external posts are validated. Internal BPMN sends carry their sending process's id; an
        # external send only gains one when an async start reserves its receiver, after validation.
        if cast(int | None, message_instance_send.process_instance_id) is not None:
            return True
        try:
            cls.validate_message_body(message_instance_send.name, message_instance_send.payload, process_model_identifier)
        except ApiError as error:
            # Keep the diagnostic, but do not consume the receiver or error its process. Returning
            # normally also lets buffered-message sweeps continue with other sends/receivers.
            cls._mark_send_message_not_accepted(message_instance_send, error.message, from_status=MessageStatuses.running.value)
            return False
        return True

    @classmethod
    def run_process_model_from_message(
        cls,
        modified_message_name: str,
        body: dict[str, Any],
        execution_mode: str | None = None,
        time_to_live_in_seconds: int | None = None,
        message_instance_uuid: str | None = None,
    ) -> MessageInstanceModel:
        message_name, _process_group_identifier = MessageInstanceModel.split_modified_message_name(modified_message_name)
        ttl = cls._validated_time_to_live(time_to_live_in_seconds, message_instance_uuid)
        message_instance_uuid = cls._validated_message_instance_uuid(message_instance_uuid)
        instrumentation = MessageSendInstrumentation(
            modified_message_name=modified_message_name,
            message_name=message_name,
            execution_mode=execution_mode,
            ttl=ttl,
            message_instance_uuid=message_instance_uuid,
        )
        message_instance: MessageInstanceModel | None = None
        now_in_seconds = cls.current_time_in_seconds()
        expires_at_in_seconds = now_in_seconds + ttl if ttl > 0 else None

        try:
            with instrumentation.phase("expire_ready_send_messages"):
                cls.expire_ready_send_messages(now_in_seconds=now_in_seconds)

            with instrumentation.phase("find_existing_message_uuid"):
                existing_message_instance = cls._find_message_with_uuid(
                    message_instance_uuid,
                )

            if existing_message_instance is not None:
                if existing_message_instance.name != message_name or existing_message_instance.payload != body:
                    instrumentation.finish(
                        "message_instance_uuid_conflict",
                        message_instance_id=existing_message_instance.id,
                        error_code="message_instance_uuid_conflict",
                    )
                    raise ApiError(
                        error_code="message_instance_uuid_conflict",
                        message=(
                            "A message with the same message_instance_uuid already exists for a different message or payload."
                        ),
                        status_code=409,
                    )
                if existing_message_instance.status == MessageStatuses.not_accepted.value:
                    instrumentation.finish(
                        "not_accepted",
                        message_instance_id=existing_message_instance.id,
                        error_code="message_not_accepted",
                    )
                    cls._raise_message_not_accepted(
                        existing_message_instance.failure_cause or cls._message_not_accepted_message(modified_message_name)
                    )
                instrumentation.finish("idempotent_replay", message_instance_id=existing_message_instance.id)
                return existing_message_instance

            # Create the send message
            # TODO: support the full message id - including process group - in message instance
            message_instance = MessageInstanceModel(
                message_type=MessageTypes.send.value,
                name=message_name,
                payload=body,
                status=MessageStatuses.running.value,
                user_id=g.user.id,
                message_instance_uuid=message_instance_uuid,
                expires_at_in_seconds=expires_at_in_seconds,
            )
            with instrumentation.phase("create_send_message"):
                db.session.add(message_instance)
                db.session.commit()

            receiver_message = cls.correlate_send_message(
                message_instance,
                execution_mode=execution_mode,
                claim_message_instance=False,
                instrumentation=instrumentation,
                sweep_expired_messages=False,
                # A send with no TTL is rejected right below if nothing takes it. Requeueing it first would
                # let the scheduled correlation job claim it in between: the rejection would then miss, and
                # the job would requeue it, leaving a send that is retried every few seconds and never expires.
                requeue_unmatched=ttl > 0,
            )
            if receiver_message is None:
                if message_instance.status == MessageStatuses.not_accepted.value:
                    instrumentation.finish(
                        "message_data_validation_error",
                        message_instance_id=message_instance.id,
                        error_code="message_data_validation_error",
                    )
                    raise ApiError(
                        error_code="message_data_validation_error",
                        message=message_instance.failure_cause,
                        status_code=400,
                    )
                if ttl > 0:
                    instrumentation.finish("buffered", message_instance_id=message_instance.id)
                    return message_instance
                message_not_accepted = cls._message_not_accepted_message(modified_message_name)
                with instrumentation.phase("mark_send_message_not_accepted"):
                    marked_not_accepted = cls._mark_send_message_not_accepted(
                        message_instance, message_not_accepted, from_status=MessageStatuses.running.value
                    )
                if not marked_not_accepted:
                    instrumentation.finish("idempotent_replay", message_instance_id=message_instance.id)
                    return message_instance
                instrumentation.finish(
                    "not_accepted",
                    message_instance_id=message_instance.id,
                    error_code="message_not_accepted",
                )
                cls._raise_message_not_accepted(message_not_accepted, cause=instrumentation.correlation_lock_error)

            instrumentation.finish(
                instrumentation.correlation_result or "correlated",
                message_instance_id=message_instance.id,
                receiver_message_instance_id=receiver_message.id,
                process_instance_id=receiver_message.process_instance_id,
            )
            return receiver_message
        except ApiError as exception:
            if not instrumentation.finished:
                instrumentation.finish(
                    "api_error",
                    message_instance_id=message_instance.id if message_instance is not None else None,
                    error_code=exception.error_code,
                )
            raise
        except Exception as exception:
            if not instrumentation.finished:
                instrumentation.finish(
                    "error",
                    message_instance_id=message_instance.id if message_instance is not None else None,
                    error_code=exception.__class__.__name__,
                )
            raise

    @classmethod
    def _cancel_non_matching_start_events(
        cls, runtime_receive: ProcessInstanceRuntime, message_triggerable_process_model: MessageTriggerableProcessModel
    ) -> None:
        """Cancel any start event that does not match the start event that triggered this.

        After that SpiffWorkflow and the WorkflowExecutionService can figure it out.
        """
        start_tasks = runtime_receive.bpmn_process_instance.get_tasks(spec_class=StartEventMixin)
        for start_task in start_tasks:
            if not isinstance(start_task.task_spec.event_definition, MessageEventDefinition):
                start_task.cancel()
            elif start_task.task_spec.event_definition.name != message_triggerable_process_model.message_name:
                start_task.cancel()

    @staticmethod
    def get_process_instance_for_message_instance(
        message_instance_receive: MessageInstanceModel,
    ) -> ProcessInstanceModel:
        receiving_process_instance: ProcessInstanceModel | None = ProcessInstanceModel.query.filter_by(
            id=message_instance_receive.process_instance_id
        ).first()
        if receiving_process_instance is None:
            raise MessageServiceError(
                (
                    (
                        "Process instance cannot be found for queued message:"
                        f" {message_instance_receive.id}. Tried with id"
                        f" {message_instance_receive.process_instance_id}"
                    ),
                )
            )
        return receiving_process_instance
