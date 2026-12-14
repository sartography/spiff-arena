import json
from pathlib import Path
from typing import Any

from flask import current_app
from lxml import etree  # type: ignore
from spiff_arena_common.dmn import DmnApprovals
from SpiffWorkflow.bpmn.parser.BpmnParser import full_tag  # type: ignore
from SpiffWorkflow.bpmn.parser.ProcessParser import AdHocParser  # type: ignore
from SpiffWorkflow.bpmn.parser.ValidationException import ValidationException  # type: ignore
from SpiffWorkflow.spiff.parser.process import SpiffBpmnParser  # type: ignore
from SpiffWorkflow.spiff.parser.task_spec import ServiceTaskParser  # type: ignore

from spiffworkflow_backend.data_stores import register_data_store_classes
from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.services.custom_service_task import CustomServiceTask
from spiffworkflow_backend.specs.start_event import StartEvent


class ReviewedAdHocParser(AdHocParser):  # type: ignore
    def add_tasks(self) -> None:
        super().add_tasks()
        approvals = self.parser.dmn_approvals
        if approvals is not None:
            # SpiffWorkflow's ad hoc scan checks only PARSER_CLASSES, so it skips businessRuleTasks without an
            # incoming flow. Add back the approved ones; unapproved ones are still skipped.
            for node in self.xpath("./bpmn:businessRuleTask[not(bpmn:incoming)]"):
                if (self.bpmn_id, node.get("id")) in approvals.bindings:
                    self.parse_node(node)


class MyCustomParser(SpiffBpmnParser):  # type: ignore
    """A BPMN and DMN parser that can also parse spiffworkflow-backend specific extensions."""

    OVERRIDE_PARSER_CLASSES = SpiffBpmnParser.OVERRIDE_PARSER_CLASSES
    OVERRIDE_PARSER_CLASSES.update({full_tag("serviceTask"): (ServiceTaskParser, CustomServiceTask)})

    StartEvent.register_parser_class(OVERRIDE_PARSER_CLASSES)
    AD_HOC_PARSER_CLASS = ReviewedAdHocParser

    DATA_STORE_CLASSES: dict[str, Any] = {}

    register_data_store_classes(DATA_STORE_CLASSES)

    dmn_approvals: DmnApprovals | None = None

    def load_dmn_approvals(self, model_id: str) -> None:
        self.dmn_approvals = None
        path = current_app.config.get("SPIFFWORKFLOW_BACKEND_DMN_APPROVALS_PATH") if current_app else None
        if not path:
            return
        # Until the file is read, Arena cannot tell which models it approves, so a bad file stops every start.
        try:
            approval_file = Path(path).resolve()
            model_root = current_app.config.get("SPIFFWORKFLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR")
            if model_root and approval_file.is_relative_to(Path(model_root).resolve()):
                raise ValueError("it must be outside the process model directory")
            approvals = json.loads(approval_file.read_text(encoding="utf-8"))
            if not isinstance(approvals, dict):
                raise ValueError("it must be a JSON object keyed by process model identifier")
            records = approvals.get(model_id, [])
            if not isinstance(records, list):
                raise ValueError(f"the approvals for {model_id} must be a list")
            if records:
                # DmnApprovals calls xml.encode() before it checks the type.
                if any(isinstance(record, dict) and not isinstance(record.get("xml", ""), str) for record in records):
                    raise ValueError("an approval's xml must be a string")
                self.dmn_approvals = DmnApprovals(records)  # type: ignore[no-untyped-call]
        except (OSError, KeyError, TypeError, ValueError) as exception:
            reason = f"an approval is missing {exception}" if isinstance(exception, KeyError) else str(exception)
            raise ApiError(
                error_code="invalid_dmn_approvals",
                message=f"Cannot use the DMN approvals file {path}: {reason}",
                status_code=500,
            ) from exception

    def add_sibling_dmn_files(self, bpmn_file: str, model_directory: Path | None = None) -> None:
        directory = Path(bpmn_file).parent
        if self.dmn_approvals is None:
            self.add_dmn_files_by_glob(str(directory / "*.dmn"))
            return
        for path in directory.glob("*.dmn"):
            # Files of the started model are named by basename, as Arena passes them in. Files of other models are
            # named by their path under the process model root, so approvals do not depend on where it is mounted.
            filename = path.name if directory == model_directory else self._path_under_model_root(path)
            self.add_dmn_str(path.read_bytes(), filename=filename, import_namespaces=self.dmn_approvals.import_namespaces)

    @staticmethod
    def _path_under_model_root(path: Path) -> str:
        model_root = current_app.config.get("SPIFFWORKFLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR") if current_app else None
        if model_root:
            resolved, root = path.resolve(), Path(model_root).resolve()
            if resolved.is_relative_to(root):
                return resolved.relative_to(root).as_posix()
        return str(path)

    def get_engine(self, decision_ref: str, node: etree._Element) -> Any:
        if self.dmn_approvals is not None:
            scope = next(
                node.iterancestors(
                    full_tag("process"), full_tag("subProcess"), full_tag("transaction"), full_tag("adHocSubProcess")
                )
            )
            key = (scope.get("id"), node.get("id"))
            binding = self.dmn_approvals.bindings.get(key)
            if binding is not None:
                model = self.get_dmn_model(decision_ref)
                if decision_ref != binding.reference or model.source.xml != binding.xml:
                    raise ValidationException(f"Decision does not match the approved revision for {key[0]}/{key[1]}", node=node)
                return model.bind(
                    decision_ref.rsplit("#", 1)[-1],
                    binding.output_path,
                    result_format=binding.result_format,
                    catalog=binding.catalog,
                )
        return super().get_engine(decision_ref, node)
