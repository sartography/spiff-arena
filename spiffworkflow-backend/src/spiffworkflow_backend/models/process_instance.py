from __future__ import annotations

from dataclasses import asdict
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from flask import current_app
from flask import has_app_context
from flask_sqlalchemy.query import Query
from sqlalchemy import ForeignKey
from sqlalchemy import desc
from sqlalchemy.orm import relationship
from sqlalchemy.orm import validates

from spiffworkflow_backend.helpers.spiff_enum import SpiffEnum
from spiffworkflow_backend.models.bpmn_process import BpmnProcessModel
from spiffworkflow_backend.models.bpmn_process_definition import BpmnProcessDefinitionModel
from spiffworkflow_backend.models.db import SpiffworkflowBaseDBModel
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.future_task import FutureTaskModel
from spiffworkflow_backend.models.task import TaskModel
from spiffworkflow_backend.models.user import UserModel

HIDE_NUMERIC_IDS_CONFIG_KEY = "SPIFFWORKFLOW_BACKEND_HIDE_NUMERIC_PROCESS_INSTANCE_IDS"
# warn once per process instance per process, not on every request that shows it
_ids_warned_missing_guid: set[int] = set()


class ProcessInstanceNotFoundError(Exception):
    pass


class ProcessInstanceTaskDataCannotBeUpdatedError(Exception):
    pass


class ProcessInstanceCannotBeDeletedError(Exception):
    pass


class ProcessInstanceCannotBeRunError(Exception):
    pass


class ProcessInstanceStatus(SpiffEnum):
    complete = "complete"
    error = "error"
    not_started = "not_started"
    running = "running"
    suspended = "suspended"
    terminated = "terminated"
    user_input_required = "user_input_required"
    waiting = "waiting"


