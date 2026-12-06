import base64
import calendar
import datetime
import decimal
import gzip
import hashlib
import json
import logging
import random
import re
import time
import uuid
from types import ModuleType
from urllib.parse import unquote

import jsonschema
import pytz


# This encoder/decoder replicates the type conversion behavior of
# SpiffWorkflow's DefaultRegistry (bpmn.serializer.helpers.registry)
# for UUID, datetime, and timedelta, but uses a JSONEncoder subclass
# and json.loads object_hook for single-pass performance on large payloads.
class SpiffJsonEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, uuid.UUID):
            return { 'typename': 'UUID', 'value': str(obj) }
        if isinstance(obj, (datetime.datetime, datetime.date)):
            return { 'typename': 'datetime', 'value': obj.isoformat() }
        if isinstance(obj, datetime.timedelta):
            return { 'typename': 'timedelta', 'days': obj.days, 'seconds': obj.seconds }
        return super().default(obj)


def spiff_json_object_hook(dct):
    typename = dct.get('typename')
    if typename == 'UUID':
        return uuid.UUID(dct['value'])
    if typename == 'datetime':
        return datetime.datetime.fromisoformat(dct['value'])
    if typename == 'timedelta':
        return datetime.timedelta(days=dct['days'], seconds=dct['seconds'])
    return dct


from spiff_arena_common.dmn import DmnApprovals
from spiff_arena_common.data_stores import JSONFileDataStore  # noqa: E402

from SpiffWorkflow.bpmn import BpmnEvent  # noqa: E402
from SpiffWorkflow.bpmn.exceptions import WorkflowTaskException  # noqa: E402
from SpiffWorkflow.bpmn.serializer import DefaultRegistry  # noqa: E402
from SpiffWorkflow.bpmn.specs.event_definitions.timer import TimerEventDefinition  # noqa: E402
from SpiffWorkflow.bpmn.specs.mixins.multiinstance_task import LoopTask  # noqa: E402
from SpiffWorkflow.bpmn.specs.mixins.subworkflow_task import SubWorkflowTask  # noqa: E402
from SpiffWorkflow.bpmn.parser.util import full_tag  # noqa: E402
from SpiffWorkflow.bpmn.script_engine import PythonScriptEngine, TaskDataEnvironment  # noqa: E402
from SpiffWorkflow.bpmn.serializer.workflow import BpmnWorkflowSerializer  # noqa: E402
from SpiffWorkflow.bpmn.workflow import BpmnWorkflow  # noqa: E402
from SpiffWorkflow.spiff.parser.process import SpiffBpmnParser  # noqa: E402
from SpiffWorkflow.spiff.parser.event_parsers import SpiffReceiveTaskParser, SpiffSendTaskParser, SpiffStartEventParser  # noqa: E402
from SpiffWorkflow.bpmn.specs.defaults import StartEvent  # noqa: E402
from SpiffWorkflow.bpmn.specs.event_definitions.message import MessageEventDefinition as BpmnMessageEventDefinition  # noqa: E402
from SpiffWorkflow.bpmn.serializer.default.task_spec import EventConverter  # noqa: E402
from SpiffWorkflow.spiff.specs.event_definitions import ErrorEventDefinition  # noqa: E402

from SpiffWorkflow.spiff.parser.task_spec import ServiceTaskParser, SpiffTaskParser  # noqa: E402
from SpiffWorkflow.spiff.serializer.config import SPIFF_CONFIG  # noqa: E402
from SpiffWorkflow.spiff.serializer.task_spec import SendReceiveTaskConverter, ServiceTaskConverter, SpiffBpmnTaskConverter  # noqa: E402
from SpiffWorkflow.spiff.specs.defaults import CallActivity, ManualTask, NoneTask, ReceiveTask, SendTask, ServiceTask, UserTask  # noqa: E402
from SpiffWorkflow.util.task import TaskFilter, TaskState  # noqa: E402

logging.basicConfig(level=logging.ERROR)

_INTERNAL_KEYS = {"__builtins__", "__annotations__"}
_EXTERNAL_CONTEXT_KEY = "spiff__external_context"
_DEFAULT_PROCESS_INITIATOR_USER = {
    "id": 1,
    "username": "initiator_user",
    "email": "initiator_user@example.com",
    "display_name": "Mr. Process Initiator User",
    "tenant_specific_field_1": "initiator_tenant_specific_field_1",
    "tenant_specific_field_2": "initiator_tenant_specific_field_2",
    "tenant_specific_field_3": "initiator_tenant_specific_field_3",
    "updated_at_in_seconds": 0,
    "created_at_in_seconds": 0,
}

class CustomManualTask(ManualTask):
    def _run(self, task):
        super()._run(task)
        return None

class CustomManualTaskConverter(SpiffBpmnTaskConverter):
    def __init__(self, target_class, registry, typename = "ManualTask"):
        super().__init__(target_class, registry, typename)

class CustomNoneTask(NoneTask):
    def _run(self, task):
        super()._run(task)
        return None

