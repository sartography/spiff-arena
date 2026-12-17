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
from spiffworkflow_backend.services.dmn import PYTHON_HIT_POLICIES
from spiffworkflow_backend.services.dmn import BusinessRuleTask
from spiffworkflow_backend.services.dmn import DecisionValidationError
from spiffworkflow_backend.services.dmn import decision_cancelled
from spiffworkflow_backend.services.dmn import decision_location
from spiffworkflow_backend.specs.start_event import StartEvent

# A DMN file runs on the FEEL engine, in FEEL or B-FEEL, when its definitions element declares one of these
# values: a DMN FEEL URI, the B-FEEL URI, or the bare name FEEL as Camunda writes it. A file that declares python,
# or has no declaration, keeps the Python engine, which evaluates its cells as Python. The DMN standard treats an
# undeclared file as FEEL, but existing Arena models rely on Python, so only an explicit declaration opts in. Any
# other value is an error, so a near miss such as a FEEL URI without its trailing slash never runs as Python.
FEEL_EXPRESSION_LANGUAGES = {
    *(f"https://www.omg.org/spec/DMN/{date}/FEEL/" for date in ("20191111", "20211108", "20230324", "20240513")),
    BFEEL_URI,
    "FEEL",
    "feel",
}
# An explicit choice of the Python engine, in any case as SpiffWorkflow accepts it, the same as leaving the attribute out.
PYTHON_EXPRESSION_LANGUAGE = "python"


def declares_feel_language(model: Any) -> bool:
    language = model.node.get("expressionLanguage")
    if language is None or language.lower() == PYTHON_EXPRESSION_LANGUAGE:
        return False
    if language in FEEL_EXPRESSION_LANGUAGES:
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


class FeelAdHocParser(AdHocParser):  # type: ignore
    def add_tasks(self) -> None:
        super().add_tasks()
        # SpiffWorkflow's ad hoc scan checks only PARSER_CLASSES, so it skips businessRuleTasks without an incoming
        # flow. Add back the ones that run on the FEEL engine; Python ones are still skipped.
        for node in self.xpath("./bpmn:businessRuleTask[not(bpmn:incoming)]"):
            if self.parser.feel_model(BusinessRuleTaskParser.get_decision_ref(node)) is not None:
                self.parse_node(node)


class ArenaBusinessRuleTaskParser(BusinessRuleTaskParser):  # type: ignore
    def create_task(self) -> Any:
        # The upstream parser instantiates its own task class directly.
        extensions = self.parse_extensions()
        return self.spec_class(
            self.spec,
            self.bpmn_id,
            dmnEngine=self.process_parser.parser.get_engine(self.get_decision_ref(self.node), self.node),
            prescript=extensions.get("preScript"),
            postscript=extensions.get("postScript"),
            **self.bpmn_attributes,
        )


