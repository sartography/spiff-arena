import json
from itertools import pairwise
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from flask import Flask
from lxml import etree  # type: ignore
from SpiffWorkflow.bpmn.script_engine.python_engine import PythonScriptEngine  # type: ignore
from SpiffWorkflow.bpmn.workflow import BpmnWorkflow  # type: ignore
from SpiffWorkflow.dmn.engine.feel_decisions import FeelDecision  # type: ignore
from SpiffWorkflow.util.task import TaskState  # type: ignore

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.models.process_instance import ProcessInstanceStatus
from spiffworkflow_backend.services.custom_parser import MyCustomParser
from spiffworkflow_backend.services.process_instance_runtime import ProcessInstanceRuntime
from spiffworkflow_backend.services.process_model_test_runner_service import ProcessModelTestRunner
from spiffworkflow_backend.services.spec_file_service import SpecFileService
from spiffworkflow_backend.services.workflow_spec_service import WorkflowSpecService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec

FEEL = "https://www.omg.org/spec/DMN/20191111/FEEL/"
BFEEL = "https://www.omg.org/spec/DMN/20240513/B-FEEL/"


def policy_dmn(language: str | None = FEEL, decision_id: str = "score", namespace: str = "urn:policy", extra: str = "") -> str:
    """A decision table whose one output is named points, so Python and FEEL results land under different keys."""
    declared = f' expressionLanguage="{language}"' if language is not None else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="model" name="Policy" namespace="{namespace}"'
        f'{declared}>{extra}<decision id="{decision_id}" name="Score"><decisionTable id="table">'
        '<input id="input"><inputExpression typeRef="number"><text>4</text></inputExpression></input>'
        '<output id="output" name="points" typeRef="number"/><rule id="rule"><inputEntry id="any"><text>-</text></inputEntry>'
        '<outputEntry id="two"><text>2</text></outputEntry></rule></decisionTable></decision></definitions>\n'
    )


def rule_task(task_id: str, decision_ref: str = "score", result_variable: str | None = None) -> str:
    extra = f"<spiff:resultVariable>{result_variable}</spiff:resultVariable>" if result_variable is not None else ""
    return (
        f'<businessRuleTask id="{task_id}"><extensionElements>'
        f"<spiff:calledDecisionId>{decision_ref}</spiff:calledDecisionId>{extra}</extensionElements></businessRuleTask>"
    )


def process_bpmn(*tasks: tuple[str, str], process_id: str = "main") -> bytes:
    """A process that runs the given (id, element) tasks in order."""
    ids = ["start", *(task_id for task_id, _ in tasks), "end"]
    flows = "".join(
        f'<sequenceFlow id="flow{index}" sourceRef="{a}" targetRef="{b}"/>' for index, (a, b) in enumerate(pairwise(ids))
    )
    return (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"'
        ' xmlns:spiff="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="test">'
        f'<process id="{process_id}" isExecutable="true"><startEvent id="start"/>'
        + "".join(element for _, element in tasks)
        + f'<endEvent id="end"/>{flows}</process></definitions>'
    ).encode()


def compile_model(*files: tuple[str, str, bytes]) -> tuple[Any, Any]:
    with Flask(__name__).app_context():
        return WorkflowSpecService.get_spec_from_files(files, "finance", "main")