class CustomNoneTaskConverter(SpiffBpmnTaskConverter):
    def __init__(self, target_class, registry, typename = "NoneTask"):
        super().__init__(target_class, registry, typename)

class CustomServiceTask(ServiceTask):
    def _execute(self, task):
        result = task.workflow.script_engine.call_service(
            task,
            operation_name=self.operation_name,
            operation_params=self.evaluate_params(task),
        )
        parsed_result = json.loads(result)
        if self._handle_connector_error(task, parsed_result):
            return True

        task.data[self.result_variable] = parsed_result
        return None

    def handle_completed_result(self, task):
        parsed_result = task.data.get(self.result_variable)
        return self._handle_connector_error(task, parsed_result)

    def _handle_connector_error(self, task, parsed_result):
        self._add_http_status_error(parsed_result)

        if not self._is_connector_error(parsed_result):
            return False

        if self._catch_connector_error(task, parsed_result):
            return True

        error = parsed_result["error"]
        message = error.get("message") or f"Service task returned error code {error['error_code']}"
        raise WorkflowTaskException(
            "Error executing Service Task",
            task=task,
            exception=Exception(message),
        )

    def _add_http_status_error(self, parsed_result):
        if not isinstance(parsed_result, dict) or parsed_result.get("error") is not None:
            return

        if parsed_result.get("command_response_version", 0) <= 1:
            return

        command_response = parsed_result.get("command_response")
        if not isinstance(command_response, dict):
            return

        http_status = command_response.get("http_status")
        if not isinstance(http_status, int) or http_status < 300:
            return

        parsed_result["error"] = {
            "error_code": f"ServiceTaskHttpError{http_status}",
            "message": f"Service task received HTTP {http_status} from upstream service.",
        }

    def _is_connector_error(self, parsed_result):
        error = parsed_result.get("error") if isinstance(parsed_result, dict) else None
        return isinstance(error, dict) and bool(error.get("error_code"))

    def _catch_connector_error(self, task, parsed_result):
        error = parsed_result["error"]
        payload = {
            "error_code": error["error_code"],
            "message": error.get("message", ""),
            "command_response_body": parsed_result,
            "operator_identifier": self.operation_name,
        }
        event_definition = ErrorEventDefinition(name=error["error_code"], code=error["error_code"])
        bpmn_event = BpmnEvent(event_definition, payload=payload, target=task.workflow)
        catching_tasks = task.workflow.get_tasks(
            catches_event=bpmn_event,
            state=TaskState.NOT_FINISHED_MASK,
        )
        if not catching_tasks:
            catching_tasks = task.workflow.top_workflow.get_tasks(
                catches_event=bpmn_event,
                state=TaskState.NOT_FINISHED_MASK,
            )
        if not catching_tasks:
            return False

        task.workflow.top_workflow.catch(bpmn_event)
        return True

class CustomServiceTaskConverter(ServiceTaskConverter):
    def __init__(self, target_class, registry, typename = "ServiceTask"):
        super().__init__(target_class, registry, typename)

class CustomUserTask(UserTask):
    def _run(self, task):
        super()._run(task)
        return None

class CustomUserTaskConverter(SpiffBpmnTaskConverter):
    def __init__(self, target_class, registry, typename = "UserTask"):
        super().__init__(target_class, registry, typename)

class CustomReceiveTask(ReceiveTask):
    def _update_hook(self, my_task):
        my_task._inherit_data()
        return True

    def _run(self, my_task):
        return None

class CustomReceiveTaskConverter(SendReceiveTaskConverter):
    def __init__(self, target_class, registry, typename = "ReceiveTask"):
        super().__init__(target_class, registry, typename)

class CustomSendTask(SendTask):
    def _run(self, my_task):
        return None

class CustomSendTaskConverter(SendReceiveTaskConverter):
    def __init__(self, target_class, registry, typename = "SendTask"):
        super().__init__(target_class, registry, typename)

class CustomStartEvent(StartEvent):
    def _update_hook(self, my_task):
        if isinstance(self.event_definition, BpmnMessageEventDefinition):
            my_task._inherit_data()
            return True  # bypass message-waiting; go straight to READY for user input
        return super()._update_hook(my_task)

    def _run(self, my_task):
        if isinstance(self.event_definition, BpmnMessageEventDefinition):
            return None  # pause in STARTED state; user will provide the message payload
        return super()._run(my_task)

class CustomStartEventConverter(EventConverter):
    def __init__(self, target_class, registry, typename="StartEvent"):
        super().__init__(target_class, registry, typename)

