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
from spiffworkflow_backend.services.process_model_test_runner_service import ProcessModelTestRunner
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


POLICY_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="model" name="Policy" namespace="urn:policy">'
    '<!-- reviewed --> <decision id="score" name="Score"><decisionTable id="table">'
    '<input id="input"><inputExpression typeRef="number"><text>rating</text></inputExpression></input>'
    '<output id="output" name="score" typeRef="number"/><rule id="rule"><inputEntry id="any"><text>-</text></inputEntry>'
    '<outputEntry id="points"><text>2</text></outputEntry></rule></decisionTable></decision></definitions>\n'
)
RULE_TASK = (
    '<businessRuleTask id="{}"><extensionElements><spiff:calledDecisionId>score</spiff:calledDecisionId>'
    "</extensionElements></businessRuleTask>"
)
POLICY_BPMN = (
    '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:spiff="http://spiffworkflow.org/bpmn/schema/1.0/core"'
    ' targetNamespace="test"><process id="main" isExecutable="true"><startEvent id="start"/>'
    + RULE_TASK.format("reviewed")
    + RULE_TASK.format("existing")
    + '<endEvent id="end"/><sequenceFlow id="a" sourceRef="start" targetRef="reviewed"/>'
    '<sequenceFlow id="b" sourceRef="reviewed" targetRef="existing"/>'
    '<sequenceFlow id="c" sourceRef="existing" targetRef="end"/></process></definitions>'
).encode()


def test_standards_approval_is_scoped_to_model_task_and_revision(tmp_path: Path) -> None:
    xml = POLICY_XML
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
        inputs = [("policy.bpmn", "bpmn", POLICY_BPMN), ("policy.dmn", "dmn", dmn.encode())]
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
        with pytest.raises(ApiError) as mismatch:
            compile_model("finance", xml.replace(">2<", ">3<"))
        assert "'Decision does not match the approved revision for main/reviewed" in mismatch.value.message

        approval["task"] = "removed"
        path.write_text(json.dumps({"finance": [approval]}))
        with pytest.raises(ApiError, match="Missing approved Business Rule Task main/removed") as missing:
            compile_model("finance", xml)
        assert missing.value.status_code == 400


@pytest.mark.parametrize(
    ("contents", "model_id", "reason"),
    [
        (None, "another-model", "No such file or directory"),
        ("{not json", "another-model", "Expecting property name"),
        ("[]", "another-model", "it must be a JSON object keyed by process model identifier"),
        (json.dumps({"finance": {}}), "finance", "the approvals for finance must be a list"),
        (json.dumps({"finance": [{"process": "main"}]}), "finance", "an approval is missing 'task'"),
        (
            json.dumps({"finance": [{"process": "main", "task": "reviewed", "decision": "score", "xml": None}]}),
            "finance",
            "an approval's xml must be a string",
        ),
    ],
    ids=["missing", "not-json", "not-an-object", "not-a-list", "incomplete", "xml-not-a-string"],
)
def test_unusable_approvals_file_stops_starts(tmp_path: Path, contents: str | None, model_id: str, reason: str) -> None:
    path = tmp_path / "approvals.json"
    if contents is not None:
        path.write_text(contents)
    app = Flask(__name__)
    app.config["SPIFFWORKFLOW_BACKEND_DMN_APPROVALS_PATH"] = str(path)
    with app.app_context(), pytest.raises(ApiError) as raised:
        WorkflowSpecService.get_spec_from_files([("model.bpmn", "bpmn", SIMPLE_BPMN)], model_id, "main")
    assert raised.value.error_code == "invalid_dmn_approvals"
    assert raised.value.status_code == 500
    assert raised.value.message.startswith(f"Cannot use the DMN approvals file {path}: ")
    assert reason in raised.value.message