def run(spec: Any, subprocesses: Any) -> dict:
    workflow = BpmnWorkflow(spec, subprocess_specs=subprocesses)
    workflow.do_engine_steps()
    assert workflow.is_completed()
    return workflow.get_tasks(state=TaskState.COMPLETED, spec_name="end")[0].data  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    ("language", "feel"),
    [
        (FEEL, True),
        ("https://www.omg.org/spec/DMN/20240513/FEEL/", True),
        (BFEEL, True),
        ("FEEL", True),
        ("feel", True),
        (None, False),
        ("python", False),
        ("Python", False),
    ],
    ids=[
        "feel-uri",
        "dmn-1-6-feel-uri",
        "b-feel-uri",
        "bare-feel",
        "bare-lowercase-feel",
        "undeclared",
        "python",
        "capitalized-python",
    ],
)
def test_declared_feel_or_b_feel_file_runs_on_the_feel_engine(language: str | None, feel: bool) -> None:
    spec, subprocesses = compile_model(
        ("policy.bpmn", "bpmn", process_bpmn(("rule", rule_task("rule")))),
        ("policy.dmn", "dmn", policy_dmn(language).encode()),
    )
    engine = spec.task_specs["rule"].dmnEngine
    assert isinstance(engine, FeelDecision) == feel
    data = run(spec, subprocesses)
    # The FEEL engine writes under the decision id; the Python engine merges each output name.
    assert data == ({"score": 2} if feel else {"points": 2})


def flag_policy(language: str) -> str:
    data = '<inputData id="flagInput" name="flag"><variable name="flag" typeRef="boolean"/></inputData>'
    requirement = '<informationRequirement><requiredInput href="#flagInput"/></informationRequirement>'
    return policy_dmn(language, extra=data).replace("<decisionTable ", requirement + "<decisionTable ")


def compile_policy(xml: str, flag: bool | None = None) -> tuple[Any, Any]:
    caller = process_bpmn(
        ("seed", f'<scriptTask id="seed"><script>flag = {flag!r}</script></scriptTask>'),
        ("rule", rule_task("rule")),
    )
    return compile_model(
        ("policy.bpmn", "bpmn", caller),
        ("policy.dmn", "dmn", xml.encode()),
    )


@pytest.mark.parametrize("language", [None, "Python"])
@pytest.mark.parametrize("field", ["inputExpression", "inputEntry", "outputEntry"])
def test_python_model_rejects_local_feel_declarations(language: str | None, field: str) -> None:
    xml = policy_dmn(language).replace(f"<{field} ", f'<{field} expressionLanguage="FEEL" ')
    with pytest.raises(ApiError) as raised:
        compile_policy(xml)
    assert raised.value.error_code == "process_instance_validation_error"
    assert "Expected Python" in raised.value.message


@pytest.mark.parametrize("language", ["FEEL", BFEEL])
def test_switch_from_python_requires_rewriting_the_expression(language: str) -> None:
    python = flag_policy("Python").replace("<text>2</text>", "<text>1 if flag else 0</text>")
    assert run(*compile_policy(python, flag=True)) == {"flag": True, "points": 1}
    xml = python.replace('expressionLanguage="Python"', f'expressionLanguage="{language}"')
    with patch.object(PythonScriptEngine, "evaluate", side_effect=AssertionError("Unexpected Python expression")) as evaluate:
        with pytest.raises(ApiError) as raised:
            compile_policy(xml)
        assert raised.value.error_code == "process_instance_validation_error"
        assert "Unexpected FEEL token" in raised.value.message
        spec, subprocesses = compile_policy(xml.replace("1 if flag else 0", "if flag then 1 else 0"), flag=True)
        assert isinstance(spec.task_specs["rule"].dmnEngine, FeelDecision)
        assert run(spec, subprocesses) == {"flag": True, "score": 1}
        evaluate.assert_not_called()


@pytest.mark.parametrize(("language", "override", "expected"), [("FEEL", BFEEL, 2), (BFEEL, "FEEL", 1)])
def test_input_language_selects_the_matching_rule(language: str, override: str, expected: int) -> None:
    xml = (
        flag_policy(language)
        .replace('typeRef="number"><text>4', 'typeRef="boolean"><text>not(flag)')
        .replace("<text>-</text>", "<text>false</text>")
        .replace("<text>2</text>", "<text>1</text>")
        .replace(
            "</decisionTable>",
            '<rule id="nullRule"><inputEntry id="missing"><text>null</text></inputEntry>'
            '<outputEntry id="other"><text>2</text></outputEntry></rule></decisionTable>',
        )
    )
    edited = xml.replace("<inputExpression ", f'<inputExpression expressionLanguage="{override}" ')
    assert run(*compile_policy(xml))["score"] == expected
    assert run(*compile_policy(edited))["score"] == (2 if expected == 1 else 1)


