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


@pytest.mark.parametrize("profile", ["standards", "feel"])
def test_approved_revision_replaces_seed_on_start_and_cold_restore(monkeypatch, profile):
    from SpiffWorkflow.dmn.engine.feel_decisions import FeelDecision
    from spiff_arena_common.runner import CustomScriptEngine, hydrate_workflow, serializer

    approvals = DmnApprovals([record()])
    specs, err = specs_for(approvals)
    assert err is None
    assert step(specs, {}, approvals)["result"]["score"] == [2, 9]
    saved = step(specs, {}, approvals, "oneAtATime")["state"]
    task = saved["spec"]["task_specs"]["Score"]
    assert task["dmn_execution_profile"] == "feel"
    assert saved["spec"]["dmn_models"][task["dmn_model_ref"]]["xml"] == DMN

    # Earlier runners saved the same approved decision under "standards".
    task["dmn_execution_profile"] = profile
    saved = serializer.to_dict(hydrate_workflow(None, saved))
    assert saved["spec"]["task_specs"]["Score"]["dmn_execution_profile"] == profile

    edited = DMN.replace(">9<", ">11<")
    current, err = specs_for(DmnApprovals([record(edited)]), edited)
    assert err is None
    feel = FeelDecision.evaluate
    calls = []
    def evaluate(engine, data):
        calls.append(engine.decision_table.decision_id)
        return feel(engine, data)
    monkeypatch.setattr(FeelDecision, "evaluate", evaluate)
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


def test_lossless_result_uses_the_approved_format_on_start_and_the_saved_format_on_restore():
    number = "0.1234567890123456789012345678901234"
    start = DMN.index("<decisionTable")
    end = DMN.index("</decisionTable>") + len("</decisionTable>")
    xml = DMN[:start] + f"<literalExpression><text>{number}</text></literalExpression>" + DMN[end:]
    plain = DmnApprovals([record(xml)])
    typed = DmnApprovals([record(xml, result_format="typed")])
    expected = {"type": "number", "value": number}
    specs, error = specs_for(typed, xml)
    assert error is None
    assert step(specs, {}, typed)["result"]["score"] == expected
    saved = step(specs, {}, typed, "oneAtATime")["state"]
    assert step(None, saved)["result"]["score"] == expected
    with pytest.raises(ValueError, match="approved revision"):
        step(specs, {}, plain)
    with pytest.raises(ValueError, match="result format"):
        DmnApprovals([record(xml, result_format="other")])


@pytest.mark.parametrize(("dialect", "expected"), [("FEEL", None), ("B-FEEL", False)])
def test_declared_dialect_on_start_and_cold_restore(dialect, expected):
    dmn = "https://www.omg.org/spec/DMN/20240513"
    xml = f"""<definitions xmlns="{dmn}/MODEL/" id="Model" name="Model" namespace="urn:test"
     expressionLanguage="{dmn}/{dialect}/">
     <decision id="score" name="Score"><literalExpression><text>not(null)</text></literalExpression></decision>
     </definitions>"""
    approvals = DmnApprovals([record(xml)])
    specs, error = specs_for(approvals, xml)
    assert error is None
    assert step(specs, {}, approvals)["result"]["score"] is expected
    saved = step(specs, {}, approvals, "oneAtATime")["state"]
    assert step(None, saved)["result"]["score"] is expected


def test_feel_date_literal_and_exponent_on_start_and_cold_restore():
    xml = """<definitions xmlns="https://www.omg.org/spec/DMN/20240513/MODEL/" name="Model" namespace="urn:test">
      <decision id="score" name="Score"><literalExpression>
        <text>if @"2026-12-13" = date(2026, 12, 13) then -2 ** 2 ** 3 else 0</text>
      </literalExpression></decision>
    </definitions>"""
    approvals = DmnApprovals([record(xml)])
    specs, error = specs_for(approvals, xml)
    assert error is None
    assert step(specs, {}, approvals)["result"]["score"] == 64
    saved = step(specs, {}, approvals, "oneAtATime")["state"]
    assert step(None, saved)["result"]["score"] == 64