def test_model_tester_executes_approved_task_and_checks_its_revision(
    app: Flask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "finance"
    model.mkdir()
    path = tmp_path / "approvals.json"
    xml = POLICY_XML.replace(">rating<", ">4<")
    bpmn = POLICY_BPMN.replace(b">score<", b">policy.dmn#score<")
    (model / "policy.bpmn").write_bytes(bpmn)
    (model / "policy.dmn").write_text(xml)
    (model / "test_policy.json").write_text(json.dumps({"score": {"expected_output_json": {"reviewed_score": 2, "score": 2}}}))
    approval = {
        "process": "main",
        "task": "reviewed",
        "decision": "policy.dmn#score",
        "xml": xml,
        "sha256": sha256(xml.encode()).hexdigest(),
        "output_path": ["reviewed_score"],
    }
    path.write_text(json.dumps({"finance": [approval]}))
    monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_APPROVALS_PATH", str(path))
    runner = ProcessModelTestRunner("finance", str(tmp_path), process_model_directory_for_test_discovery=str(model))
    runner.run()
    assert len(runner.passing_tests()) == 1, runner.failing_tests_formatted()
    (model / "policy.dmn").write_text(xml.replace(">2<", ">3<"))
    runner.run()
    assert len(runner.failing_tests()) == 1 and "approved revision" in runner.failing_tests_formatted()


def test_approved_task_in_ad_hoc_subprocess(tmp_path: Path) -> None:
    reviewed = RULE_TASK.format("reviewed").encode()
    bpmn = POLICY_BPMN.replace(reviewed, b'<adHocSubProcess id="adhoc">' + reviewed + b"</adHocSubProcess>")
    bpmn = bpmn.replace(b'targetRef="reviewed"', b'targetRef="adhoc"').replace(b'sourceRef="reviewed"', b'sourceRef="adhoc"')
    path = tmp_path / "approvals.json"
    approval = {
        "process": "adhoc",
        "task": "reviewed",
        "decision": "score",
        "xml": POLICY_XML,
        "sha256": sha256(POLICY_XML.encode()).hexdigest(),
        "output_path": ["reviewed_score"],
    }
    path.write_text(json.dumps({"finance": [approval]}))
    app = Flask(__name__)
    app.config["SPIFFWORKFLOW_BACKEND_DMN_APPROVALS_PATH"] = str(path)
    with app.app_context():
        spec, children = WorkflowSpecService.get_spec_from_files(
            [("policy.bpmn", "bpmn", bpmn), ("policy.dmn", "dmn", POLICY_XML.encode())], "finance", "main"
        )
    assert isinstance(children["adhoc"].task_specs["reviewed"].dmnEngine, StandardsDecision)
    assert not isinstance(spec.task_specs["existing"].dmnEngine, StandardsDecision)


def test_called_process_loads_its_approved_local_import(tmp_path: Path) -> None:
    parent = SIMPLE_BPMN.replace(b'<endEvent id="end"/>', b'<callActivity id="end" calledElement="rules"/>')
    model_root = tmp_path / "models"
    rules_model = model_root / "shared" / "rules"
    rules_model.mkdir(parents=True)
    child = rules_model / "calculate.bpmn"
    child.write_bytes(
        POLICY_BPMN.replace(b'id="main"', b'id="rules"').replace(RULE_TASK.format("existing").encode(), b'<task id="existing"/>')
    )
    namespace = "https://www.omg.org/spec/DMN/20191111/MODEL/"
    imported = POLICY_XML.replace("urn:policy", "urn:rates").replace('id="score"', 'id="rate"')
    rates_file = rules_model / "rates.dmn"
    rates_file.write_text(imported)
    xml = POLICY_XML.replace("<decision ", f'<import name="Rates" namespace="urn:rates" importType="{namespace}"/><decision ', 1)
    root_file = rules_model / "policy.dmn"
    root_file.write_text(xml)
    # Files of a called model are named by their path under the process model root.
    catalog = {
        ns: {"file": f"shared/rules/{file.name}", "version": "v1", "approvedSha256": sha256(file.read_bytes()).hexdigest()}
        for ns, file in [("urn:policy", root_file), ("urn:rates", rates_file)]
    }
    approval = {
        "process": "rules",
        "task": "reviewed",
        "decision": "score",
        "xml": xml,
        "sha256": sha256(xml.encode()).hexdigest(),
        "output_path": ["reviewed_score"],
        "catalog": catalog,
    }
    path = tmp_path / "approvals.json"
    path.write_text(json.dumps({"finance": [approval]}))
    app = Flask(__name__)
    app.config["SPIFFWORKFLOW_BACKEND_DMN_APPROVALS_PATH"] = str(path)
    app.config["SPIFFWORKFLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR"] = str(model_root)
    with (
        app.app_context(),
        patch.object(WorkflowSpecService, "bpmn_file_full_path_from_bpmn_process_identifier", return_value=str(child)),
    ):
        _, children = WorkflowSpecService.get_spec_from_files(
            [("parent.bpmn", "bpmn", parent)], "finance", "main", resolve_repository_dependencies=True
        )
    assert "urn:rates" in children["rules"].task_specs["reviewed"].dmnEngine.model_graph.records


def test_provider_start_uses_the_same_approval_as_a_repository_start(tmp_path: Path) -> None:
    namespace = "https://www.omg.org/spec/DMN/20191111/MODEL/"
    rates = POLICY_XML.replace("urn:policy", "urn:rates").replace('id="score"', 'id="rate"')
    xml = POLICY_XML.replace("<decision ", f'<import name="Rates" namespace="urn:rates" importType="{namespace}"/><decision ', 1)
    catalog = {
        "urn:policy": {"file": "policy.dmn", "version": "v1", "approvedSha256": sha256(xml.encode()).hexdigest()},
        "urn:rates": {"file": "shared/rates/rates.dmn", "version": "v1", "approvedSha256": sha256(rates.encode()).hexdigest()},
    }
    approval = {
        "process": "main",
        "task": "reviewed",
        "decision": "policy.dmn#score",
        "xml": xml,
        "sha256": sha256(xml.encode()).hexdigest(),
        "output_path": ["reviewed_score"],
        "catalog": catalog,
    }
    path = tmp_path / "approvals.json"
    path.write_text(json.dumps({"finance/invoices": [approval]}))
    app = Flask(__name__)
    app.config["SPIFFWORKFLOW_BACKEND_DMN_APPROVALS_PATH"] = str(path)
    bpmn = POLICY_BPMN.replace(RULE_TASK.format("existing").encode(), b'<task id="existing"/>')
    # A provider start passes every model's files by their path under the provider root.
    files = [
        ("finance/invoices/policy.bpmn", "bpmn", bpmn.replace(b">score<", b">policy.dmn#score<")),
        ("finance/invoices/policy.dmn", "dmn", xml.encode()),
        ("shared/rates/rates.dmn", "dmn", rates.encode()),
    ]
    with app.app_context():
        spec, _ = WorkflowSpecService.get_spec_from_files(files, "finance/invoices", "main")
    engine = spec.task_specs["reviewed"].dmnEngine
    assert isinstance(engine, StandardsDecision)
    assert engine.definition.source.filename == "policy.dmn"
    assert "urn:rates" in engine.model_graph.records