@pytest.mark.parametrize(
    ("language", "message"),
    [
        ("B-FEEL", f'expressionLanguage "B-FEEL" is not a URI. Use {BFEEL} to run this file with B-FEEL.'),
        ("Feel", 'Unsupported expressionLanguage "Feel"'),
        (
            "https://www.omg.org/spec/DMN/20191111/FEEL",
            'Unsupported expressionLanguage "https://www.omg.org/spec/DMN/20191111/FEEL"',
        ),
        (
            "http://www.omg.org/spec/DMN/20191111/FEEL/",
            'Unsupported expressionLanguage "http://www.omg.org/spec/DMN/20191111/FEEL/"',
        ),
        ("", 'Unsupported expressionLanguage ""'),
    ],
    ids=["bare-b-feel", "unusual-feel-spelling", "feel-uri-without-trailing-slash", "feel-uri-over-http", "empty"],
)
def test_unclear_feel_declaration_is_a_validation_error(language: str, message: str) -> None:
    with pytest.raises(ApiError) as raised:
        compile_model(
            ("policy.bpmn", "bpmn", process_bpmn(("rule", rule_task("rule")))),
            ("policy.dmn", "dmn", policy_dmn(language).encode()),
        )
    assert raised.value.error_code == "process_instance_validation_error"
    assert message in raised.value.message


def test_result_variable_chooses_the_key() -> None:
    spec, subprocesses = compile_model(
        ("policy.bpmn", "bpmn", process_bpmn(("rule", rule_task("rule", result_variable="reviewed_score")))),
        ("policy.dmn", "dmn", policy_dmn().encode()),
    )
    assert run(spec, subprocesses) == {"reviewed_score": 2}


@pytest.mark.parametrize(
    ("decision_id", "result_variable", "message"),
    [
        ("Decision-1", None, "'Decision-1': a data key starts with a letter"),
        ("score", "two words", "'two words': a data key starts with a letter"),
        (
            "score",
            "null",
            "'null': a data key starts with a letter, has only letters, digits and underscores, is at most 64 characters,"
            " and is not true, false or null.",
        ),
    ],
    ids=["decision-id", "result-variable", "feel-constant"],
)
def test_unusable_result_key_is_a_validation_error(decision_id: str, result_variable: str | None, message: str) -> None:
    with pytest.raises(ApiError) as raised:
        compile_model(
            ("policy.bpmn", "bpmn", process_bpmn(("rule", rule_task("rule", decision_id, result_variable)))),
            ("policy.dmn", "dmn", policy_dmn(decision_id=decision_id).encode()),
        )
    assert raised.value.error_code == "process_instance_validation_error"
    assert message in raised.value.message
    assert ("Set spiffworkflow:resultVariable" in raised.value.message) == (result_variable is None)


@pytest.mark.parametrize("field", ["", " ", "score</spiff:resultVariable><spiff:resultVariable>other", "<spiff:other/>"])
def test_invalid_result_element_does_not_default_to_the_decision_id(field: str) -> None:
    with pytest.raises(ApiError, match="one non-empty spiffworkflow:resultVariable"):
        compile_model(
            ("policy.bpmn", "bpmn", process_bpmn(("rule", rule_task("rule", result_variable=field)))),
            ("policy.dmn", "dmn", policy_dmn().encode()),
        )


