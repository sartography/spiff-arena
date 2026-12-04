import hashlib
import json

import pytest

from spiff_arena_common.dmn import DmnApprovals


BPMN = """<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"
 xmlns:spiff="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="urn:test">
 <process id="Scoring" isExecutable="true"><startEvent id="StartScore"/>
 <businessRuleTask id="Score"><extensionElements><spiff:calledDecisionId>score</spiff:calledDecisionId>
 </extensionElements></businessRuleTask><endEvent id="Done"/>
 <sequenceFlow id="first" sourceRef="StartScore" targetRef="Score"/>
 <sequenceFlow id="last" sourceRef="Score" targetRef="Done"/></process></definitions>"""
DMN = """<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="Model" name="Model" namespace="urn:test">
 <decision id="score" name="Score"><decisionTable id="table" hitPolicy="COLLECT">
 <input id="input"><inputExpression typeRef="number"><text>rating</text></inputExpression></input>
 <output id="output" name="score" typeRef="number"/>
 <rule id="low"><inputEntry id="i1"><text>-</text></inputEntry><outputEntry id="o1"><text>2</text></outputEntry></rule>
 <rule id="high"><inputEntry id="i2"><text>-</text></inputEntry><outputEntry id="o2"><text>9</text></outputEntry></rule>
 </decisionTable></decision></definitions>"""


def record(xml=DMN, **changes):
    return dict({"process": "Scoring", "task": "Score", "decision": "score",
                 "output_path": ["score"], "xml": xml, "sha256": hashlib.sha256(xml.encode()).hexdigest()}, **changes)


def specs_for(approvals=None, xml=DMN, bpmn=BPMN):
    from spiff_arena_common.runner import specs_from_xml

    return specs_from_xml([("scoring.bpmn", bpmn), ("score.dmn", xml)], dmn_approvals=approvals)


def step(specs, state, approvals=None, strategy="greedy", **options):
    from spiff_arena_common.runner import advance_workflow

    start = {"data": {"rating": 4, "score": [6], "other": "keep"}}
    return json.loads(advance_workflow(specs, state, None, strategy, start, dmn_approvals=approvals, **options))


def test_approved_revision_replaces_seed_on_start_and_cold_restore(monkeypatch):
    from SpiffWorkflow.dmn.engine.standards import StandardsDecision
    from spiff_arena_common.runner import CustomScriptEngine

    approvals = DmnApprovals([record()])
    specs, err = specs_for(approvals)
    assert err is None
    assert step(specs, {}, approvals)["result"]["score"] == [2, 9]
    saved = step(specs, {}, approvals, "oneAtATime")["state"]
    task = saved["spec"]["task_specs"]["Score"]
    assert task["dmn_execution_profile"] == "standards"
    assert saved["spec"]["dmn_models"][task["dmn_model_ref"]]["xml"] == DMN

    edited = DMN.replace(">9<", ">11<")
    current, err = specs_for(DmnApprovals([record(edited)]), edited)
    assert err is None
    feel = StandardsDecision.evaluate
    calls = []
    def evaluate(engine, data):
        calls.append(engine.decision_table.decision_id)
        return feel(engine, data)
    monkeypatch.setattr(StandardsDecision, "evaluate", evaluate)
    def reject_python(*args, **kwargs):
        pytest.fail("The restored decision called Python")
    monkeypatch.setattr(CustomScriptEngine, "evaluate", reject_python)
    for supplied_specs in (None, current):
        result = step(supplied_specs, saved)
        assert result["completed"] and result["result"] == {"rating": 4, "score": [2, 9], "other": "keep"}
    assert calls == ["score", "score"]