class CustomParser(SpiffBpmnParser):
    DATA_STORE_CLASSES = {
        "JSONFileDataStore": JSONFileDataStore,
    }
    
    dmn_approvals = None

    def get_engine(self, decision_ref, node):
        if self.dmn_approvals is not None:
            scope = next(node.iterancestors(full_tag("process"), full_tag("subProcess"), full_tag("transaction")))
            key = (scope.get("id"), node.get("id"))
            binding = self.dmn_approvals.bindings.get(key)
            if binding is not None:
                model = self.get_dmn_model(decision_ref)
                if decision_ref != binding.reference or model.source.xml != binding.xml:
                    raise ValueError(f"Decision does not match the approved revision for {key[0]}/{key[1]}")
                options = {"catalog": binding.catalog} if binding.catalog else {}
                return model.bind(binding.reference.rsplit("#", 1)[-1], binding.output_path,
                                  result_format=binding.result_format, **options)
        return super().get_engine(decision_ref, node)

    OVERRIDE_PARSER_CLASSES = SpiffBpmnParser.OVERRIDE_PARSER_CLASSES
    OVERRIDE_PARSER_CLASSES.update({full_tag("manualTask"): (SpiffTaskParser, CustomManualTask)})
    OVERRIDE_PARSER_CLASSES.update({full_tag("task"): (SpiffTaskParser, CustomNoneTask)})
    OVERRIDE_PARSER_CLASSES.update({full_tag("serviceTask"): (ServiceTaskParser, CustomServiceTask)})
    OVERRIDE_PARSER_CLASSES.update({full_tag("userTask"): (SpiffTaskParser, CustomUserTask)})
    OVERRIDE_PARSER_CLASSES.update({full_tag("receiveTask"): (SpiffReceiveTaskParser, CustomReceiveTask)})
    OVERRIDE_PARSER_CLASSES.update({full_tag("sendTask"): (SpiffSendTaskParser, CustomSendTask)})
    OVERRIDE_PARSER_CLASSES.update({full_tag("startEvent"): (SpiffStartEventParser, CustomStartEvent)})


SPIFF_CONFIG[CustomManualTask] = CustomManualTaskConverter
SPIFF_CONFIG[CustomNoneTask] = CustomNoneTaskConverter
SPIFF_CONFIG[CustomServiceTask] = CustomServiceTaskConverter
SPIFF_CONFIG[CustomUserTask] = CustomUserTaskConverter
SPIFF_CONFIG[CustomReceiveTask] = CustomReceiveTaskConverter
SPIFF_CONFIG[CustomSendTask] = CustomSendTaskConverter
SPIFF_CONFIG[CustomStartEvent] = CustomStartEventConverter

del SPIFF_CONFIG[ManualTask]
del SPIFF_CONFIG[NoneTask]
del SPIFF_CONFIG[ServiceTask]
del SPIFF_CONFIG[UserTask]
del SPIFF_CONFIG[ReceiveTask]
del SPIFF_CONFIG[SendTask]
del SPIFF_CONFIG[StartEvent]

def _markdown_file_download_link(file_reference):
    # Arena passes "data:<mimetype>;name=<name>;base64,spifffiledatadigest+<sha256>";
    # Ed's forms keep the file contents inline instead of a digest.
    metadata, payload = file_reference.rsplit(";base64,", 1)
    match = re.fullmatch(r"spifffiledatadigest\+([0-9a-f]{64})", payload)
    digest = match.group(1) if match else hashlib.sha256(base64.b64decode(payload)).hexdigest()
    filename = unquote(metadata.split(";name=", 1)[1]) if ";name=" in metadata else digest
    label = re.sub(r"([\\\\`*\[\]_<>&])", r"\\\1", filename)
    return f"[{label}](http://local.spiff/process-data-file-download/local/0/{digest})"


class CustomEnvironment(TaskDataEnvironment):
    def __init__(self):
        # TODO: would be nice to get these from the client so we don't have to code change for globals
        super().__init__(environment_globals={
            "calendar": calendar,
            "datetime": datetime.datetime,
            "decimal": decimal,
            "json": json,
            "jsonschema": jsonschema,
            "pytz": pytz,
            "random": random,
            "re": re,
            "time": time,
            "timedelta": datetime.timedelta,
            "uuid": uuid,
        })

    def _build_external_context(self, context, external_context=None):
        if external_context is None:
            external_context = {}

        configured_external_context = context.pop(_EXTERNAL_CONTEXT_KEY, {})
        process_initiator_user = configured_external_context.get(
            "get_process_initiator_user",
            _DEFAULT_PROCESS_INITIATOR_USER,
        )

        external_context["get_task_data_value"] = lambda k, d=None: context.get(k, d)
        external_context["get_toplevel_process_info"] = lambda: {
            "process_instance_id": 0,
            "process_model_identifier": "local",
        }
        external_context["get_frontend_url"] = lambda: "http://local.spiff"
        external_context["get_url_for_task"] = lambda task_guid, public=False: (
            f"http://local.spiff{'/public' if public is True else ''}/tasks/0/{task_guid}"
        )
        external_context["get_task_potential_owners"] = lambda task_guid: {
            "users": ["task_owner_1@example.com", "task_owner_2@example.com"],
            "groups": ["task_owners"],
        }
        external_context["get_current_user"] = lambda: {
            "email": "current_user@example.com",
            "display_name": "Mr. Current User",
        }
        external_context["get_process_initiator_user"] = lambda: {
            key: value for key, value in process_initiator_user.items()
        }
        external_context["markdown_file_download_link"] = _markdown_file_download_link
        external_context["get_markdown_file_download_link"] = _markdown_file_download_link
        external_context["get_group_members"] = lambda group_name: [
            "group_member_1@example.com",
            "group_member_2@example.com",
            "group_member_3@example.com"
        ]
        hidden_keys = _INTERNAL_KEYS | set(self.globals.keys()) | set(external_context.keys())
        external_context["get_current_task_data"] = lambda: {
            k: v
            for k, v in DefaultRegistry().convert(context).items()
            if k not in hidden_keys and not callable(v) and not isinstance(v, ModuleType)
        }
        return external_context

    def evaluate(self, expression, context, external_context=None):
        external_context = self._build_external_context(context, external_context)
        return super().evaluate(expression, context, external_context)

    def execute(self, script, context, external_context=None):
        external_context = self._build_external_context(context, external_context)
        return super().execute(script or "", context, external_context)