@pytest.mark.parametrize("element", ["definitions", "outputEntry"])
def test_new_table_with_a_b_feel_declaration_requires_approval(element):
    language = "https://www.omg.org/spec/DMN/20240513/B-FEEL/"
    xml = DMN.replace(f"<{element} ", f'<{element} expressionLanguage="{language}" ', 1)
    specs, error = specs_for(xml=xml)
    assert specs is None and "A B-FEEL declaration requires an approved FEEL binding" in error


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
def test_looped_task_checks_the_executable_child_at_launch(loop):
    from spiff_arena_common.runner import hydrate_workflow

    approvals = DmnApprovals([record()])
    model = BPMN.replace("</businessRuleTask>", loop + "</businessRuleTask>")
    specs, err = specs_for(approvals, bpmn=model)
    assert err is None
    serialized = json.loads(specs)
    tasks = serialized["spec"]["task_specs"]
    child = tasks[tasks["Score"]["task_spec"]]
    assert child["dmn_execution_profile"] == "feel"
    assert child["dmn_model_ref"] in serialized["spec"]["dmn_models"]
    saved = step(specs, {}, approvals, "oneAtATime")["state"]
    restored = hydrate_workflow(None, saved)
    assert restored.spec.task_specs[child["name"]].dmnEngine.output_path == ("score",)
    child["dmn_output_path"] = ["changed"]
    with pytest.raises(ValueError, match="approved revision"):
        hydrate_workflow(json.dumps(serialized), {}, dmn_approvals=approvals)


HOST = """<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:test">
 <process id="Host" isExecutable="true"><startEvent id="StartHost"/>
 <callActivity id="Prepare" calledElement="Prep"/><callActivity id="RunScore" calledElement="Scoring"/>
 <endEvent id="EndHost"/><sequenceFlow id="h1" sourceRef="StartHost" targetRef="Prepare"/>
 <sequenceFlow id="h2" sourceRef="Prepare" targetRef="RunScore"/>
 <sequenceFlow id="h3" sourceRef="RunScore" targetRef="EndHost"/></process></definitions>"""

PREP = """<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:test">
 <process id="Prep" isExecutable="true"><startEvent id="StartPrep"/><subProcess id="Setup">
 <startEvent id="StartSetup"/><scriptTask id="Mark"><script>prepared = True</script></scriptTask>
 <endEvent id="EndSetup"/><sequenceFlow id="s1" sourceRef="StartSetup" targetRef="Mark"/>
 <sequenceFlow id="s2" sourceRef="Mark" targetRef="EndSetup"/></subProcess><endEvent id="EndPrep"/>
 <sequenceFlow id="p1" sourceRef="StartPrep" targetRef="Setup"/>
 <sequenceFlow id="p2" sourceRef="Setup" targetRef="EndPrep"/></process></definitions>"""


def host_specs(*children, host=HOST, xml=DMN, approvals=None):
    from spiff_arena_common.runner import specs_from_xml

    files = [("host.bpmn", host), *children, ("score.dmn", xml)]
    specs, error = specs_from_xml(files, dmn_approvals=approvals)
    assert error is None
    return specs


@pytest.mark.parametrize("cached", [False, True], ids=["cold", "cached"])
def test_loads_missing_subprocess_and_keeps_saved_decision(cached):
    from spiff_arena_common.runner import clear_workflow_cache

    approvals = DmnApprovals([record()])
    scoring = ("scoring.bpmn", BPMN)
    original = host_specs(scoring, approvals=approvals)
    edited = DMN.replace(">9<", ">11<")
    updated = host_specs(("prep.bpmn", PREP), scoring, xml=edited,
                         host=HOST.replace('calledElement="Scoring"', 'calledElement="Prep"'),
                         approvals=DmnApprovals([record(edited)]))
    session = "lazy-dmn" if cached else None
    try:
        paused = step(original, {}, approvals, session_id=session)
        assert "Prep" in paused["lazy_loads"]
        state = None if cached else paused["state"]
        with pytest.raises(ValueError, match="missing subprocess definitions: Prep"):
            step(original, state, session_id=session)
        resumed = step(updated, state, session_id=session)
        assert resumed["status"] == "ok", resumed.get("message")
        assert resumed["completed"]
        assert resumed["result"] == {"rating": 4, "score": [2, 9], "other": "keep", "prepared": True}
        assert set(resumed["state"]["subprocess_specs"]) == {"Prep", "Setup", "Scoring"}
    finally:
        if cached:
            clear_workflow_cache(session)


