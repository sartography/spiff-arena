"""Arena's boundary between a decision and the workflow that calls it."""

from __future__ import annotations

import traceback
from contextvars import ContextVar
from typing import Any

from flask import current_app
from SpiffWorkflow.bpmn.exceptions import WorkflowTaskException  # type: ignore
from SpiffWorkflow.bpmn.parser.ValidationException import ValidationException  # type: ignore
from SpiffWorkflow.dmn.engine import feel  # type: ignore
from SpiffWorkflow.dmn.engine.feel_decisions import FeelDecision  # type: ignore
from SpiffWorkflow.dmn.parser.DMNParser import DMNParser  # type: ignore
from SpiffWorkflow.dmn.parser.xml import parse_dmn_xml  # type: ignore
from SpiffWorkflow.dmn.specs.model import Rule  # type: ignore
from SpiffWorkflow.spiff.serializer.task_spec import BusinessRuleTaskConverter  # type: ignore
from SpiffWorkflow.spiff.specs.defaults import BusinessRuleTask as SpiffBusinessRuleTask  # type: ignore

PYTHON_HIT_POLICIES = ("UNIQUE", "FIRST", "COLLECT")
_active_task = ContextVar[str | None]("dmn_task_id", default=None)


class DecisionValidationError(ValidationException):  # type: ignore
    """A validation message that can be shown without source text or a traceback."""


def decision_cancelled() -> bool:
    """Consult the running host, never a callback or flag supplied in workflow data."""
    callback = current_app.extensions.get("dmn_cancelled") if current_app else None
    task_id = _active_task.get()
    return callback is not None and task_id is not None and bool(callback(task_id))


def decision_location(
    engine: Any = None, error: BaseException | None = None, *, model: Any = None, decision_id: str | None = None
) -> str:
    """Use only model identifiers. Never parse a message or stringify a cell, expression or input."""
    definition: Any = getattr(engine, "definition", None)
    row_id = column_id = None
    outputs = None
    # SpiffWorkflow 3.2 reports cell errors as plain ValueError. Restrict lookups
    # to the original parser and evaluator frames and omit unknown coordinates.
    if error is not None:
        for frame, _ in traceback.walk_tb(error.__traceback__):
            code = frame.f_code
            if code is DMNParser._output_entry.__code__:
                model = frame.f_locals["self"]
                row_id = frame.f_locals["node"].getparent().get("id")
                column_id = frame.f_locals["column"].id
            elif code is FeelDecision.__init__.__code__:
                definition = frame.f_locals["table"]
                cell = frame.f_locals.get("cell")
                row_id = getattr(frame.f_locals.get("row"), "id", None)
                column = getattr(cell, "input", None) or getattr(cell, "output", None) or frame.f_locals.get("col")
                column_id = getattr(column, "id", None)
            elif code is FeelDecision._evaluate.__code__:
                engine = frame.f_locals["self"]
                definition = engine.definition
            elif (
                code.co_qualname == "FeelDecision._evaluate.<locals>.output_value"
                and frame.f_globals.get("__name__") == FeelDecision.__module__
            ):
                outputs = frame.f_locals["outputs"]
                row_id = next((rid for rid, _, cells in engine.rows if cells is outputs), None)
                if len(definition.outputs) == 1:
                    column_id = definition.outputs[0].id
            elif code is feel.evaluate.__code__ and outputs is not None:
                # Match the compiled operand by identity, without evaluating it again.
                for column, (_, _, operand) in zip(definition.outputs, outputs, strict=False):
                    if operand is frame.f_locals["node"]:
                        column_id = column.id
            elif code is feel.matches.__code__ and getattr(engine, "rows", None):
                tests = frame.f_locals["tests"]
                for rid, inputs, _ in engine.rows:
                    for column, (_, compiled) in zip(definition.inputs, inputs, strict=False):
                        if compiled is tests:
                            row_id, column_id = rid, column.id
            elif code is Rule.output_as_dict.__code__:
                row_id = frame.f_locals["self"].id
                column_id = frame.f_locals["outputEntry"].output.id
    model_id = model.node.get("id") if model is not None else None
    if definition is not None:
        decision_id = definition.decision_id
        if model is None and definition.source:
            source = definition.source
            model_id = parse_dmn_xml(source.xml, source.filename).get("id")
    ids = {"model": model_id, "decision": decision_id, "row": row_id, "column": column_id}
    return ", ".join(f"{name}={value}" for name, value in ids.items() if value and not value.startswith("@"))


class DecisionError(WorkflowTaskException):  # type: ignore
    """A public diagnostic and a separate, source-free operator trace."""

    def __init__(self, task: Any, error: Exception) -> None:
        cause = (error.__context__ or error) if isinstance(task.task_spec.dmnEngine, FeelDecision) else error
        location = decision_location(task.task_spec.dmnEngine, cause)
        super().__init__(f"DMN decision failed ({location})", task=task)
        self.frames = [
            f"{frame.f_code.co_qualname} at line {line}"
            for frame, line in traceback.walk_tb(cause.__traceback__)
            if frame.f_globals.get("__name__", "").startswith("SpiffWorkflow.dmn.")
        ]


def decision_message(error: Exception) -> str | None:
    """Recover a public diagnostic even when the execution service wrapped the task failure."""
    for cause in (error, error.__cause__):
        if isinstance(cause, DecisionError | DecisionValidationError):
            return str(cause.args[0])
    task = getattr(error, "task", None)
    if task is not None and isinstance(getattr(task, "task_spec", None), SpiffBusinessRuleTask):
        return f"DMN decision failed ({decision_location(task.task_spec.dmnEngine)})"
    if getattr(error, "error_code", None) == "dmn_decision_error":
        return str(error.message)  # type: ignore[attr-defined]
    return None


class BusinessRuleTask(SpiffBusinessRuleTask):  # type: ignore
    def _run_hook(self, my_task: Any) -> bool:
        token = _active_task.set(str(my_task.id))
        try:
            return bool(super()._run_hook(my_task))
        except WorkflowTaskException as exc:
            failure = DecisionError(my_task, exc)
        finally:
            _active_task.reset(token)
        # Do not chain the raw engine error into API, worker or test-runner logs.
        raise failure


class DecisionConverter(BusinessRuleTaskConverter):  # type: ignore
    def __init__(self, target_class: Any, registry: Any, typename: str = "BusinessRuleTask") -> None:
        super().__init__(target_class, registry, typename, cancelled=decision_cancelled)

    def from_dict(self, dct: dict, *, dmn_models: dict | None = None) -> Any:
        try:
            task = super().from_dict(dct, dmn_models=dmn_models)
            if "dmn_model_ref" in dct and not isinstance(task.dmnEngine, FeelDecision):
                # Changing the saved profile and removing the output path must
                # never cause a standards expression to be evaluated as Python.
                task.dmnEngine.hit_policies = PYTHON_HIT_POLICIES
                task.dmnEngine.check_support()
            return task
        except (ValidationException, ValueError, LookupError, TypeError):
            raise ValueError("Invalid saved DMN definition, profile or output path") from None