class CustomScriptEngine(PythonScriptEngine):
    def __init__(self, external_context=None):
        super().__init__(environment=CustomEnvironment())
        self.external_context = external_context or {}

    def _apply_external_context(self, task):
        if self.external_context:
            task.data[_EXTERNAL_CONTEXT_KEY] = self.external_context

    def evaluate(self, task, expression, external_context=None):
        self._apply_external_context(task)
        return super().evaluate(task, expression, external_context)

    def execute(self, task, script, external_context=None):
        self._apply_external_context(task)
        return super().execute(task, script, external_context)

    def call_service(
        self,
        context,
        **kwargs,
    ):
        operation_name = kwargs.get("operation_name")
        task_data = context.data
        
        operation_params = kwargs.get("operation_params", {})
        operation_params = {k: v["value"] for k, v in operation_params.items()}
        operation_params["spiff__task_data"] = task_data
        
        return json.dumps({
            "operation_name": operation_name,
            "operation_params": operation_params,
            "task_data": task_data,
        }, cls=SpiffJsonEncoder)


registry = BpmnWorkflowSerializer.configure(SPIFF_CONFIG)
serializer = BpmnWorkflowSerializer(registry=registry)
# Global workflow cache by session_id to avoid repeated (de)serialization
_workflow_cache = {}

# Global step history cache by session_id - keeps full workflow state for each step
# This allows jumping to any step without sending state back from JavaScript
_step_history_cache = {}


def _missing_process_error(parser):
    process_ids = list(parser.process_parsers.keys())
    if process_ids:
        joined = ", ".join(process_ids)
        return (
            "No executable BPMN process definitions were found in the XML. "
            f"Found non-executable processes: {joined}."
        )
    return "No BPMN process definitions were found in the XML."

def specs_from_xml(files, *, dmn_approvals=None):
    parser = CustomParser()
    parser.dmn_approvals = dmn_approvals
    import_options = {}
    if dmn_approvals is not None and dmn_approvals.import_namespaces:
        import_options["import_namespaces"] = dmn_approvals.import_namespaces

    for file in files:
        if file[0].endswith(".bpmn"):
            parser.add_bpmn_str(file[1].encode("utf-8"))
        elif file[0].endswith(".dmn"):
            xml = file[1].encode("utf-8")
            parser.add_dmn_str(xml, filename=file[0], **import_options)

    try:
        all_specs = parser.find_all_specs()
        if dmn_approvals is not None:
            dmn_approvals.check_start(all_specs.values())
    except Exception as e:
        return None, f"{e.__class__.__name__}: {e}"

    process_ids = parser.get_process_ids()
    if not process_ids:
        return None, _missing_process_error(parser)

    process_id = process_ids[0]
    process = all_specs.pop(process_id)
    subprocesses = all_specs

    workflow = BpmnWorkflow(process, subprocesses)
    workflow_dct = serializer.to_dict(workflow)
    workflow_specs_dct = {
        "serializer_version": "spiff-runner-1",
        "spec": workflow_dct["spec"],
        "subprocess_specs": workflow_dct["subprocess_specs"],
    }

    return json.dumps(workflow_specs_dct, cls=SpiffJsonEncoder), None


def _has_dmn(spec):
    return any(hasattr(task, "dmnEngine") for task in spec.task_specs.values())


def _load_requested_subprocesses(workflow, specs):
    """Install the requested call trees only after all supplied children pass the launch rule."""
    if specs is None:
        return
    needed = set(lazy_loads(workflow)).difference(workflow.subprocess_specs)
    if not needed:
        return
    supplied = json.loads(specs)["subprocess_specs"]
    if needed.isdisjoint(supplied):
        raise ValueError("Supply the missing subprocess definitions: " + ", ".join(sorted(needed)))
    additions = {}
    while needed:
        name = needed.pop()
        if name in workflow.subprocess_specs or name in additions or name not in supplied:
            continue
        child = serializer.from_dict(supplied[name])
        if _has_dmn(child):
            raise ValueError(f"DMN subprocess '{name}' must be supplied when the workflow starts")
        additions[name] = child
        needed.update(task.spec for task in child.task_specs.values() if isinstance(task, SubWorkflowTask))
    workflow.subprocess_specs.update(additions)