class MyCustomParser(SpiffBpmnParser):  # type: ignore
    """A BPMN and DMN parser that can also parse spiffworkflow-backend specific extensions."""

    OVERRIDE_PARSER_CLASSES = SpiffBpmnParser.OVERRIDE_PARSER_CLASSES.copy()
    OVERRIDE_PARSER_CLASSES[full_tag("businessRuleTask")] = (ArenaBusinessRuleTaskParser, BusinessRuleTask)
    OVERRIDE_PARSER_CLASSES.update({full_tag("serviceTask"): (ServiceTaskParser, CustomServiceTask)})

    StartEvent.register_parser_class(OVERRIDE_PARSER_CLASSES)
    AD_HOC_PARSER_CLASS = FeelAdHocParser

    DATA_STORE_CLASSES: dict[str, Any] = {}

    register_data_store_classes(DATA_STORE_CLASSES)

    def add_dmn_str(self, dmn_str: str | bytes, filename: str | None = None, *, import_namespaces: tuple[str, ...] = ()) -> Any:
        """Use the shared reader for every import, including files found while resolving dependencies."""
        if import_namespaces:
            raise ValidationException("Arena does not support cross-model DMN imports.", file_name=filename)
        try:
            return super().add_dmn_str(dmn_str, filename)
        except (ValidationException, ValueError, LookupError) as exc:
            # XML errors and model parser diagnostics may include user-supplied text.
            message = "Invalid DMN document. Check the declared DMN version and schema."
            if isinstance(exc, ValidationException) and exc.args[0] == "DMN must not request an external resource":
                message = "A DMN file cannot import other models yet or request external resources."
            raise DecisionValidationError(message, file_name=filename) from None

    def feel_model(self, decision_ref: str | None) -> Any | None:
        """Return the DMN model that decision_ref names, if that model declares FEEL or B-FEEL."""
        try:
            model = self.get_dmn_model(decision_ref)
        except ValidationException:
            # Not found, or found in several files. The Python engine's lookup then reports the error, or for duplicate
            # decisions uses the last file added, which must not be a FEEL file evaluated as Python.
            key = (decision_ref or "").rpartition("#")[2]
            if any(
                (key in model.decisions or key in model.services) and declares_feel_language(model)
                for model in self._dmn_models.values()
            ):
                raise
            return None
        return model if declares_feel_language(model) else None

    def get_engine(self, decision_ref: str, node: etree._Element) -> Any:
        model = self.feel_model(decision_ref)
        if model is None:
            try:
                engine = super().get_engine(decision_ref, node)
            except ValidationException as exc:
                if not isinstance(exc.__cause__, (SyntaxError, ValueError)):
                    raise
                location = decision_location(error=exc, decision_id=decision_ref.rpartition("#")[2])
                raise DecisionValidationError(f"Invalid Python decision ({location})", file_name=exc.file_name) from None
            check_python_hit_policy(engine.decision_table, node)
            # A model switched back to Python can still contain FEEL overrides.
            # Refuse those expressions before any rule runs in the wrong language.
            # Arena also supports FIRST. Set the policy list on this engine only.
            engine.hit_policies = PYTHON_HIT_POLICIES
            try:
                engine.check_support()
            except ValueError:
                raise ValidationException("Expected Python for all expressions in a Python decision table.", node=node) from None
            return engine
        decision_id = decision_ref.rpartition("#")[2]
        if model.node.find("dmn:import", model.nsmap) is not None:
            raise ValidationException("A DMN file that declares FEEL or B-FEEL cannot import other models yet", node=node)
        namespaces = {"bpmn": etree.QName(node).namespace, **SPIFFWORKFLOW_NSMAP}
        fields = node.findall("./bpmn:extensionElements/spiffworkflow:resultVariable", namespaces)
        # Only an absent field defaults to the decision ID. XPath string() on the path would
        # silently choose the first occurrence or treat a blank field as absent. Comments are
        # ignored because dependency files are parsed without removing them.
        result_variable = fields[0].xpath("string()").strip() if fields else None
        if fields and (len(fields) != 1 or fields[0].xpath("*") or not result_variable):
            raise ValidationException("Set one non-empty spiffworkflow:resultVariable on the Business Rule Task.", node=node)
        key = result_variable or decision_id
        if not FEEL_NAME.fullmatch(key) or key in FEEL_CONSTANTS:
            hint = "" if result_variable else " Set spiffworkflow:resultVariable on the task to choose another key."
            raise ValidationException(
                f"Cannot write the decision result to {key!r}: a data key starts with a letter, has only letters, digits and"
                f" underscores, is at most 64 characters, and is not true, false or null.{hint}",
                node=node,
            )
        try:
            return model.bind(decision_id, (key,), cancelled=decision_cancelled)
        except (ValidationException, ValueError) as exception:
            location = decision_location(error=exception, model=model, decision_id=decision_id)
            reason = "Unexpected FEEL token" if "Unexpected FEEL token" in str(exception) else "Invalid FEEL decision"
            raise DecisionValidationError(f"{reason} ({location})", file_name=model.filename) from None
