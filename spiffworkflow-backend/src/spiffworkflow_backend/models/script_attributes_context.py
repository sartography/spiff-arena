from dataclasses import dataclass

from SpiffWorkflow.task import Task as SpiffTask  # type: ignore


@dataclass
class ScriptAttributesContext:
    task: SpiffTask | None
    environment_identifier: str
    process_instance_id: int | None
    process_model_identifier: str | None
    # set when there is no real process instance (model tests), so links do not look one up
    external_process_instance_id: int | str | None = None