def hydrate_workflow(specs, state, session_id=None, *, dmn_approvals=None, cancelled=None):
    """Check approvals at launch. Resume with the saved decisions."""
    cached = _workflow_cache.get(session_id)
    if cached is not None and state is None:
        _load_requested_subprocesses(cached, specs)
        return cached

    if isinstance(state, str):
        if not state.startswith("{"):
            state = gzip.decompress(base64.b64decode(state)).decode("utf-8")
        state = json.loads(state, object_hook=spiff_json_object_hook)

    codec = serializer
    if cancelled is not None:
        from functools import partial
        from SpiffWorkflow.spiff.specs.defaults import BusinessRuleTask
        config = SPIFF_CONFIG.copy()
        config[BusinessRuleTask] = partial(config[BusinessRuleTask], cancelled=cancelled)
        codec = BpmnWorkflowSerializer(BpmnWorkflowSerializer.configure(config))

    # Pre-project diagram-only state has no task tree to resume.
    fresh = not state or (set(state) == {"tasks", "subprocesses"} and
                          all(set(t) == {"task_spec", "state"} for t in state["tasks"].values()))
    if not fresh and "spec" in state:
        workflow = codec.from_dict(state)
        _load_requested_subprocesses(workflow, specs)
    else:
        if specs is None:
            raise ValueError("Workflow specifications are required to restore this session")
        definition = codec.deserialize_json(specs)
        process, children = definition["spec"], definition["subprocess_specs"]
        if fresh:
            (dmn_approvals or DmnApprovals(())).check_start([process, *children.values()])
            workflow = BpmnWorkflow(process, children)
        else:
            workflow = codec.from_dict(dict(state, spec=process, subprocess_specs=children))

    workflow.script_engine = CustomScriptEngine()
    workflow._runner_has_dmn = any(_has_dmn(spec) for spec in (workflow.spec, *workflow.subprocess_specs.values()))
    if session_id:
        _workflow_cache[session_id] = workflow
    return workflow

def lazy_loads(workflow):
    # This runs after every task, so read each workflow's flat task table
    # instead of walking the task tree.
    specs = set()
    for wf in (workflow, *workflow.subprocesses.values()):
        task_specs = wf.spec.task_specs
        for t in wf.tasks.values():
            task_spec = t.task_spec
            if isinstance(task_spec, CallActivity):
                specs.add(task_spec.spec)
            if isinstance(task_spec, LoopTask):
                looped = task_specs.get(task_spec.task_spec)
                if looped and hasattr(looped, "spec"):
                    specs.add(looped.spec)
    return list(specs)


def next_task(workflow, state, from_task=None):
    """Find the next task in the given state.

    Args:
        workflow: The workflow to search
        state: TaskState to filter by
        from_task: Optional task to start searching from (instead of root)

    Returns:
        The next task, or None if not found
    """
    task_filter = TaskFilter(state=state)
    for task in workflow.get_tasks(first_task=from_task, task_filter=task_filter):
        return task
    return None


def print_unittest_break(reason, **fields):
    payload = {
        "event": "unittest-break",
        "strategy": "unittest",
        "reason": reason,
        **fields,
    }
    print(json.dumps(payload, sort_keys=True), flush=True)


def print_progress(iteration):
    print(json.dumps({
        "event": "progress",
        "iteration": iteration,
    }, sort_keys=True), flush=True)


def _unittest_fixture_cursor(workflow, task, cache):
    workflow_data = getattr(workflow, "data", {})
    fixture_file = task.data.get("spiff_testFixture_file")
    if fixture_file:
        if cache.get("file") != fixture_file or cache.get("recording") is None:
            try:
                with open(fixture_file) as f:
                    cache["recording"] = json.load(f)
                cache["file"] = fixture_file
            except Exception as e:
                raise Exception(f"Failed to load test fixture from {fixture_file}: {e}") from e

        stack = cache["recording"].get("pendingTaskStack", [])
        index = workflow_data.get("spiff_testFixture_index", len(stack) - 1)
        if index < 0:
            return {
                "reason": "fixture_exhausted",
                "file": fixture_file,
                "index": index,
                "stack": stack,
            }
        if index >= len(stack):
            return {
                "reason": "fixture_index_out_of_bounds",
                "file": fixture_file,
                "index": index,
                "stack": stack,
            }
        return {
            "entry": stack[index],
            "file": fixture_file,
            "index": index,
            "stack": stack,
        }

    inline_fixture = (
        task.data.get("spiff_testFixture")
        or workflow_data.get("spiff_testFixture", {})
    )
    stack = inline_fixture.get("pendingTaskStack", [])
    if not stack:
        return {
            "reason": "missing_inline_fixture",
            "file": None,
            "index": None,
            "stack": stack,
        }
    return {
        "entry": stack[-1],
        "file": None,
        "index": len(stack) - 1,
        "stack": stack,
    }


