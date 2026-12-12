import json
from pathlib import Path
from typing import Any

from flask import current_app
from lxml import etree  # type: ignore
from spiff_arena_common.dmn import DmnApprovals
from SpiffWorkflow.bpmn.parser.BpmnParser import full_tag  # type: ignore
from SpiffWorkflow.spiff.parser.process import SpiffBpmnParser  # type: ignore
from SpiffWorkflow.spiff.parser.task_spec import ServiceTaskParser  # type: ignore

from spiffworkflow_backend.data_stores import register_data_store_classes
from spiffworkflow_backend.services.custom_service_task import CustomServiceTask
from spiffworkflow_backend.specs.start_event import StartEvent


class MyCustomParser(SpiffBpmnParser):  # type: ignore
    """A BPMN and DMN parser that can also parse spiffworkflow-backend specific extensions."""

    OVERRIDE_PARSER_CLASSES = SpiffBpmnParser.OVERRIDE_PARSER_CLASSES
    OVERRIDE_PARSER_CLASSES.update({full_tag("serviceTask"): (ServiceTaskParser, CustomServiceTask)})

    StartEvent.register_parser_class(OVERRIDE_PARSER_CLASSES)

    DATA_STORE_CLASSES: dict[str, Any] = {}

    register_data_store_classes(DATA_STORE_CLASSES)

    dmn_approvals: DmnApprovals | None = None

    def load_dmn_approvals(self, model_id: str) -> None:
        self.dmn_approvals = None
        if not current_app:
            return
        path = current_app.config.get("SPIFFWORKFLOW_BACKEND_DMN_APPROVALS_PATH")
        if path:
            approval_file = Path(path).resolve()
            model_root = current_app.config.get("SPIFFWORKFLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR")
            if model_root and approval_file.is_relative_to(Path(model_root).resolve()):
                raise ValueError("The DMN approvals file must be outside the process model directory")
            records = json.loads(approval_file.read_text(encoding="utf-8")).get(model_id, [])
            if not isinstance(records, list):
                raise ValueError(f"DMN approvals for {model_id} must be a list")
            if records:
                self.dmn_approvals = DmnApprovals(records)  # type: ignore[no-untyped-call]

    def get_engine(self, decision_ref: str, node: etree._Element) -> Any:
        if self.dmn_approvals is not None:
            scope = next(node.iterancestors(full_tag("process"), full_tag("subProcess"), full_tag("transaction")))
            key = (scope.get("id"), node.get("id"))
            binding = self.dmn_approvals.bindings.get(key)
            if binding is not None:
                model = self.get_dmn_model(decision_ref)
                if decision_ref != binding.reference or model.source.xml != binding.xml:
                    raise ValueError(f"Decision does not match the approved revision for {key[0]}/{key[1]}")
                return model.bind(
                    decision_ref.rsplit("#", 1)[-1],
                    binding.output_path,
                    result_format=binding.result_format,
                    catalog=binding.catalog,
                )
        return super().get_engine(decision_ref, node)
