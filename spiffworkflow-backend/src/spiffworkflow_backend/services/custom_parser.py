from typing import Any

from lxml import etree  # type: ignore
from SpiffWorkflow.bpmn.parser.BpmnParser import full_tag  # type: ignore
from SpiffWorkflow.bpmn.parser.ProcessParser import AdHocParser  # type: ignore
from SpiffWorkflow.bpmn.parser.ValidationException import ValidationException  # type: ignore
from SpiffWorkflow.dmn.engine.feel import BFEEL_URI  # type: ignore
from SpiffWorkflow.dmn.engine.feel import CONSTANTS as FEEL_CONSTANTS
from SpiffWorkflow.dmn.engine.feel import NAME as FEEL_NAME
from SpiffWorkflow.spiff.parser.process import SpiffBpmnParser  # type: ignore
from SpiffWorkflow.spiff.parser.task_spec import SPIFFWORKFLOW_NSMAP  # type: ignore
from SpiffWorkflow.spiff.parser.task_spec import BusinessRuleTaskParser
from SpiffWorkflow.spiff.parser.task_spec import ServiceTaskParser

from spiffworkflow_backend.data_stores import register_data_store_classes
from spiffworkflow_backend.services.custom_service_task import CustomServiceTask
from spiffworkflow_backend.specs.start_event import StartEvent

# A DMN file runs on the standards engine, in FEEL or B-FEEL, when its definitions element declares one of these
# values: a DMN FEEL URI, the B-FEEL URI, or the bare name FEEL as Camunda writes it. A file that declares python,
# or has no declaration, keeps the legacy engine, which evaluates its cells as Python. The DMN standard treats an
# undeclared file as FEEL, but existing Arena models rely on Python, so only an explicit declaration opts in. Any
# other value is an error, so a near miss such as a FEEL URI without its trailing slash never runs as Python.
STANDARDS_EXPRESSION_LANGUAGES = {
    *(f"https://www.omg.org/spec/DMN/{date}/FEEL/" for date in ("20191111", "20211108", "20230324", "20240513")),
    BFEEL_URI,
    "FEEL",
    "feel",
}
# An explicit choice of the legacy engine, the same as leaving the attribute out.
LEGACY_EXPRESSION_LANGUAGE = "python"


def declares_standards_language(model: Any) -> bool:
    language = model.node.get("expressionLanguage")
    if language is None or language == LEGACY_EXPRESSION_LANGUAGE:
        return False
    if language in STANDARDS_EXPRESSION_LANGUAGES:
        return True
    if language.lower() == "b-feel":
        # B-FEEL has only its DMN 1.6 URI.
        raise ValidationException(
            f'expressionLanguage "{language}" is not a URI. Use {BFEEL_URI} to run this file with B-FEEL.',
            file_name=model.filename,
        )
    raise ValidationException(
        f'Unsupported expressionLanguage "{language}". Use FEEL, a DMN FEEL URI such as'
        f" https://www.omg.org/spec/DMN/20191111/FEEL/, or {BFEEL_URI}. Use python, or remove the attribute, to"
        " evaluate the file as Python.",
        file_name=model.filename,
    )


# The Python engine returns the first matching rule for every hit policy except COLLECT, which it returns as lists
# without aggregating them. That is what UNIQUE and FIRST mean, apart from UNIQUE not checking for a second match.
# Other policies would quietly give a different answer than they promise, so a Python table cannot use them.
PYTHON_HIT_POLICIES = ("UNIQUE", "FIRST", "COLLECT")


def check_python_hit_policy(table: Any, node: etree._Element) -> None:
    if table.hit_policy in PYTHON_HIT_POLICIES and not table.aggregation:
        return
    policy = " ".join(filter(None, (table.hit_policy, table.aggregation)))
    raise ValidationException(
        f"Decision {table.decision_id!r} uses the {policy} hit policy, which Python DMN tables do not support. Use"
        " UNIQUE, FIRST or COLLECT without an aggregation, or declare FEEL on the file's definitions element to use"
        " the FEEL engine, which supports every hit policy.",
        node=node,
    )


class StandardsAdHocParser(AdHocParser):  # type: ignore
    def add_tasks(self) -> None:
        super().add_tasks()
        # SpiffWorkflow's ad hoc scan checks only PARSER_CLASSES, so it skips businessRuleTasks without an incoming
        # flow. Add back the ones that run on the standards engine; legacy ones are still skipped.
        for node in self.xpath("./bpmn:businessRuleTask[not(bpmn:incoming)]"):
            if self.parser.standards_model(BusinessRuleTaskParser.get_decision_ref(node)) is not None:
                self.parse_node(node)


class MyCustomParser(SpiffBpmnParser):  # type: ignore
    """A BPMN and DMN parser that can also parse spiffworkflow-backend specific extensions."""

    OVERRIDE_PARSER_CLASSES = SpiffBpmnParser.OVERRIDE_PARSER_CLASSES
    OVERRIDE_PARSER_CLASSES.update({full_tag("serviceTask"): (ServiceTaskParser, CustomServiceTask)})

    StartEvent.register_parser_class(OVERRIDE_PARSER_CLASSES)
    AD_HOC_PARSER_CLASS = StandardsAdHocParser

    DATA_STORE_CLASSES: dict[str, Any] = {}

    register_data_store_classes(DATA_STORE_CLASSES)

    def standards_model(self, decision_ref: str | None) -> Any | None:
        """Return the DMN model that decision_ref names, if that model declares a standards expression language."""
        try:
            model = self.get_dmn_model(decision_ref)
        except ValidationException:
            # Not found, or found in several files. The legacy lookup then reports the error, or for duplicate
            # decisions uses the last file added, which must not be a standards file evaluated as Python.
            key = (decision_ref or "").rpartition("#")[2]
            if any(
                (key in model.decisions or key in model.services) and declares_standards_language(model)
                for model in self._dmn_models.values()
            ):
                raise
            return None
        return model if declares_standards_language(model) else None

    def get_engine(self, decision_ref: str, node: etree._Element) -> Any:
        model = self.standards_model(decision_ref)
        if model is None:
            engine = super().get_engine(decision_ref, node)
            check_python_hit_policy(engine.decision_table, node)
            return engine
        decision_id = decision_ref.rpartition("#")[2]
        if model.node.find("dmn:import", model.nsmap) is not None:
            raise ValidationException("A DMN file that declares FEEL or B-FEEL cannot import other models yet", node=node)
        namespaces = {"bpmn": etree.QName(node).namespace, **SPIFFWORKFLOW_NSMAP}
        result_variable = node.xpath(
            "string(./bpmn:extensionElements/spiffworkflow:resultVariable)", namespaces=namespaces
        ).strip()
        key = result_variable or decision_id
        if not FEEL_NAME.fullmatch(key) or key in FEEL_CONSTANTS:
            hint = "" if result_variable else " Set spiffworkflow:resultVariable on the task to choose another key."
            raise ValidationException(
                f"Cannot write the decision result to {key!r}: a data key starts with a letter and has only letters, digits"
                f" and underscores, up to 64 characters.{hint}",
                node=node,
            )
        try:
            return model.bind(decision_id, (key,))
        except ValueError as exception:
            raise ValidationException(str(exception), node=node) from exception