def _consume_unittest_fixture(workflow, cursor):
    if cursor["file"]:
        workflow.data["spiff_testFixture_index"] = cursor["index"] - 1
    else:
        cursor["stack"].pop()


def _waiting_recorded_timer(workflow, entry):
    return next(
        (
            task
            for task in workflow.get_tasks(
                task_filter=TaskFilter(state=TaskState.WAITING)
            )
            if task.task_spec.bpmn_id == entry.get("id")
            and _is_timer_event_task(task)
        ),
        None,
    )


def _is_unittest_fixture_checkpoint(task):
    if task is None:
        return True
    if not task.task_spec.__class__.__name__.startswith("Custom"):
        return False
    return not (
        isinstance(task.task_spec, CustomStartEvent)
        and not isinstance(
            task.task_spec.event_definition,
            BpmnMessageEventDefinition,
        )
    )


def _replay_recorded_timer(
    workflow,
    reference_task,
    fixture_cache,
    iteration,
    diagnose_missing,
):
    cursor = _unittest_fixture_cursor(workflow, reference_task, fixture_cache)
    entry = cursor.get("entry")
    if not entry or entry.get("force_timer") is not True:
        return False, None

    timer_task = _waiting_recorded_timer(workflow, entry)
    if timer_task is None:
        if not diagnose_missing:
            return False, None
        print_unittest_break(
            "recorded_timer_not_waiting",
            iteration=iteration,
            expected_task_id=entry.get("id"),
            **(
                {
                    "fixture_file": cursor["file"],
                    "fixture_index": cursor["index"],
                }
                if cursor["file"]
                else {}
            ),
        )
        return True, None

    timer_task.data.update(entry.get("data", {}))
    _force_timer_event(timer_task)
    _consume_unittest_fixture(workflow, cursor)
    return True, timer_task


def _advance_workflow(workflow, task, strategy_name, compress_response=False, session_id=None):
    iters = 0
    lazy_loads_list = None
    fixture_cache = {"file": None, "recording": None}

    # TODO: make maxIters part of strategy, add cycle detection
    while task and iters < 5000:
        iters = iters + 1

        # Report progress every 50 iterations for UI feedback
        if iters % 50 == 0:
            print_progress(iters)

        if task.state == TaskState.STARTED:
            if not (
                isinstance(task.task_spec, CustomServiceTask)
                and task.task_spec.handle_completed_result(task)
            ):
                task.complete()
        else:
            task.run()

        # Only check for missing lazy loads if not using file-based test fixtures
        # (file fixtures preload all specs recursively, so this check is redundant and expensive)
        fixture_file = task.data.get("spiff_testFixture_file")
        if not (
            strategy_name == "unittest"
            and (fixture_file or fixture_cache["file"])
        ):
            lazy_loads_list = lazy_loads(workflow)
            if any(spec not in workflow.subprocess_specs for spec in lazy_loads_list):
                if strategy_name == "unittest":
                    print_unittest_break(
                        "missing_lazy_loads",
                        iteration=iters,
                        missing_specs=[
                            spec for spec in lazy_loads_list if spec not in workflow.subprocess_specs
                        ],
                    )
                break

        # Optimization: try searching from completed task first (fast path)
        completed_task = task
        task = next_task(workflow, TaskState.READY, completed_task)
        if not task:
            task = next_task(workflow, TaskState.READY)
        recorded_timer_error = False
        if strategy_name == "unittest":
            while True:
                reference_task = task or completed_task
                handled_timer, timer_task = _replay_recorded_timer(
                    workflow,
                    reference_task,
                    fixture_cache,
                    iters,
                    _is_unittest_fixture_checkpoint(task),
                )
                if not handled_timer:
                    break
                if timer_task is None:
                    recorded_timer_error = True
                    break
                completed_task = timer_task
                task = next_task(workflow, TaskState.READY, completed_task)
                if not task:
                    task = next_task(workflow, TaskState.READY)

        if recorded_timer_error:
            break
        if not task:
            if strategy_name == "unittest" and not workflow.completed:
                print_unittest_break(
                    "no_ready_task",
                    iteration=iters,
                    task_id=getattr(completed_task.task_spec, "bpmn_id", None),
                )
            break
        elif strategy_name == "oneAtATime" and task.task_spec.bpmn_id:
            break
        elif strategy_name == "greedy":
            if task.task_spec.__class__.__name__.startswith("Custom"):
                # Non-message start events (e.g. NoneEventDefinition) should still auto-complete
                if isinstance(task.task_spec, CustomStartEvent) and not isinstance(task.task_spec.event_definition, BpmnMessageEventDefinition):
                    pass
                else:
                    break
        elif strategy_name == "unittest":
            if task.task_spec.__class__.__name__.startswith("Custom"):
                # Non-message start events should auto-complete without a fixture
                if isinstance(task.task_spec, CustomStartEvent) and not isinstance(task.task_spec.event_definition, BpmnMessageEventDefinition):
                    pass
                else:
                    cursor = _unittest_fixture_cursor(
                        workflow,
                        task,
                        fixture_cache,
                    )
                    reason = cursor.get("reason")
                    if reason:
                        print_unittest_break(
                            reason,
                            iteration=iters,
                            task_id=task.task_spec.bpmn_id,
                            **(
                                {
                                    "fixture_file": cursor["file"],
                                    "fixture_index": cursor["index"],
                                    **(
                                        {"fixture_length": len(cursor["stack"])}
                                        if reason == "fixture_index_out_of_bounds"
                                        else {}
                                    ),
                                }
                                if cursor["file"]
                                else {}
                            ),
                        )
                        break

                    expected = cursor["entry"]
                    if task.task_spec.bpmn_id != expected["id"]:
                        print_unittest_break(
                            "fixture_task_mismatch",
                            iteration=iters,
                            task_id=task.task_spec.bpmn_id,
                            expected_task_id=expected["id"],
                            **(
                                {
                                    "fixture_file": cursor["file"],
                                    "fixture_index": cursor["index"],
                                }
                                if cursor["file"]
                                else {}
                            ),
                        )
                        break

                    task.run()
                    task.data.update(expected["data"])
                    _consume_unittest_fixture(workflow, cursor)
    return build_response(workflow, None, compress_response=compress_response, lazy_loads_result=lazy_loads_list, session_id=session_id)

