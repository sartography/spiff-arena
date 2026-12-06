"""Reviewer settings for starting a workflow with standards-profile decisions."""

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256

from SpiffWorkflow.bpmn.specs.mixins.multiinstance_task import LoopTask
from SpiffWorkflow.dmn.engine.standards import StandardsDecision
from SpiffWorkflow.dmn.parser.BpmnDmnParser import BpmnDmnParser


@dataclass(frozen=True)
class _Binding:
    reference: str
    xml: str
    output_path: tuple
    result_format: str
    catalog: dict


class DmnApprovals:
    def __init__(self, records):
        self.bindings = {}
        self.import_namespaces = set()
        for record in records:
            process, task, ref = (record[field] for field in ("process", "task", "decision"))
            if not all(isinstance(value, str) and value for value in (process, task, ref)):
                raise ValueError("A DMN approval requires a process, task and decision ID")
            key = (process, task)
            if key in self.bindings:
                raise ValueError(f"Duplicate DMN approval for {process}/{task}")
            xml = record["xml"]
            if sha256(xml.encode("utf-8")).hexdigest() != record["sha256"]:
                raise ValueError(f"Approved DMN XML does not match the digest for {process}/{task}")
            if not isinstance(record["output_path"], list):
                raise ValueError("The approved DMN output path must be a list of keys")
            result_format = record.get("result_format", "json")
            if result_format not in ("json", "typed"):
                raise ValueError(f"Unsupported DMN result format {result_format!r}")
            catalog = record.get("catalog", {})
            if not isinstance(catalog, dict) or not all(isinstance(ns, str) and ns for ns in catalog):
                raise ValueError("A DMN catalog must map model namespaces to approved local revisions")
            if catalog and not hasattr(BpmnDmnParser, "bind_dmn_service"):
                raise ValueError("This SpiffWorkflow release does not support approved DMN imports")
            self.bindings[key] = _Binding(ref, xml, tuple(record["output_path"]), result_format, deepcopy(catalog))
            self.import_namespaces.update(catalog)

    def check_start(self, specs):
        """Check the actual definitions, including cached specs built before the settings changed."""
        for spec in specs:
            approved = set()
            for (process, name), binding in self.bindings.items():
                if process != spec.name:
                    continue
                task = spec.task_specs.get(name)
                if isinstance(task, LoopTask):
                    task = spec.task_specs.get(task.task_spec)
                engine = getattr(task, "dmnEngine", None)
                if not isinstance(engine, StandardsDecision):
                    raise ValueError(f"Missing approved Business Rule Task {process}/{name}")
                definition = engine.definition
                qualifier, _, decision = binding.reference.rpartition("#")
                if (definition.decision_id != decision or definition.source.xml != binding.xml
                        or engine.output_path != binding.output_path or engine.result_format != binding.result_format
                        or qualifier and qualifier not in (definition.model_namespace, definition.source.filename)):
                    raise ValueError(f"Decision does not match the approved revision for {process}/{name}")
                graph = getattr(engine, "model_graph", None)
                if graph is not None:
                    graph.check_approval(binding.catalog)
                approved.add(task)
            for task in spec.task_specs.values():
                if isinstance(getattr(task, "dmnEngine", None), StandardsDecision) and task not in approved:
                    raise ValueError(f"Missing DMN approval for {spec.name}/{task.name}")
