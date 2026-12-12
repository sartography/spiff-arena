import json
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock
from unittest.mock import patch

import pytest
from flask import Flask
from SpiffWorkflow.dmn.engine.standards import StandardsDecision  # type: ignore

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.models.file import File
from spiffworkflow_backend.models.process_model import ProcessModelInfo
from spiffworkflow_backend.services.model_sources import ModelSource
from spiffworkflow_backend.services.spec_file_service import SpecFileService
from spiffworkflow_backend.services.workflow_spec_service import WorkflowSpecService

SIMPLE_BPMN = (
    b'<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="test">'
    b'<process id="main" isExecutable="true"><startEvent id="start"/>'
    b'<sequenceFlow id="flow" sourceRef="start" targetRef="end"/><endEvent id="end"/>'
    b"</process></definitions>"
)


@pytest.mark.parametrize("repository", [True, False], ids=["repository", "supplied-files"])
@pytest.mark.parametrize(
    ("xml", "process_id", "error_code"),
    [
        (SIMPLE_BPMN, "main", None),
        (b"<invalid", "main", "invalid_xml"),
        (SIMPLE_BPMN, None, "no_primary_bpmn_error"),
        (SIMPLE_BPMN, "missing", "process_instance_validation_error"),
    ],
)
def test_source_paths_share_compilation_and_validation(
    repository: bool, xml: bytes, process_id: str | None, error_code: str | None
) -> None:
    model = ProcessModelInfo(id="example", display_name="Example", description="", primary_process_id=process_id)
    file = File(content_type="text/xml", name="model.bpmn", type="bpmn", last_modified=datetime.now(), size=len(xml))
    contents = {
        "example/process_model.json": json.dumps({"primary_process_id": process_id}).encode(),
        "example/model.bpmn": xml,
    }
    files = Mock(spec=["paths", "read"])
    files.paths.return_value = contents.keys()
    files.read.side_effect = contents.__getitem__

    def compile_spec() -> tuple:
        if repository:
            return WorkflowSpecService.get_spec([file], model)
        return ModelSource(files=files).specs(model.id)

    with (
        patch.object(SpecFileService, "get_data", return_value=xml),
        patch.object(WorkflowSpecService, "update_spiff_parser_with_all_process_dependency_files") as dependencies,
    ):
        if error_code is None:
            spec, subprocesses = compile_spec()
            assert spec.name == "main"
            assert subprocesses == {}
        else:
            with pytest.raises(ApiError) as raised:
                compile_spec()
            assert raised.value.error_code == error_code
            if error_code == "invalid_xml":
                assert raised.value.file_name == ("model.bpmn" if repository else "example/model.bpmn")
        if repository and error_code not in ("invalid_xml", "no_primary_bpmn_error"):
            dependencies.assert_called_once()
        else:
            dependencies.assert_not_called()


def test_missing_called_process_never_uses_repository_for_supplied_files() -> None:
    xml = SIMPLE_BPMN.replace(b'<endEvent id="end"/>', b'<callActivity id="end" calledElement="other"/>')
    with patch.object(WorkflowSpecService, "bpmn_file_full_path_from_bpmn_process_identifier") as repository_lookup:
        with pytest.raises(ApiError) as raised:
            WorkflowSpecService.get_spec_from_files([("example/model.bpmn", "bpmn", xml)], "example", "main")
        assert raised.value.error_code == "process_instance_validation_error"
        repository_lookup.assert_not_called()


def test_standards_approval_is_scoped_to_model_task_and_revision(tmp_path: Path) -> None:
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="model" name="Policy" namespace="urn:policy">'
        '<!-- reviewed --> <decision id="score" name="Score"><decisionTable id="table">'
        '<input id="input"><inputExpression typeRef="number"><text>rating</text></inputExpression></input>'
        '<output id="output" name="score" typeRef="number"/><rule id="rule"><inputEntry id="any"><text>-</text></inputEntry>'
        '<outputEntry id="points"><text>2</text></outputEntry></rule></decisionTable></decision></definitions>\n'
    )
    task = (
        '<businessRuleTask id="{}"><extensionElements><spiff:calledDecisionId>score</spiff:calledDecisionId>'
        "</extensionElements></businessRuleTask>"
    )
    bpmn = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:spiff="http://spiffworkflow.org/bpmn/schema/1.0/core"'
        ' targetNamespace="test"><process id="main" isExecutable="true"><startEvent id="start"/>'
        + task.format("reviewed")
        + task.format("existing")
        + '<endEvent id="end"/><sequenceFlow id="a" sourceRef="start" targetRef="reviewed"/>'
        '<sequenceFlow id="b" sourceRef="reviewed" targetRef="existing"/>'
        '<sequenceFlow id="c" sourceRef="existing" targetRef="end"/></process></definitions>'
    ).encode()
    approval = {
        "process": "main",
        "task": "reviewed",
        "decision": "score",
        "xml": xml,
        "sha256": sha256(xml.encode()).hexdigest(),
        "output_path": ["score"],
    }
    path = tmp_path / "approvals.json"
    path.write_text(json.dumps({"finance": [approval]}))
    app = Flask(__name__)
    app.config["SPIFFWORKFLOW_BACKEND_DMN_APPROVALS_PATH"] = str(path)

    def compile_model(model_id: str, dmn: str) -> dict:
        inputs = [("policy.bpmn", "bpmn", bpmn), ("policy.dmn", "dmn", dmn.encode())]
        spec, _ = WorkflowSpecService.get_spec_from_files(inputs, model_id, "main")
        return spec.task_specs  # type: ignore[no-any-return]

    with app.app_context():
        specs = compile_model("finance", xml)
        engine = specs["reviewed"].dmnEngine
        assert isinstance(engine, StandardsDecision)
        assert engine.definition.source.xml == xml
        assert engine.output_path == ("score",)
        assert not isinstance(specs["existing"].dmnEngine, StandardsDecision)
        assert not isinstance(compile_model("another-model", xml)["reviewed"].dmnEngine, StandardsDecision)
        with pytest.raises((ValueError, ApiError), match="approved revision"):
            compile_model("finance", xml.replace(">2<", ">3<"))