def _is_timer_event_task(task):
    event_definition = getattr(task.task_spec, "event_definition", None)
    return isinstance(event_definition, TimerEventDefinition)


def _force_timer_event(task):
    if not _is_timer_event_task(task):
        raise Exception("Only waiting timer event tasks can be force-fired.")

    if task.state != TaskState.WAITING:
        raise Exception("Only waiting timer event tasks can be force-fired.")

    task._set_internal_data(event_fired=True)
    task.task_spec._update(task)


def advance_workflow(specs, state, completed_task, strategy_name, start_params, compress_response=False, session_id=None, jump_to_step_idx=None, *, dmn_approvals=None, cancelled=None):
    # If jumping to a specific step, restore state from step history cache
    if jump_to_step_idx is not None:
        steps = _step_history_cache.get(session_id, ())
        if 0 <= jump_to_step_idx < len(steps) and steps[jump_to_step_idx] is not None:
            state = steps[jump_to_step_idx]
        elif not state and (dmn_approvals or getattr(_workflow_cache.get(session_id), "_runner_has_dmn", False)):
            raise ValueError("The saved workflow step is unavailable")

    start_data = dict(start_params.get("data", {})) if start_params else {}
    workflow = hydrate_workflow(specs, state, session_id=session_id, dmn_approvals=dmn_approvals, cancelled=cancelled)
    if _EXTERNAL_CONTEXT_KEY in start_data:
        workflow.script_engine.external_context = start_data.pop(_EXTERNAL_CONTEXT_KEY, {})
    if state == {} and start_params:
        for task in workflow.get_tasks(task_filter=TaskFilter(state=TaskState.READY, spec_name="Start")):
            task.data.update(start_data)
            break

    try:
        if completed_task:
            task = workflow.get_task_from_id(uuid.UUID(completed_task["id"]))
            if completed_task.get("force_timer"):
                _force_timer_event(task)
            elif task.state == TaskState.WAITING and _is_timer_event_task(task):
                raise Exception("Waiting timer event tasks require force_timer to be force-fired.")
            if "data" in completed_task:
                task.data.update(completed_task["data"])
        else:
            task = next_task(workflow, TaskState.READY)

        return _advance_workflow(workflow, task, strategy_name, compress_response=compress_response, session_id=session_id)
    except Exception as e:
        try:
            return build_response(workflow, e, compress_response=compress_response, session_id=session_id)
        except Exception:
            return json.dumps({"status": "error", "message": f"{e}"})

def get_tasks(workflow, task_filter):
    tasks = workflow.get_tasks(task_filter=task_filter)
    spec_keys = set([
        "name", "description", "manual", "bpmn_id", "bpmn_name",
        "lane", "documentation", "extensions", "typename",
        "result_variable", "spec", "event_definition",
    ])

    return [{
        "id": str(t.id),
        "data": t.data,
        "bpmn_process_id": t.workflow.spec.name,
        "state": t.state,
        "task_spec": {
            k: v for k, v in serializer.to_dict(t.task_spec).items() if k in spec_keys
        },
    } for t in tasks]
    
def get_state(workflow, compress=False):
    """Get workflow state, optionally compressed with gzip.

    Args:
        workflow: The workflow to serialize
        compress: If True, return base64-encoded gzip-compressed string. If False, return dict.

    Returns:
        str (base64-encoded compressed, if compress=True) or dict (if compress=False)
    """
    state = serializer.to_dict(workflow)
    if not getattr(workflow, "_runner_has_dmn", False):
        state.pop("spec")
        state.pop("subprocess_specs")

    if compress:
        json_str = json.dumps(state, cls=SpiffJsonEncoder)
        compressed = gzip.compress(json_str.encode('utf-8'))
        # Base64 encode for JSON serialization
        return base64.b64encode(compressed).decode('ascii')

    return state

