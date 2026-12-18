import json
from unittest.mock import Mock
from unittest.mock import patch

import pytest
import redis
from flask import Flask
from SpiffWorkflow.bpmn.script_engine.python_engine import PythonScriptEngine  # type: ignore
from SpiffWorkflow.bpmn.workflow import BpmnWorkflow  # type: ignore
from SpiffWorkflow.util.task import TaskState  # type: ignore
from starlette.testclient import TestClient

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.exceptions.api_error import handle_exception
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_instance_event import ProcessInstanceEventModel
from spiffworkflow_backend.models.process_instance_event import ProcessInstanceEventType
from spiffworkflow_backend.models.process_model import ProcessModelInfo
from spiffworkflow_backend.models.task import TaskModel
from spiffworkflow_backend.models.user import UserModel
from spiffworkflow_backend.services.bpmn_process_service import BpmnProcessService
from spiffworkflow_backend.services.dmn import DecisionError
from spiffworkflow_backend.services.dmn_trace import decision_trace
from spiffworkflow_backend.services.dmn_trace import trace_key
from spiffworkflow_backend.services.process_instance_event_service import ProcessInstanceEventService
from spiffworkflow_backend.services.process_instance_runtime import ProcessInstanceRuntime
from spiffworkflow_backend.services.process_instance_service import ProcessInstanceService
from spiffworkflow_backend.services.process_model_import_service import ProcessModelImportService
from spiffworkflow_backend.services.spec_file_service import ProcessModelFileInvalidError
from spiffworkflow_backend.services.spec_file_service import SpecFileService
from spiffworkflow_backend.services.workflow_execution_service import WorkflowExecutionServiceError
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec
from tests.spiffworkflow_backend.unit.test_feel_dmn import BFEEL
from tests.spiffworkflow_backend.unit.test_feel_dmn import FEEL
from tests.spiffworkflow_backend.unit.test_feel_dmn import compile_model
from tests.spiffworkflow_backend.unit.test_feel_dmn import policy_dmn
from tests.spiffworkflow_backend.unit.test_feel_dmn import process_bpmn
from tests.spiffworkflow_backend.unit.test_feel_dmn import rule_task
from tests.spiffworkflow_backend.unit.test_feel_dmn import run

CALLER = ("policy.bpmn", "bpmn", process_bpmn(("rule", rule_task("rule"))))
INVALID = policy_dmn().replace("<definitions ", '<definitions editorAttribute="ruleCanary" ')
LOCATION = "model=model, decision=score, row=rule, column=output"
SERIALIZER = BpmnProcessService.serializer


@pytest.mark.parametrize(
    "xml",
    [
        INVALID,
        policy_dmn().replace("<definitions ", "<!DOCTYPE definitions><definitions "),
        policy_dmn().replace("<definitions ", '<?xml-stylesheet href="external.xsl"?><definitions '),
        policy_dmn(extra='<include xmlns="http://www.w3.org/2001/XInclude" href="another.xml"/>'),
        policy_dmn().replace("20191111/MODEL/", "20200101/MODEL/"),
        policy_dmn().replace("UTF-8", "invalid-encoding"),
    ],
)
def test_import_and_compilation_validate_original_bytes(xml: str) -> None:
    info = ProcessModelInfo(id="finance", display_name="Finance", description="")
    with pytest.raises(ProcessModelFileInvalidError) as invalid:
        SpecFileService.get_references_for_file_contents(info, "policy.dmn", xml.encode())
    with pytest.raises(ApiError) as rejected:
        compile_model(CALLER, ("policy.dmn", "dmn", xml.encode()))
    assert rejected.value.status_code == 400
    assert "ruleCanary" not in str(invalid.value) + str(rejected.value)


def test_reject_bad_package_before_writing_any_files() -> None:
    package = {"files": [{"path": "valid.dmn", "content": policy_dmn()}, {"path": "bad.dmn", "content": INVALID}]}
    with patch.object(ProcessModelImportService, "_ensure_process_group") as create_group:
        with pytest.raises(ApiError, match="Invalid DMN"):
            ProcessModelImportService.import_from_filestore_package(package, "finance")
        create_group.assert_not_called()


def test_import_preserves_encoding_and_restore_keeps_editor_metadata() -> None:
    xml = policy_dmn().replace("UTF-8", "ISO-8859-1").replace("Policy", "Décision")
    spec, _ = compile_model(CALLER, ("policy.dmn", "dmn", xml.encode("iso-8859-1")))
    saved = SERIALIZER.to_dict(spec)
    [model] = saved["dmn_models"].values()
    assert model["xml"] == xml
    model["xml"] = INVALID
    assert run(SERIALIZER.from_dict(saved), {}) == {"score": 2}