@pytest.mark.parametrize("field", ["<!-- key -->reviewed", "reviewed<!-- key -->"])
def test_comment_in_result_element_is_ignored(field: str) -> None:
    # Dependency files are parsed without removing comments, unlike the files a model supplies.
    parser = MyCustomParser()
    parser.add_bpmn_xml(etree.fromstring(process_bpmn(("rule", rule_task("rule", result_variable=field)))), "main.bpmn")
    parser.add_dmn_xml(etree.fromstring(policy_dmn().encode()), "policy.dmn")
    assert run(parser.get_spec("main"), parser.get_subprocess_specs("main")) == {"reviewed": 2}


@pytest.mark.parametrize("language", [FEEL, BFEEL])
def test_exchanged_collect_replaces_the_seed_without_adding_a_decision_key(language: str) -> None:
    caller = process_bpmn(
        ("seed", '<scriptTask id="seed"><script>score = [6]</script></scriptTask>'),
        ("rule", rule_task("rule", "scoring", "score")),
    )
    table = with_hit_policy(policy_dmn(language, decision_id="scoring"), "COLLECT")
    second_rule = (
        '<rule id="high"><inputEntry id="allHigh"><text>-</text></inputEntry>'
        '<outputEntry id="nine"><text>9</text></outputEntry></rule>'
    )
    table = table.replace("</decisionTable>", second_rule + "</decisionTable>")
    spec, subprocesses = compile_model(("main.bpmn", "bpmn", caller), ("scoring.dmn", "dmn", table.encode()))
    assert run(spec, subprocesses) == {"score": [2, 9]}


def test_feel_file_with_imports_is_rejected() -> None:
    namespace = "https://www.omg.org/spec/DMN/20191111/MODEL/"
    imported = f'<import name="Rates" namespace="urn:rates" importType="{namespace}"/>'
    with pytest.raises(ApiError, match="cannot import other models yet"):
        compile_model(
            ("policy.bpmn", "bpmn", process_bpmn(("rule", rule_task("rule")))),
            ("policy.dmn", "dmn", policy_dmn(extra=imported).encode()),
        )


def test_a_feel_copy_of_a_decision_needs_qualified_references() -> None:
    files = [
        ("policy.dmn", "dmn", policy_dmn(None).encode()),
        ("policy_feel.dmn", "dmn", policy_dmn(namespace="urn:policy-feel").encode()),
    ]
    with pytest.raises(ApiError, match="Ambiguous DMN decision 'score'"):
        compile_model(("policy.bpmn", "bpmn", process_bpmn(("rule", rule_task("rule")))), *files)

    bpmn = process_bpmn(("old", rule_task("old", "policy.dmn#score")), ("new", rule_task("new", "policy_feel.dmn#score")))
    spec, subprocesses = compile_model(("policy.bpmn", "bpmn", bpmn), *files)
    assert not isinstance(spec.task_specs["old"].dmnEngine, FeelDecision)
    assert isinstance(spec.task_specs["new"].dmnEngine, FeelDecision)
    assert run(spec, subprocesses) == {"points": 2, "score": 2}


def test_feel_task_in_ad_hoc_subprocess() -> None:
    adhoc = f'<adHocSubProcess id="adhoc">{rule_task("rule")}</adHocSubProcess>'
    _, subprocesses = compile_model(
        ("policy.bpmn", "bpmn", process_bpmn(("adhoc", adhoc))),
        ("policy.dmn", "dmn", policy_dmn().encode()),
    )
    assert isinstance(subprocesses["adhoc"].task_specs["rule"].dmnEngine, FeelDecision)


def test_model_tester_runs_a_feel_file(app: Flask, tmp_path: Path) -> None:
    model = tmp_path / "finance"
    model.mkdir()
    (model / "policy.bpmn").write_bytes(process_bpmn(("rule", rule_task("rule"))))
    (model / "policy.dmn").write_text(policy_dmn())
    (model / "test_policy.json").write_text(json.dumps({"score": {"expected_output_json": {"score": 2}}}))
    runner = ProcessModelTestRunner("finance", str(tmp_path), process_model_directory_for_test_discovery=str(model))
    runner.run()
    assert len(runner.passing_tests()) == 1, runner.failing_tests_formatted()