def get_minimal_state(workflow):
    """Get minimal state needed for diagram coloring (task_spec and state only).

    Args:
        workflow: The workflow to extract state from

    Returns:
        dict with tasks and subprocesses containing only {task_spec, state} fields
    """
    # Extract minimal task info: just task_spec ID and state
    tasks = {
        str(task.id): {
            "task_spec": task.task_spec.name,
            "state": task.state
        }
        for task in workflow.get_tasks()
    }

    # Extract minimal subprocess info
    subprocesses = {}
    for name, subprocess in workflow.subprocesses.items():
        # name might be a UUID, convert to string for JSON serialization
        subprocesses[str(name)] = {
            "spec": subprocess.spec.name,
            "tasks": {
                str(task.id): {
                    "task_spec": task.task_spec.name,
                    "state": task.state
                }
                for task in subprocess.get_tasks()
            }
        }

    return {
        "tasks": tasks,
        "subprocesses": subprocesses
    }

def build_response(workflow, e, compress_response=False, lazy_loads_result=None, session_id=None):
    """Build response with workflow state.

    Args:
        workflow: The workflow instance
        e: Exception if error occurred, None otherwise
        compress_response: If True, compress entire response with gzip
        lazy_loads_result: Optional pre-computed lazy_loads list. If None, will be computed.
        session_id: Optional session ID for caching step history

    Returns:
        JSON string with response data (or base64-encoded gzip if compress_response=True)
    """
    completed = workflow.completed

    if e is None:
        response = { "status": "ok", "completed": completed }
    else:
        response = {
            "status": "error",
            "message": f"{e}",
            "error_tasks": get_tasks(workflow, TaskFilter(TaskState.ERROR)),
        }

        if isinstance(e, WorkflowTaskException):
            response["line_number"] = e.line_number
            response["offset"] = e.offset
            response["error_line"] = e.error_line

    if completed:
        response["result"] = workflow.data
    else:
        response["pending_tasks"] = get_tasks(
            workflow,
            TaskFilter(TaskState.STARTED | TaskState.READY | TaskState.WAITING),
        )
        response["lazy_loads"] = lazy_loads_result if lazy_loads_result is not None else lazy_loads(workflow)

    # Return minimal state (for diagram coloring) and step_idx (for navigation)
    # A cold worker needs the original definitions to tell which subprocesses are new.
    missing = any(name not in workflow.subprocess_specs for name in response.get("lazy_loads", ()))
    full_state = serializer.to_dict(workflow) if getattr(workflow, "_runner_has_dmn", False) or missing else None
    response["state"] = full_state if full_state is not None else get_minimal_state(workflow)

    # Cache full state in Python for jump/state surgery operations
    if session_id:
        if session_id not in _step_history_cache:
            _step_history_cache[session_id] = []

        # Store full state in cache
        _step_history_cache[session_id].append(full_state if full_state is not None else get_state(workflow))

        # Cap step history at 64 steps - replace oldest entries with None to reduce memory
        STEP_HISTORY_CAP = 64
        steps = _step_history_cache[session_id]
        if len(steps) > STEP_HISTORY_CAP:
            # On step 64, step 0 becomes None (keeping array size intact for jump indices)
            steps[len(steps) - STEP_HISTORY_CAP - 1] = None

        # Return step index instead of full state
        response["step_idx"] = len(_step_history_cache[session_id]) - 1
    
    json_str = json.dumps(response, cls=SpiffJsonEncoder)
    
    if compress_response:
        compressed = gzip.compress(json_str.encode('utf-8'))
        # Return base64-encoded compressed data with marker prefix
        return "gz:" + base64.b64encode(compressed).decode('ascii')
    
    return json_str

def truncate_step_history(session_id, step_idx):
    """Truncate step history cache to a specific step index.

    Args:
        session_id: Session ID
        step_idx: Step index to truncate to (inclusive)

    Returns:
        Number of steps removed
    """
    global _step_history_cache
    if session_id and session_id in _step_history_cache:
        steps = _step_history_cache[session_id]
        if step_idx is not None and 0 <= step_idx < len(steps):
            removed = len(steps) - step_idx - 1
            _step_history_cache[session_id] = steps[:step_idx + 1]
            return removed
    return 0

def clear_workflow_cache(session_id=None):
    """Clear cached workflows and step history.

    Args:
        session_id: Optional session ID. If provided, only clear that session.
                   If None, clear all cached workflows and steps.

    Returns:
        Number of entries cleared
    """
    import gc
    global _workflow_cache, _step_history_cache
    if session_id:
        count = 0
        if session_id in _workflow_cache:
            del _workflow_cache[session_id]
            count += 1
        if session_id in _step_history_cache:
            del _step_history_cache[session_id]
            count += 1
        # Force garbage collection to free memory immediately
        gc.collect()
        return count
    else:
        count = len(_workflow_cache) + len(_step_history_cache)
        _workflow_cache.clear()
        _step_history_cache.clear()
        # Force garbage collection to free memory immediately
        gc.collect()
        return count
