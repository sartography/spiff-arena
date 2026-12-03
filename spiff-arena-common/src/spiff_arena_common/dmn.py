"""Decision approvals supplied by the host, independently of workspace files and saved state."""

from dataclasses import dataclass
from functools import partial
from hashlib import sha256

from SpiffWorkflow.bpmn.serializer.workflow import BpmnWorkflowSerializer
from SpiffWorkflow.bpmn.specs.mixins.multiinstance_task import LoopTask
from SpiffWorkflow.dmn.engine.standards import StandardsDecision
from SpiffWorkflow.spiff.parser.process import SpiffBpmnParser
from SpiffWorkflow.spiff.serializer.task_spec import BusinessRuleTaskConverter
from SpiffWorkflow.spiff.specs.defaults import BusinessRuleTask


@dataclass(frozen=True)
class _Binding:
    reference: str
    digest: str
    decision: StandardsDecision


class _ReviewedTaskConverter(BusinessRuleTaskConverter):
    def __init__(self, *args, bindings, **kwargs):
        # SpiffWorkflow uses the BPMN ID for a loop wrapper and this name for its executable child.
        self.bindings = dict(bindings)
        self.bindings.update({(process, f"{task} [child]"): value for (process, task), value in bindings.items()})
        super().__init__(*args, standards_decisions={key: b.decision for key, b in self.bindings.items()}, **kwargs)

    def to_dict(self, spec):
        result = super().to_dict(spec)
        binding = self.bindings.get((spec._wf_spec.name, spec.name))
        if binding is not None:
            result["dmn_revision"] = binding.digest
        return result

    def from_dict(self, dct):
        attrs = dct.copy()
        binding = self.bindings.get((attrs["wf_spec"].name, attrs["name"]))
        if attrs.pop("dmn_revision", None) != (binding.digest if binding else None):
            raise ValueError("Decision snapshot does not match its approved revision")
        return super().from_dict(attrs)


class DmnApprovals:
    """Compile a reviewer's saved DMN XML once for a project. Never construct from a workflow snapshot."""

    def __init__(self, records, *, cancelled=None):
        from .runner import SPIFF_CONFIG

        self.bindings = {}
        for record in records:
            process, task, ref = (record[field] for field in ("process", "task", "decision"))
            if not all(isinstance(value, str) and value for value in (process, task, ref)):
                raise ValueError("A DMN approval requires a process, task and decision ID")
            key = (process, task)
            if key in self.bindings:
                raise ValueError(f"Duplicate DMN approval for {process}/{task}")
            xml = record["xml"].encode("utf-8")
            digest = sha256(xml).hexdigest()
            if digest != record["sha256"]:
                raise ValueError(f"Approved DMN XML does not match the digest for {process}/{task}")
            path = record["output_path"]
            if not isinstance(path, list):
                raise ValueError("The approved DMN output path must be a list of keys")
            parser = SpiffBpmnParser()
            parser.add_dmn_str(xml)
            decision = parser.bind_dmn(ref.rsplit("#", 1)[-1], tuple(path), cancelled=cancelled)
            self.bindings[key] = _Binding(ref, digest, decision)

        config = SPIFF_CONFIG.copy()
        config[BusinessRuleTask] = partial(_ReviewedTaskConverter, bindings=self.bindings)
        self.serializer = BpmnWorkflowSerializer(BpmnWorkflowSerializer.configure(config))

    def profiles(self, specs):
        """Describe the approvals actually used by these process specs, including their write paths."""
        profiles = []
        approved_tasks = set()
        by_name = {spec.name: spec for spec in specs}
        for (process, task), binding in sorted(self.bindings.items()):
            if process not in by_name:
                continue
            tasks = by_name[process].task_specs
            effective = tasks.get(task)
            if isinstance(effective, LoopTask):
                effective = tasks.get(effective.task_spec)
            if getattr(effective, "dmnEngine", None) is not binding.decision:
                raise ValueError(f"Missing approved Business Rule Task {process}/{task}")
            approved_tasks.add(effective)
            profiles.append(dict(profile="standards", process=process, task=task, decision=binding.reference,
                                 sha256=binding.digest, output_path=list(binding.decision.output_path)))
        for spec in by_name.values():
            for task in spec.task_specs.values():
                if isinstance(getattr(task, "dmnEngine", None), StandardsDecision) and task not in approved_tasks:
                    raise ValueError("Decision is outside its approved Business Rule Task")
        return profiles