class TestSavedFeelDecision(BaseTest):
    @pytest.mark.parametrize("version", ["20211108", "20230324", "20240513"], ids=["dmn-1-4", "dmn-1-5", "dmn-1-6"])
    def test_saved_file_in_a_later_dmn_version_runs(self, app: Flask, with_db_and_bpmn_file_cleanup: None, version: str) -> None:
        # Arena's editor saves DMN 1.4 to 1.6 files in their own version.
        process_model = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        dmn = SpecFileService.get_data(process_model, "policy.dmn").replace(b"20191111/MODEL", f"{version}/MODEL".encode())
        if version >= "20230324":
            constraint = (
                b'<itemDefinition id="points" name="Points"><typeRef>number</typeRef>'
                b"<typeConstraint><text>[0..10]</text></typeConstraint></itemDefinition>"
            )
            dmn = dmn.replace(b'<decision id="score"', constraint + b'<decision id="score"')
        SpecFileService.update_file(process_model, "policy.dmn", dmn)

        instance = self.create_process_instance_from_process_model(process_model)
        runtime = ProcessInstanceRuntime(instance)
        runtime.do_engine_steps(save=True)
        self.complete_next_manual_task(runtime)
        assert instance.status == ProcessInstanceStatus.complete.value
        assert runtime.get_data() == {"score": 2}

    def test_paused_call_keeps_its_saved_dependency_after_an_edit(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        process_model = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        caller = process_bpmn(
            ("seed", '<scriptTask id="seed"><script>score = [6]</script></scriptTask>'),
            ("wait", '<manualTask id="wait"/>'),
            ("calculate", '<callActivity id="calculate" calledElement="calculate_score"/>'),
        )
        child = process_bpmn(("rule", rule_task("rule", "scoring", "score")), process_id="calculate_score")
        policy = b"""<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/"
            id="policy" name="Policy" namespace="urn:policy" expressionLanguage="FEEL">
            <decision id="bonus" name="Bonus">
                <literalExpression><text>9</text></literalExpression>
            </decision>
            <decision id="scoring" name="Scoring">
                <informationRequirement><requiredDecision href="#bonus"/></informationRequirement>
                <literalExpression><text>[2, Bonus]</text></literalExpression>
            </decision>
        </definitions>"""
        SpecFileService.update_file(process_model, "policy.dmn", policy)
        SpecFileService.update_file(process_model, "calculate.bpmn", child)
        SpecFileService.update_file(process_model, "policy.bpmn", caller)

        paused = self.create_process_instance_from_process_model(process_model)
        ProcessInstanceRuntime(paused).do_engine_steps(save=True)
        SpecFileService.update_file(process_model, "policy.dmn", policy.replace(b">9<", b">11<"))
        fresh = self.create_process_instance_from_process_model(process_model)
        ProcessInstanceRuntime(fresh).do_engine_steps(save=True)

        # The caller itself is unchanged. Only the called decision's dependency changed.
        original = ProcessInstanceRuntime(paused)
        updated = ProcessInstanceRuntime(fresh)
        assert paused.bpmn_process_definition.single_process_hash == fresh.bpmn_process_definition.single_process_hash
        assert paused.bpmn_process_definition.full_process_model_hash != fresh.bpmn_process_definition.full_process_model_hash
        old_child = original.bpmn_definition_to_task_definitions_mappings["calculate_score"]["bpmn_process_definition"]
        new_child = updated.bpmn_definition_to_task_definitions_mappings["calculate_score"]["bpmn_process_definition"]
        assert old_child.single_process_hash != new_child.single_process_hash

        for runtime, expected in ((original, [2, 9]), (updated, [2, 11])):
            rule = runtime.serialize()["subprocess_specs"]["calculate_score"]["task_specs"]["rule"]
            assert rule["dmn_execution_profile"] == "feel"
            assert rule["dmn_output_path"] == ["score"]
            self.complete_next_manual_task(runtime)
            assert runtime.process_instance_model.status == ProcessInstanceStatus.complete.value
            assert runtime.get_data() == {"score": expected}

    @pytest.mark.parametrize("key", ["score", "reviewed_score"])
    def test_paused_instance_keeps_its_decision_after_the_file_changes(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, key: str
    ) -> None:
        process_model = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        if key != "score":
            original = SpecFileService.get_data(process_model, "policy.bpmn")
            marker = b"</bpmn:extensionElements>"
            field = f"<spiffworkflow:resultVariable>{key}</spiffworkflow:resultVariable>".encode()
            SpecFileService.update_file(process_model, "policy.bpmn", original.replace(marker, field + marker))
        paused = self.create_process_instance_from_process_model(process_model)
        ProcessInstanceRuntime(paused).do_engine_steps(save=True)

        # Make the file Python and change its result while the instance waits at the manual task.
        python_dmn = SpecFileService.get_data(process_model, "policy.dmn").replace(f' expressionLanguage="{FEEL}"'.encode(), b"")
        SpecFileService.update_file(process_model, "policy.dmn", python_dmn.replace(b">2<", b">3<"))

        runtime = ProcessInstanceRuntime(paused)
        self.complete_next_manual_task(runtime)
        assert paused.status == ProcessInstanceStatus.complete.value
        assert runtime.get_data() == {key: 2}

        new = self.create_process_instance_from_process_model(process_model)
        runtime = ProcessInstanceRuntime(new)
        runtime.do_engine_steps(save=True)
        self.complete_next_manual_task(runtime)
        assert runtime.get_data() == {"points": 3}


def with_hit_policy(dmn: str, hit_policy: str | None, aggregation: str | None = None) -> str:
    attributes = "".join(
        f' {name}="{value}"' for name, value in (("hitPolicy", hit_policy), ("aggregation", aggregation)) if value
    )
    return dmn.replace('<decisionTable id="table">', f'<decisionTable id="table"{attributes}>')


@pytest.mark.parametrize(
    ("language", "hit_policy"),
    [(None, None), (None, "UNIQUE"), (None, "FIRST"), (None, "COLLECT"), ("python", "FIRST"), (FEEL, "ANY")],
    ids=["python-default", "python-unique", "python-first", "python-collect", "declared-python-first", "feel-any"],
)
def test_supported_hit_policy_compiles(language: str | None, hit_policy: str | None) -> None:
    spec, _ = compile_model(
        ("policy.bpmn", "bpmn", process_bpmn(("rule", rule_task("rule")))),
        ("policy.dmn", "dmn", with_hit_policy(policy_dmn(language), hit_policy).encode()),
    )
    assert spec.task_specs["rule"].dmnEngine is not None


@pytest.mark.parametrize(
    ("hit_policy", "aggregation"),
    [("PRIORITY", None), ("ANY", None), ("RULE ORDER", None), ("OUTPUT ORDER", None), ("COLLECT", "SUM")],
    ids=["priority", "any", "rule-order", "output-order", "collect-sum"],
)
def test_python_table_with_unsupported_hit_policy_is_a_validation_error(hit_policy: str, aggregation: str | None) -> None:
    with pytest.raises(ApiError) as raised:
        compile_model(
            ("policy.bpmn", "bpmn", process_bpmn(("rule", rule_task("rule")))),
            ("policy.dmn", "dmn", with_hit_policy(policy_dmn(None), hit_policy, aggregation).encode()),
        )
    assert raised.value.error_code == "process_instance_validation_error"
    policy = " ".join(filter(None, (hit_policy, aggregation)))
    assert f"uses the {policy} hit policy, which Python DMN tables do not support" in raised.value.message