@pytest.mark.parametrize("late_approval", [False, True], ids=["legacy", "feel"])
def test_decision_subprocess_must_be_present_at_launch(late_approval):
    prep = ("prep.bpmn", PREP)
    approvals = DmnApprovals([record()]) if late_approval else None
    paused = step(host_specs(prep), {})
    assert "Scoring" in paused["lazy_loads"]
    updated = host_specs(prep, ("scoring.bpmn", BPMN), approvals=approvals)
    with pytest.raises(ValueError, match="Scoring.*workflow starts"):
        step(updated, paused["state"], approvals)


def test_rejected_nested_decision_leaves_the_cached_workflow_ready_to_retry():
    from spiff_arena_common.runner import clear_workflow_cache

    scoring = ("scoring.bpmn", BPMN)
    approvals = DmnApprovals([record()])
    nested = HOST.replace('id="Host"', 'id="Prep"').replace('calledElement="Prep"', 'calledElement="Late"')
    late = ("late.bpmn", BPMN.replace('id="Scoring"', 'id="Late"'))
    session = "nested-lazy-dmn"
    try:
        paused = step(host_specs(scoring, approvals=approvals), {}, approvals, session_id=session)
        assert "Prep" in paused["lazy_loads"]
        with pytest.raises(ValueError, match="Late.*workflow starts"):
            step(host_specs(("prep.bpmn", nested), scoring, late), None, session_id=session)
        resumed = step(host_specs(("prep.bpmn", PREP), scoring), None, session_id=session)
        assert resumed["completed"] and resumed["result"]["prepared"]
        assert resumed["result"]["score"] == [2, 9]
    finally:
        clear_workflow_cache(session)


def test_import_approval_is_checked_at_build_and_again_on_a_cached_start():
    from SpiffWorkflow.dmn.parser.BpmnDmnParser import BpmnDmnParser
    from spiff_arena_common.runner import specs_from_xml

    ns = "https://www.omg.org/spec/DMN/20191111/MODEL/"
    xml = f"""<definitions xmlns="{ns}" id="main" name="Scoring" namespace="urn:scoring">
      <import name="Fees" namespace="urn:fees" importType="{ns}"/>
      <decision id="total" name="Total">
        <informationRequirement><requiredDecision href="urn:fees#rate"/></informationRequirement>
        <literalExpression><text>Fees.Rate</text></literalExpression>
      </decision>
      <decisionService id="score" name="Score"><outputDecision href="#total"/></decisionService>
    </definitions>"""
    fee = f"""<definitions xmlns="{ns}" id="fees" name="Fees" namespace="urn:fees">
      <decision id="rate" name="Rate"><literalExpression><text>0.04</text></literalExpression></decision>
    </definitions>"""
    digest = hashlib.sha256(fee.encode()).hexdigest()
    def approval(version="v1", sha=digest):
        return DmnApprovals([record(xml, result_format="typed", catalog={
            "urn:fees": {"file": "fees.dmn", "version": version, "approvedSha256": sha}
        })])

    if not hasattr(BpmnDmnParser, "bind_dmn_service"):
        with pytest.raises(ValueError, match="does not support approved DMN imports"):
            approval()
        return
    files = [("score.bpmn", BPMN), ("score.dmn", xml), ("fees.dmn", fee)]
    original = approval()
    specs, err = specs_from_xml(files, dmn_approvals=original)
    assert err is None
    expected = {"Total": {"type": "number", "value": "0.04"}}
    assert step(specs, {}, original)["result"]["score"] == expected
    state = step(specs, {}, original, "oneAtATime")["state"]
    for revised in (approval("v2"), approval(sha="0" * 64)):
        with pytest.raises(ValueError, match="urn:fees"):
            step(specs, {}, revised)
        assert step(None, state, revised)["result"]["score"] == expected
    stale, error = specs_from_xml(files, dmn_approvals=approval(sha="0" * 64))
    assert stale is None and "urn:fees" in error
