"""API Error functionality."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import sentry_sdk
from connexion.lifecycle import ConnexionRequest
from connexion.problem import problem
from flask import Flask
from flask import current_app
from flask import g
from lxml.etree import XMLSyntaxError  # type: ignore
from sentry_sdk import capture_exception
from sentry_sdk import set_tag
from SpiffWorkflow.bpmn.exceptions import WorkflowTaskException  # type: ignore
from SpiffWorkflow.exceptions import SpiffWorkflowException  # type: ignore
from SpiffWorkflow.exceptions import WorkflowException
from SpiffWorkflow.specs.base import TaskSpec  # type: ignore
from SpiffWorkflow.task import Task  # type: ignore
from starlette.responses import Response as ConnexionResponse
from werkzeug.exceptions import MethodNotAllowed

from spiffworkflow_backend.exceptions.error import NotAuthorizedError
from spiffworkflow_backend.exceptions.error import TokenInvalidError
from spiffworkflow_backend.exceptions.error import TokenNotProvidedError
from spiffworkflow_backend.exceptions.error import UserNotLoggedInError
from spiffworkflow_backend.models.task import TaskModel
from spiffworkflow_backend.services.dmn import decision_location
from spiffworkflow_backend.services.dmn import decision_message
from spiffworkflow_backend.services.task_service import TaskModelError
from spiffworkflow_backend.services.task_service import TaskService


@dataclass
class ApiError(Exception):
    """ApiError Class to help handle exceptions."""

    error_code: str
    message: str
    error_line: str | None = None
    error_type: str | None = None
    file_name: str | None = None
    line_number: int | None = None
    offset: int | None = None
    sentry_link: str | None = None
    status_code: int | None = 400
    tag: str | None = None
    task_data: dict | str | None = None
    task_id: str | None = None
    task_name: str | None = None
    task_trace: list | None = None

    # these are useful if the error response cannot be json but has to be something else
    # such as returning content type 'text/event-stream' for the interstitial page
    response_headers: dict | None = None
    response_message: str | None = None

    def __str__(self) -> str:
        """Instructions to print instance as a string."""
        msg = "ApiError: % s. " % self.message  # noqa: UP031
        if self.task_name:
            msg += f"Error in task '{self.task_name}' ({self.task_id}). "
        if self.line_number:
            msg += f"Error is on line {self.line_number}. "
        if self.file_name:
            msg += f"In file {self.file_name}. "
        return msg

    def to_dict(self) -> dict:
        return self.serialized()

    def serialized(self) -> dict[str, Any]:
        initial_dict = self.__dict__
        return_dict = {}
        for key, value in initial_dict.items():
            if value is not None and value != "":
                return_dict[key] = value
        return return_dict

    @classmethod
    def from_task(
        cls,
        error_code: str,
        message: str,
        task: Task,
        status_code: int = 400,
        line_number: int | None = None,
        offset: int | None = None,
        error_type: str | None = None,
        error_line: str | None = None,
        task_trace: list | None = None,
    ) -> ApiError:
        """Constructs an API Error with details pulled from the current task."""
        if hasattr(task.task_spec, "dmnEngine"):
            location = decision_location(task.task_spec.dmnEngine)
            return cls("dmn_decision_error", f"DMN decision failed ({location})", status_code=status_code)
        instance = cls(error_code, message, status_code=status_code)
        instance.task_id = task.task_spec.name
        instance.task_name = task.task_spec.description
        instance.file_name = task.workflow.spec.file
        instance.line_number = line_number
        instance.offset = offset
        instance.error_type = error_type
        instance.error_line = error_line
        if task_trace:
            instance.task_trace = task_trace
        else:
            instance.task_trace = WorkflowTaskException.get_task_trace(task)

        # spiffworkflow is doing something weird where task ends up referenced in the data in some cases.
        if "task" in task.data:
            task.data.pop("task")

        # Assure that there is nothing in the json data that can't be serialized.
        instance.task_data = ApiError.remove_unserializeable_from_dict(task.data)

        return instance

    @classmethod
    def from_task_model(
        cls,
        error_code: str,
        message: str,
        task_model: TaskModel,
        status_code: int | None = 400,
        line_number: int | None = None,
        offset: int | None = None,
        error_type: str | None = None,
        error_line: str | None = None,
        task_trace: list | None = None,
    ) -> ApiError:
        """Constructs an API Error with details pulled from the current task model."""
        instance = cls(error_code, message, status_code=status_code)
        task_definition = task_model.task_definition
        if task_definition.typename == "BusinessRuleTask":
            return cls("dmn_decision_error", "DMN decision failed", status_code=status_code)
        instance.task_id = task_definition.bpmn_identifier
        instance.task_name = task_definition.bpmn_name
        instance.line_number = line_number
        instance.offset = offset
        instance.error_type = error_type
        instance.error_line = error_line
        if task_trace:
            instance.task_trace = task_trace
        else:
            instance.task_trace = TaskModelError.get_task_trace(task_model)

        try:
            spec_reference_filename = TaskService.get_spec_filename_from_bpmn_process(task_model.bpmn_process)
            instance.file_name = spec_reference_filename
        except Exception as exception:
            current_app.logger.error(exception)

        # Assure that there is nothing in the json data that can't be serialized.
        instance.task_data = ApiError.remove_unserializeable_from_dict(task_model.get_data())

        return instance

    @staticmethod
    def remove_unserializeable_from_dict(my_dict: dict) -> dict:
        """Removes unserializeable from dict."""
        keys_to_delete = []
        for key, value in my_dict.items():
            if not ApiError.is_jsonable(value):
                keys_to_delete.append(key)
        for key in keys_to_delete:
            del my_dict[key]
        return my_dict

    @staticmethod
    def is_jsonable(x: Any) -> bool:
        """Attempts a json.dump on given input and returns false if it cannot."""
        try:
            json.dumps(x)
            return True
        except (TypeError, OverflowError, ValueError):
            return False

    @classmethod
    def from_task_spec(
        cls,
        code: str,
        message: str,
        task_spec: TaskSpec,
        status_code: int = 400,
    ) -> ApiError:
        """Constructs an API Error with details pulled from the current task."""
        instance = cls(code, message, status_code=status_code)
        instance.task_id = task_spec.name or ""
        instance.task_name = task_spec.description or ""
        if hasattr(task_spec, "_wf_spec") and task_spec._wf_spec:
            instance.file_name = task_spec._wf_spec.file
        return instance

    @classmethod
    def from_workflow_exception(
        cls,
        error_code: str,
        message: str,
        exp: SpiffWorkflowException,
    ) -> ApiError:
        """Deals with workflow exceptions.

        We catch a lot of workflow exception errors,
        so consolidating the error_code, and doing the best things
        we can with the data we have.
        """
        if diagnostic := decision_message(exp):
            return cls("dmn_decision_error", diagnostic)
        if isinstance(exp, WorkflowTaskException):
            # Note that WorkflowDataExceptions are also WorkflowTaskExceptions
            return ApiError.from_task(
                error_code,
                message + ". " + str(exp),
                exp.task,
                line_number=exp.line_number,
                offset=exp.offset,
                error_type=exp.error_type,
                error_line=exp.error_line,
                task_trace=exp.task_trace,
            )
        elif isinstance(exp, TaskModelError):
            # Note that WorkflowDataExceptions are also WorkflowTaskExceptions
            return ApiError.from_task_model(
                error_code,
                message + ". " + str(exp),
                exp.task_model,
                line_number=exp.line_number,
                offset=exp.offset,
                error_type=exp.error_type,
                error_line=exp.error_line,
                task_trace=exp.task_trace,
            )
        elif isinstance(exp, WorkflowException) and exp.task_spec:
            msg = message + ". " + str(exp)
            return ApiError.from_task_spec(error_code, msg, exp.task_spec)
        else:
            return ApiError("workflow_error", str(exp))

    @classmethod
    def from_invalid_xml(cls, file_name: str, exception: XMLSyntaxError) -> ApiError:
        return cls(
            error_code="invalid_xml",
            message=f"'{file_name}' is not a valid XML file. {exception}",
            file_name=file_name,
            status_code=400,
        )


def set_user_sentry_context() -> None:
    try:
        username = g.user.username
    except Exception:
        username = "Unknown"
    # This is for sentry logging into Slack
    sentry_sdk.set_context("User", {"user": username})
    set_tag("username", username)


def should_notify_sentry(exception: Exception) -> bool:
    """Determine if we should notify sentry.

    We want to capture_exception to log the exception to sentry, but we don't want to log:
      1. ApiErrors that we expect to happen and that don't indicate bugs
      2. NotAuthorizedError. we usually call check-permissions before calling an API to
         make sure we'll have access, but there are some cases
         where it's more convenient to just make the call from the frontend and handle the 403 appropriately.
    """
    if decision_message(exception):
        return False
    if isinstance(exception, ApiError) and exception.error_code in {
        "invalid_token",
        "invalid_xml",
        # The process instance doesn't exist or the user doesn't have access to it.
        "process_instance_cannot_be_found",
        "process_instance_has_error_tasks",
        "process_instance_validation_error",
        "process_model_file_invalid",
        "invalid_login",
        "missing_token",
        # A late or repeated connector callback for a task that already moved on.
        "callback_not_found",
        "not_waiting_for_callback",
    }:
        return False
    # A rejection caused by lock contention is not a caller error.
    if isinstance(exception, ApiError) and exception.error_code == "message_not_accepted" and exception.__cause__ is None:
        return False
    if isinstance(exception, NotAuthorizedError):
        return False

    # like a 404, 405 Method Not Allowed: The method is not allowed for the requested URL
    # it doesn't seem to work to exclude this here. i guess it happens before it gets to our app?
    # excluded via before_send in configure_sentry
    if isinstance(exception, MethodNotAllowed):
        return False

    return True


def handle_exception(app: Flask, request: ConnexionRequest, exception: Exception) -> ConnexionResponse:
    """Handles unexpected exceptions."""
    with app.app_context():
        set_user_sentry_context()

        sentry_link = None
        if not isinstance(exception, ApiError) and (diagnostic := decision_message(exception)):
            exception = ApiError("dmn_decision_error", diagnostic)
        if should_notify_sentry(exception):
            id = capture_exception(exception)

            organization_slug = current_app.config.get("SPIFFWORKFLOW_BACKEND_SENTRY_ORGANIZATION_SLUG")
            project_slug = current_app.config.get("SPIFFWORKFLOW_BACKEND_SENTRY_PROJECT_SLUG")
            if organization_slug and project_slug:
                sentry_link = f"https://sentry.io/{organization_slug}/{project_slug}/events/{id}"

            error_code_message = f" with error code {exception.error_code}" if isinstance(exception, ApiError) else ""
            current_app.logger.info(f"Captured exception in Sentry{error_code_message}: {sentry_link or id}")
        else:
            # Sentry's logging integration sends error logs to Sentry, so log these expected errors as warnings.
            current_app.logger.warning(f"Not sending to Sentry: {str(exception).rstrip()}")

        error_code = exception.error_code if hasattr(exception, "error_code") else "internal_server_error"
        status_code = 500
        if isinstance(exception, NotAuthorizedError | TokenNotProvidedError | TokenInvalidError):
            error_code = "not_authorized"
            status_code = 403
        if isinstance(exception, UserNotLoggedInError):
            error_code = "not_authenticated"
            status_code = 401

        # set api_exception like this to avoid confusing mypy
        # about what type the object is
        api_exception = None
        if isinstance(exception, ApiError):
            api_exception = exception
        elif isinstance(exception, SpiffWorkflowException):
            api_exception = ApiError.from_workflow_exception(
                "unexpected_workflow_exception", "Unexpected Workflow Error", exception
            )
        else:
            api_exception = ApiError(
                error_code=error_code,
                message=f"{exception.__class__.__name__}: {str(exception)}",
                sentry_link=sentry_link,
                status_code=status_code,
            )

        if api_exception.response_message is not None:
            return ConnexionResponse(
                content=api_exception.response_message,
                status_code=api_exception.status_code or 500,
                headers=api_exception.response_headers,
            )

        serialized_error = api_exception.serialized()
        status = int(serialized_error.pop("status_code", 500))
        title = str(serialized_error.get("error_code", "internal_server_error"))
        detail = str(serialized_error.get("message", str(exception)))
        headers = api_exception.response_headers

        return problem(  # type: ignore[no-any-return]
            status=status,
            title=title,
            detail=detail,
            headers=headers,
            ext=serialized_error,
        )