class ProcessInstanceModel(SpiffworkflowBaseDBModel):
    __tablename__ = "process_instance"
    __allow_unmapped__ = True
    id: int = db.Column(db.Integer, primary_key=True)
    # public, unguessable id (uuid4) for the API, used when
    # SPIFFWORKFLOW_BACKEND_HIDE_NUMERIC_PROCESS_INSTANCE_IDS is on. rows that predate the column, and rows
    # written by older app versions, have NULL until bin/backfill_process_instance_guids.py runs.
    # TEXT on postgres on purpose: a length limit there costs the same and buys nothing.
    guid: str | None = db.Column(
        db.String(36).with_variant(db.Text(), "postgresql"),
        nullable=True,
        unique=True,
        index=True,
        default=lambda: str(uuid4()),
    )
    process_model_identifier: str = db.Column(db.String(255), nullable=False, index=True)
    process_model_display_name: str = db.Column(db.String(255), nullable=False, index=True)
    summary: str | None = db.Column(db.String(255), nullable=True, index=True)
    process_initiator_id: int = db.Column(ForeignKey(UserModel.id), nullable=False, index=True)  # type: ignore
    bpmn_process_definition_id: int | None = db.Column(
        ForeignKey(BpmnProcessDefinitionModel.id),  # type: ignore
        nullable=True,
        index=True,
    )
    bpmn_process_id: int | None = db.Column(ForeignKey(BpmnProcessModel.id), nullable=True, index=True)  # type: ignore

    spiff_serializer_version = db.Column(db.String(50), nullable=True)

    process_initiator = relationship("UserModel")
    bpmn_process_definition = relationship(BpmnProcessDefinitionModel)

    active_human_tasks = relationship(
        "HumanTaskModel",
        primaryjoin="and_(HumanTaskModel.process_instance_id==ProcessInstanceModel.id, HumanTaskModel.completed == False)",
    )  # type: ignore

    bpmn_process = relationship(BpmnProcessModel, cascade="delete")
    tasks = relationship("TaskModel", cascade="delete")
    task_draft_data = relationship("TaskDraftDataModel", cascade="delete")  # type: ignore
    process_instance_events = relationship("ProcessInstanceEventModel", cascade="delete")  # type: ignore
    process_instance_file_data = relationship("ProcessInstanceFileDataModel", cascade="delete")  # type: ignore
    human_tasks = relationship(
        "HumanTaskModel",
        cascade="delete",
        overlaps="active_human_tasks",
    )  # type: ignore
    message_instances = relationship("MessageInstanceModel", cascade="delete")  # type: ignore
    task_instructions_for_end_user = relationship("TaskInstructionsForEndUserModel", cascade="delete")  # type: ignore
    process_metadata = relationship(
        "ProcessInstanceMetadataModel",
        cascade="delete",
    )  # type: ignore
    process_instance_queue = relationship(
        "ProcessInstanceQueueModel",
        cascade="delete",
    )  # type: ignore

    start_in_seconds: int | None = db.Column(db.Integer, index=True)
    end_in_seconds: int | None = db.Column(db.Integer, index=True)
    task_updated_at_in_seconds: int = db.Column(db.Integer, nullable=True)
    status: str = db.Column(db.String(50), index=True)

    updated_at_in_seconds: int = db.Column(db.Integer)
    created_at_in_seconds: int = db.Column(db.Integer)

    bpmn_version_control_type: str | None = db.Column(db.String(50))
    # this could also be a blank string for older instances since we were putting blank strings in here as well
    bpmn_version_control_identifier: str | None = db.Column(db.String(255))
    last_milestone_bpmn_name: str | None = db.Column(db.String(255), index=True)
    # bpmn id of the element that set last_milestone_bpmn_name. unique only within its bpmn file.
    # null for instances that have not reached a milestone since this column was added; not backfilled.
    last_milestone_bpmn_identifier: str | None = db.Column(db.String(255))

    bpmn_xml_file_contents: str | None = None
    bpmn_xml_file_contents_retrieval_error: str | None = None
    process_model_with_diagram_identifier: str | None = None

    # full, none
    persistence_level: str = "full"

    actions: dict | None = None

    def spiffworkflow_fully_initialized(self) -> bool:
        """We have created process definitions and processes.

        Up until Dec 2023, we thought it was not possible for bpmn_process_definition_id to be populated and for
        bpmn_process_id to be null. It is still not expected in normal operation, but if something really awful
        happens while saving tasks to the database (we observed a case where the background runtime was running
        old code and thought it had a task.id column that actually didn't exist), it is possible for bpmn_process_id
        to be null. In those cases, we basically treat things as if it is a fresh instance in terms of how we
        generate the serialization to give to spiff lib.
        """
        return self.bpmn_process_definition_id is not None and self.bpmn_process_id is not None

    def future_tasks_query(self) -> Query:
        future_tasks: Query = (
            FutureTaskModel.query.filter(
                FutureTaskModel.completed == False,  # noqa: E712
            )
            .join(TaskModel, TaskModel.guid == FutureTaskModel.guid)
            .filter(TaskModel.process_instance_id == self.id)
        )
        return future_tasks

    @classmethod
    def numeric_ids_hidden(cls) -> bool:
        if not has_app_context():  # type: ignore[no-untyped-call]
            return False
        return bool(current_app.config.get(HIDE_NUMERIC_IDS_CONFIG_KEY))

    @classmethod
    def warn_missing_guid(cls, process_instance_id: int) -> None:
        if process_instance_id in _ids_warned_missing_guid:
            return
        _ids_warned_missing_guid.add(process_instance_id)
        current_app.logger.warning(
            f"{HIDE_NUMERIC_IDS_CONFIG_KEY} is on but process instance {process_instance_id} has no guid,"
            " so the API shows no id for it. Run bin/backfill_process_instance_guids.py."
        )

    @property
    def external_id(self) -> int | str | None:
        """The id the API shows: the guid when SPIFFWORKFLOW_BACKEND_HIDE_NUMERIC_PROCESS_INSTANCE_IDS is on.

        None for a row with no guid yet: never fall back to the numeric id.
        """
        if not self.numeric_ids_hidden():
            return self.id
        if self.guid is None:
            self.warn_missing_guid(self.id)
        return self.guid

    def serialized(self) -> dict[str, Any]:
        """Return object data in serializeable format."""
        return {
            # the guid instead when SPIFFWORKFLOW_BACKEND_HIDE_NUMERIC_PROCESS_INSTANCE_IDS is on
            "id": self.external_id,
            "actions": self.actions,
            "bpmn_version_control_identifier": self.bpmn_version_control_identifier,
            "bpmn_version_control_type": self.bpmn_version_control_type,
            "bpmn_xml_file_contents_retrieval_error": self.bpmn_xml_file_contents_retrieval_error,
            "bpmn_xml_file_contents": self.bpmn_xml_file_contents,
            "created_at_in_seconds": self.created_at_in_seconds,
            "end_in_seconds": self.end_in_seconds,
            "last_milestone_bpmn_identifier": self.last_milestone_bpmn_identifier,
            "last_milestone_bpmn_name": self.last_milestone_bpmn_name,
            "process_initiator_id": self.process_initiator_id,
            "process_initiator_username": self.process_initiator.username,
            "process_model_display_name": self.process_model_display_name,
            "process_model_identifier": self.process_model_identifier,
            "start_in_seconds": self.start_in_seconds,
            "status": self.status,
            "summary": self.summary,
            "task_updated_at_in_seconds": self.task_updated_at_in_seconds,
            "updated_at_in_seconds": self.updated_at_in_seconds,
        }

    def serialized_with_metadata(self) -> dict[str, Any]:
        process_instance_attributes = self.serialized()
        process_instance_attributes["process_metadata"] = self.process_metadata
        process_instance_attributes["process_model_with_diagram_identifier"] = self.process_model_with_diagram_identifier
        return process_instance_attributes

    @validates("status")
    def validate_status(self, key: str, value: Any) -> Any:
        return self.validate_enum_field(key, value, ProcessInstanceStatus)

    def can_submit_task(self) -> bool:
        return not self.has_terminal_status() and self.status != "suspended"

    def allowed_to_run(self) -> bool:
        """If this process can currently move forward with things like do_engine_steps."""
        return not self.has_terminal_status() and self.status != "suspended"

    def can_receive_message(self) -> bool:
        """If this process can currently accept messages."""
        return not self.has_terminal_status() and self.status != "suspended"

    def has_terminal_status(self) -> bool:
        return self.status in self.terminal_statuses()

    def is_immediately_runnable(self) -> bool:
        return self.status in self.immediately_runnable_statuses()

    @classmethod
    def terminal_statuses(cls) -> list[str]:
        return ["complete", "error", "terminated"]

    @classmethod
    def non_terminal_statuses(cls) -> list[str]:
        terminal_status_values = cls.terminal_statuses()
        return [s for s in ProcessInstanceStatus.list() if s not in terminal_status_values]

    @classmethod
    def active_statuses(cls) -> list[str]:
        return cls.immediately_runnable_statuses() + ["user_input_required", "waiting"]

    @classmethod
    def immediately_runnable_statuses(cls) -> list[str]:
        return ["not_started", "running"]

    def get_last_completed_task(self) -> TaskModel | None:
        last_completed_task: TaskModel | None = (
            TaskModel.query.filter_by(process_instance_id=self.id, state="COMPLETED")
            .order_by(desc(TaskModel.end_in_seconds))  # type: ignore
            .first()
        )
        return last_completed_task

    def get_data(self) -> dict:
        """Returns the data of the last completed task in this process instance."""
        last_completed_task = self.get_last_completed_task()
        if last_completed_task:  # pragma: no cover
            return last_completed_task.json_data()
        else:
            return {}


@dataclass
class ProcessInstanceApi:
    id: int | str | None
    status: str
    process_model_identifier: str
    process_model_display_name: str
    updated_at_in_seconds: int

    def to_dict(self) -> dict:
        """Serializes the ProcessInstanceApi object to a dictionary."""
        return asdict(self)