@pytest.mark.parametrize(("profile", "path"), [("legacy", None), ("unknown", ["score"]), ("feel", [])])
def test_restore_never_downgrades_or_redirects_a_decision(profile: str, path: list[str] | None) -> None:
    spec, _ = compile_model(CALLER, ("policy.dmn", "dmn", policy_dmn().encode()))
    saved = SERIALIZER.to_dict(spec)
    saved["task_specs"]["rule"].update(dmn_execution_profile=profile, dmn_output_path=path)
    with patch.object(PythonScriptEngine, "evaluate") as python:
        with pytest.raises(ValueError, match="Invalid saved DMN"):
            SERIALIZER.from_dict(saved)
        python.assert_not_called()


@pytest.mark.parametrize("language", [FEEL, BFEEL])
@pytest.mark.parametrize("restore", [False, True])
def test_cancel_before_write_and_run_again(app: Flask, monkeypatch: pytest.MonkeyPatch, language: str, restore: bool) -> None:
    spec, _ = compile_model(CALLER, ("policy.dmn", "dmn", policy_dmn(language).encode()))
    if restore:
        spec = SERIALIZER.from_dict(SERIALIZER.to_dict(spec))
    checks = Mock(side_effect=[False, True])
    monkeypatch.setitem(app.extensions, "dmn_cancelled", checks)
    with patch.object(PythonScriptEngine, "evaluate") as python:
        workflow = BpmnWorkflow(spec)
        workflow.get_tasks(state=TaskState.READY)[0].data.update(score=[6], keep="unchanged")
        with pytest.raises(DecisionError) as error:
            workflow.do_engine_steps()
        assert checks.call_count == 2
        checks.assert_called_with(str(error.value.task.id))
        assert error.value.task.data == {"score": [6], "keep": "unchanged"}
        monkeypatch.delitem(app.extensions, "dmn_cancelled")
        assert run(spec, {}) == {"score": 2}
        python.assert_not_called()


@pytest.mark.parametrize("language", [None, "Python", FEEL, BFEEL])
def test_compilation_reports_the_cell_without_its_expression(language: str | None) -> None:
    invalid = policy_dmn(language).replace(">2<", ">ruleCanary +<")
    with pytest.raises(ApiError) as rejected:
        compile_model(CALLER, ("policy.dmn", "dmn", invalid.encode()))
    assert LOCATION in rejected.value.message
    assert "ruleCanary" not in json.dumps(rejected.value.serialized())


def failed_decision(restore: bool, language: str = FEEL) -> DecisionError:
    xml = policy_dmn(language).replace('typeRef="number"><text>4', 'typeRef="string"><text>customer_code')
    invalid = xml.replace(">2<", ">ruleCanary<" if language == "Python" else '>"ruleCanary"<')
    spec, _ = compile_model(CALLER, ("policy.dmn", "dmn", invalid.encode()))
    if restore:
        spec = SERIALIZER.from_dict(SERIALIZER.to_dict(spec))
    workflow = BpmnWorkflow(spec)
    workflow.get_tasks(state=TaskState.READY)[0].data.update(score=[6], customer_code="inputCanary")
    with pytest.raises(DecisionError) as error:
        workflow.do_engine_steps()
    assert LOCATION in str(error.value)
    assert workflow.get_tasks(state=TaskState.ERROR)[0].data == {"score": [6], "customer_code": "inputCanary"}
    return error.value


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("language", [FEEL, BFEEL, "Python"])
def test_failed_decision_never_emits_task_data_or_source(
    app: Flask, caplog: pytest.LogCaptureFixture, restore: bool, language: str
) -> None:
    error = failed_decision(restore, language)
    api_error = ApiError.from_workflow_exception("task_error", str(error), error)
    assert api_error.serialized() == {
        "error_code": "dmn_decision_error",
        "message": f"DMN decision failed ({LOCATION})",
        "status_code": 400,
    }
    with patch("spiffworkflow_backend.exceptions.api_error.capture_exception") as sentry:
        response = handle_exception(app, Mock(), error)
        sentry.assert_not_called()
    public = str(response.body) + caplog.text + str(error.frames)
    assert "inputCanary" not in public
    assert "ruleCanary" not in public