def test_settings_bind_exact_xml_task_and_output():
    original = DmnApprovals([record()])
    edited = DMN.replace(">9<", ">11<")
    for changed in (edited, DMN + "\n"):
        specs, err = specs_for(original, changed)
        assert specs is None and "approved revision" in err
    edited_approval = DmnApprovals([record(edited)])
    specs, err = specs_for(edited_approval, edited)
    assert err is None and step(specs, {}, edited_approval)["result"]["score"] == [2, 11]

    old_specs, _ = specs_for(original)
    with pytest.raises(ValueError, match="Missing DMN approval"):
        step(old_specs, {})
    for changed in (edited_approval, DmnApprovals([record(output_path=["other"])])):
        with pytest.raises(ValueError):
            step(old_specs, {}, changed)
    with pytest.raises(ValueError, match="digest"):
        DmnApprovals([record(xml=edited, sha256=record()["sha256"])])
    with pytest.raises(ValueError, match="Duplicate"):
        DmnApprovals([record(), record()])
    missing, err = specs_for(DmnApprovals([record(task="OtherTask")]))
    assert missing is None and "Missing approved Business Rule Task" in err


def test_other_process_and_active_legacy_runs_keep_their_profile():
    from spiff_arena_common.runner import clear_workflow_cache

    approvals = DmnApprovals([record()])
    unrelated, err = specs_for(approvals, bpmn=BPMN.replace('id="Scoring"', 'id="Other"'))
    assert err is None
    assert step(unrelated, {}, approvals)["result"]["score"] == [6, 2]
    specs, _ = specs_for(approvals)
    session = "reviewed-session"
    try:
        step(specs, {}, approvals, "oneAtATime", session_id=session)
        assert step(None, None, session_id=session)["result"]["score"] == [2, 9]
        result = step(specs, None, approvals, session_id=session, jump_to_step_idx=0)
        assert result["result"]["score"] == [2, 9]
    finally:
        clear_workflow_cache(session)


def test_cancelled_decision_preserves_the_seed():
    approvals = DmnApprovals([record()])
    specs, err = specs_for(approvals)
    assert err is None
    failure = step(specs, {}, approvals, cancelled=lambda: True)
    assert failure["status"] == "error"
    assert "cancel" in failure["message"].lower()
    assert failure["error_tasks"][0]["data"]["score"] == [6]


def test_two_tasks_can_use_the_same_decision_with_different_profiles():
    another_task = BPMN[BPMN.index("<businessRuleTask"):BPMN.index("</businessRuleTask>") + len("</businessRuleTask>")]
    bpmn = BPMN.replace('<endEvent', another_task.replace('id="Score"', 'id="Other"') + '<endEvent')
    bpmn = bpmn.replace('targetRef="Done"', 'targetRef="Other"').replace(
        "</process>", '<sequenceFlow id="end" sourceRef="Other" targetRef="Done"/></process>')
    approvals = DmnApprovals([record(output_path=["approved"])])
    specs, err = specs_for(approvals, bpmn=bpmn)
    assert err is None
    result = step(specs, {}, approvals)["result"]
    assert result["approved"] == [2, 9]
    assert result["score"] == [6, 2]


@pytest.mark.parametrize("loop", [
    '<standardLoopCharacteristics loopMaximum="1"/>',
    '<multiInstanceLoopCharacteristics isSequential="true"><loopCardinality>1</loopCardinality></multiInstanceLoopCharacteristics>',
    '<multiInstanceLoopCharacteristics isSequential="false"><loopCardinality>1</loopCardinality></multiInstanceLoopCharacteristics>',
])
def test_looped_task_checks_the_executable_child_on_restore(loop):
    from spiff_arena_common.runner import hydrate_workflow

    approvals = DmnApprovals([record()])
    model = BPMN.replace("</businessRuleTask>", loop + "</businessRuleTask>")
    specs, err = specs_for(approvals, bpmn=model)
    assert err is None
    serialized = json.loads(specs)
    tasks = serialized["spec"]["task_specs"]
    child = tasks[tasks["Score"]["task_spec"]]
    assert child["dmn_execution_profile"] == "standards"
    assert child["dmn_model_ref"] in serialized["spec"]["dmn_models"]
    restored = hydrate_workflow(specs, {}, dmn_approvals=approvals)
    assert restored.spec.task_specs[child["name"]].dmnEngine.output_path == ("score",)
    child["dmn_output_path"] = ["changed"]
    with pytest.raises(ValueError, match="approved revision"):
        hydrate_workflow(json.dumps(serialized), {}, dmn_approvals=approvals)
