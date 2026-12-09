"""Config for public process instance ids. No model imports, so models can use it."""

from flask import current_app
from flask import has_app_context

CONFIG_KEY = "SPIFFWORKFLOW_BACKEND_HIDE_NUMERIC_PROCESS_INSTANCE_IDS"


def numeric_process_instance_ids_hidden() -> bool:
    if not has_app_context():  # type: ignore[no-untyped-call]
        return False
    return bool(current_app.config.get(CONFIG_KEY))


# warn once per process instance per process, not on every request that shows it
_warned_ids: set[int] = set()


def warn_missing_guid(process_instance_id: int) -> None:
    if process_instance_id in _warned_ids:
        return
    _warned_ids.add(process_instance_id)
    current_app.logger.warning(
        f"{CONFIG_KEY} is on but process instance {process_instance_id} has no guid,"
        " so the API shows no id for it. Run bin/backfill_process_instance_guids.py."
    )