def test_trace_is_optional_and_cache_failure_does_not_leak(
    app: Flask, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_CELERY_RESULT_BACKEND", "redis://test")
    monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_NAMESPACE", "arena")
    monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_TTL_SECONDS", 0)
    with patch("spiffworkflow_backend.services.dmn_trace.redis.Redis.from_url") as connect:
        event = Mock()
        assert decision_trace(event, ["redacted"]) == []
        connect.assert_not_called()
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_TTL_SECONDS", 10)
        connect.side_effect = redis.ConnectionError("cacheCanary")
        assert decision_trace(event, ["redacted"]) == []
        assert decision_trace(event) == []
        assert connect.call_count == 2
        assert "cacheCanary" not in caplog.text


@pytest.mark.parametrize("namespace", [None, "", "  "])
def test_trace_storage_requires_an_installation_namespace(
    app: Flask, monkeypatch: pytest.MonkeyPatch, namespace: str | None
) -> None:
    monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_CELERY_RESULT_BACKEND", "redis://test")
    monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_TTL_SECONDS", 10)
    monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_NAMESPACE", namespace)
    event = ProcessInstanceEventModel(id=3, process_instance_id=9, task_guid="same-task")
    with patch("spiffworkflow_backend.services.dmn_trace.redis.Redis.from_url") as connect:
        assert decision_trace(event, ["redacted"]) == []
        assert decision_trace(event) == []
        connect.assert_not_called()


def test_trace_keys_separate_installations_with_identical_events(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    event = ProcessInstanceEventModel(id=3, process_instance_id=9, task_guid="same-task")
    monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_CELERY_RESULT_BACKEND", "redis://test")
    monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_TTL_SECONDS", 10)
    with patch("spiffworkflow_backend.services.dmn_trace.redis.Redis.from_url") as connect:
        cache = connect.return_value.__enter__.return_value
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_NAMESPACE", "staging")
        decision_trace(event, ["redacted"])
        staging = cache.set.call_args.args[0]
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_NAMESPACE", "production")
        decision_trace(event)
        assert cache.get.call_args.args[0] != staging
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_NAMESPACE", "staging")
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_URL", "https://worker.example.org")
        decision_trace(event)
        cache.get.assert_called_with(staging)


class TestDecisionEvents(BaseTest):
    def test_cancelled_instance_keeps_its_saved_result(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        model = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        caller = process_bpmn(
            ("seed", '<scriptTask id="seed"><script>score = [6]</script></scriptTask>'),
            ("wait", '<manualTask id="wait"/>'),
            ("rule", rule_task("rule")),
        )
        SpecFileService.update_file(model, "policy.bpmn", caller)
        paused = self.create_process_instance_from_process_model(model)
        ProcessInstanceRuntime(paused).do_engine_steps(save=True)
        runtime = ProcessInstanceRuntime(paused)
        [wait] = runtime.get_ready_user_tasks()
        assert wait.data["score"] == [6]
        runtime.complete_task(wait, paused.process_initiator)
        cancelled: set[str] = set()

        def cancel_first(task_id: str) -> bool:
            if not cancelled:
                cancelled.add(task_id)
            return task_id in cancelled

        monkeypatch.setitem(app.extensions, "dmn_cancelled", cancel_first)
        with pytest.raises(WorkflowExecutionServiceError) as failure:
            runtime.do_engine_steps(save=True)
        assert cancelled == {str(failure.value.task.id)}
        db.session.commit()
        db.session.expire_all()
        [guid] = cancelled
        task = TaskModel.query.filter_by(guid=guid).one()
        assert task is not None and task.get_data()["score"] == [6]
        next_run = ProcessInstanceRuntime(self.create_process_instance_from_process_model(model))
        next_run.do_engine_steps(save=True)
        self.complete_next_manual_task(next_run)
        assert next_run.get_data()["score"] == 2
        assert task.get_data()["score"] == [6]

    def test_model_show_reports_only_the_invalid_file(
        self, app: Flask, client: TestClient, with_db_and_bpmn_file_cleanup: None, with_super_admin_user: UserModel
    ) -> None:
        model = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        # An older editor saved this file before import validation was enabled.
        SpecFileService.write_file_data_to_system(SpecFileService.full_file_path(model, "policy.dmn"), INVALID.encode())
        response = client.get(
            f"/v1.0/process-models/{model.modified_process_model_identifier()}",
            params={"include_file_references": "true"},
            headers=self.logged_in_headers(with_super_admin_user),
        )
        assert response.status_code == 200
        refs = {file["name"]: file["references"] for file in response.json()["files"]}
        assert refs["policy.dmn"][0]["identifier"] == "ERROR: ProcessModelFileInvalidError"
        assert "ruleCanary" not in response.text
        assert refs["policy.bpmn"][0]["identifier"] == "main"

    @pytest.mark.parametrize("ttl", [0, 10])
    def test_transient_decision_keeps_its_error_without_storing_an_event(
        self, app: Flask, with_db_and_bpmn_file_cleanup: None, monkeypatch: pytest.MonkeyPatch, ttl: int
    ) -> None:
        model = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        SpecFileService.update_file(model, "policy.bpmn", CALLER[2])
        monkeypatch.setitem(app.extensions, "dmn_cancelled", lambda _: True)
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_TTL_SECONDS", ttl)
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_CELERY_RESULT_BACKEND", "redis://test")
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_NAMESPACE", "arena")
        with patch("spiffworkflow_backend.services.dmn_trace.redis.Redis.from_url") as connect:
            with pytest.raises(WorkflowExecutionServiceError) as failure:
                ProcessInstanceService.create_and_run_process_instance(model, persistence_level="none")
            assert isinstance(failure.value.__cause__, DecisionError)
            assert failure.value.__cause__.frames
            connect.assert_not_called()
        db.session.flush()
        assert not ProcessInstanceEventModel.query.filter_by(task_guid=str(failure.value.task.id)).first()

    def test_rejected_update_preserves_prior_file(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        model = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        prior = SpecFileService.get_data(model, "policy.dmn")
        with pytest.raises(ProcessModelFileInvalidError):
            SpecFileService.update_file(model, "policy.dmn", INVALID.encode())
        assert SpecFileService.get_data(model, "policy.dmn") == prior

    def test_trace_requires_separate_permission_and_expires(
        self,
        app: Flask,
        client: TestClient,
        with_db_and_bpmn_file_cleanup: None,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        model = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        instance = self.create_process_instance_from_process_model(model)
        caller = self.create_user_with_permission("caller", "/event-error-details/*", ["read"])
        operator = self.create_user_with_permission("operator", "/event-error-details/*", ["read"])
        self.add_permissions_to_user(operator, "/dmn-traces/test_group:feel_dmn", ["read"])
        error = failed_decision(True)
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_TTL_SECONDS", 10)
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_CELERY_RESULT_BACKEND", "redis://test")
        monkeypatch.setitem(app.config, "SPIFFWORKFLOW_BACKEND_DMN_TRACE_NAMESPACE", "arena")
        with patch("spiffworkflow_backend.services.dmn_trace.redis.Redis.from_url") as connect:
            cache = connect.return_value.__enter__.return_value
            # Retries can share a task and timestamp. Each failure owns its own trace.
            for _ in range(2):
                event, detail = ProcessInstanceEventService.add_event_to_process_instance(
                    instance,
                    ProcessInstanceEventType.task_failed.value,
                    task_guid=str(error.task.id),
                    exception=error,
                    timestamp=1797550000.0000005,
                )
            db.session.commit()
            assert detail is not None and detail.stacktrace == [] and detail.task_trace is None
            first, second = cache.set.call_args_list
            key, frames = second.args
            assert first.args[0] != key
            assert key == trace_key(event, "arena")
            assert cache.set.call_args.kwargs == {"ex": 10}
            cache.get.return_value = frames.encode()
            url = f"/v1.0/event-error-details/{model.modified_process_model_identifier()}/{instance.id}/{event.id}"
            ordinary = client.get(url, headers=self.logged_in_headers(caller))
            assert ordinary.status_code == 200, ordinary.text
            assert ordinary.json()["stacktrace"] == []
            cache.get.assert_not_called()
            other_model_url = url.replace("test_group:feel_dmn", "test_group:other")
            assert client.get(other_model_url, headers=self.logged_in_headers(operator)).status_code == 404
            other = self.create_process_instance_from_process_model(model)
            other_instance_url = f"/v1.0/event-error-details/{model.modified_process_model_identifier()}/{other.id}/{event.id}"
            assert client.get(other_instance_url, headers=self.logged_in_headers(operator)).status_code == 400
            cache.get.assert_not_called()
            private = client.get(url, headers=self.logged_in_headers(operator))
            assert "no-store" in private.headers["cache-control"]
            cache.get.assert_called_once_with(key)
            assert private.json()["stacktrace"] == error.frames
            assert error.frames
            cache.get.return_value = None
            assert client.get(url, headers=self.logged_in_headers(operator)).json()["stacktrace"] == []
            for secret in ("inputCanary", "ruleCanary"):
                assert secret not in ordinary.text + private.text + caplog.text + frames + str(detail)
