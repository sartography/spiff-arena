"""External process instance ids.

When SPIFFWORKFLOW_BACKEND_HIDE_NUMERIC_PROCESS_INSTANCE_IDS is on, the API names a process instance by
process_instance.guid instead of its numeric primary key:
- path and query params named process_instance_id take the guid; numeric values are rejected.
- responses carry the guid where they used to carry the numeric id.
Internally (database, engine, background jobs) the numeric id stays.
"""

import functools
import inspect
import re
import uuid
from collections.abc import Callable
from collections.abc import Iterable
from typing import Any

from connexion.utils import get_function_from_name
from flask import g
from flask import has_request_context
from sqlalchemy import bindparam
from sqlalchemy import select
from sqlalchemy import update

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel

PARAMETER_NAME = "process_instance_id"
MODEL_PARAMETER_NAME = "modified_process_model_identifier"
_DIGITS = re.compile(r"^[0-9]+$")
# handlers that take process_instance_id but must not resolve it.
# login only passes it through to the frontend, and a stale value must not block logging in.
_HANDLERS_NOT_RESOLVED = {"spiffworkflow_backend.routes.authentication_controller.login"}


def _not_found(value: Any) -> ApiError:
    return ApiError(
        error_code="process_instance_cannot_be_found",
        message=f"Process instance cannot be found: {value}",
        status_code=404,
    )


class ProcessInstanceExternalIdService:
    @classmethod
    def enabled(cls) -> bool:
        return ProcessInstanceModel.numeric_ids_hidden()

    @classmethod
    def external_id_for(cls, process_instance_id: int | None) -> int | str | None:
        """The id the API shows, for when only the numeric id is at hand (see ProcessInstanceModel.external_id).

        None for an unknown id or a row with no guid yet: never the numeric id when enabled.
        """
        if process_instance_id is None or not cls.enabled():
            return process_instance_id
        return cls.external_ids_for([process_instance_id]).get(process_instance_id)

    @classmethod
    def external_id_for_url(cls, process_instance_id: int | None) -> int | str | None:
        """external_id_for, for links we hand out (task links, connector callbacks).

        These run inside the engine, so a row the backfill has not reached gets its guid here instead of
        failing the task. It is saved with the engine's transaction, like the rest of the task's work.
        This is a fallback only: a parallel step runs in its own session, which is rolled back, so its link
        can point at a guid that was not saved. Finish the backfill before enabling.
        """
        external_id = cls.external_id_for(process_instance_id)
        if external_id is not None or process_instance_id is None:
            return external_id
        table = ProcessInstanceModel.__table__
        guid = str(uuid.uuid4())
        result = db.session.execute(
            update(table).where(table.c.id == process_instance_id).where(table.c.guid.is_(None)).values(guid=guid)
        )
        if result.rowcount != 1:
            # someone else (the backfill) gave it one first. read it with a locking read: a plain read could
            # still see the old snapshot (mysql repeatable read).
            guid = db.session.execute(
                select(table.c.guid).where(table.c.id == process_instance_id).with_for_update()
            ).scalar_one_or_none()
            if guid is None:
                raise _not_found(process_instance_id)
        if has_request_context():  # type: ignore[no-untyped-call]
            g.setdefault("external_process_instance_ids", {})[process_instance_id] = guid
        return guid

    @classmethod
    def external_ids_for(cls, process_instance_ids: Iterable[int | None]) -> dict[int, int | str]:
        """Map numeric ids to external ids in one query. Unknown ids, and rows with no guid yet, are left out.

        Results, misses included, are cached for the request. List handlers call this up front so the JSON
        provider's per-object lookups (replace_id_in_serialized_object) cost no queries.
        """
        ids = {i for i in process_instance_ids if i is not None}
        if not cls.enabled():
            return {i: i for i in ids}
        cache: dict[int, str | None] = {}
        if has_request_context():  # type: ignore[no-untyped-call]
            cache = g.setdefault("external_process_instance_ids", {})
        missing = ids - cache.keys()
        if missing:
            for i in missing:
                cache[i] = None
            rows = db.session.execute(
                select(ProcessInstanceModel.id, ProcessInstanceModel.guid).where(ProcessInstanceModel.id.in_(missing))  # type: ignore
            ).all()
            for row_id, guid in rows:
                if guid is None:
                    ProcessInstanceModel.warn_missing_guid(row_id)
                cache[row_id] = guid
        result: dict[int, int | str] = {}
        for i in ids:
            guid = cache.get(i)
            if guid is not None:
                result[i] = guid
        return result

    @classmethod
    def prefetch_external_ids(cls, process_instance_ids: Iterable[int | None]) -> None:
        """Look up the external ids of a page of rows in one query, before the JSON provider needs them."""
        if cls.enabled():
            cls.external_ids_for(process_instance_ids)

    @classmethod
    def replace_id_in_serialized_object(cls, serialized: Any) -> Any:
        """For the JSON provider: a model, dataclass or row that it turned into a dict carries the external id.

        Dicts that handlers build themselves do not pass through here; they use ProcessInstanceModel.external_id.
        """
        if not cls.enabled() or not isinstance(serialized, dict):
            return serialized
        value = serialized.get(PARAMETER_NAME)
        if isinstance(value, int) and not isinstance(value, bool):
            serialized[PARAMETER_NAME] = cls.external_id_for(value)
        return serialized

    @classmethod
    def backfill_guids(cls, batch_size: int = 1000, on_batch: Callable[[int], None] | None = None) -> int:
        """Give every row that has no guid one. Returns how many rows it updated.

        One short transaction per batch. Safe to stop and rerun, and safe while the app is serving:
        a row only gets a guid if it still has none. on_batch gets the running total after each batch.
        """
        if batch_size < 1:
            raise ValueError(f"batch_size must be at least 1, got {batch_size}")
        table = ProcessInstanceModel.__table__
        updated = 0
        while True:
            ids = (
                db.session.execute(select(table.c.id).where(table.c.guid.is_(None)).order_by(table.c.id).limit(batch_size))
                .scalars()
                .all()
            )
            if not ids:
                return updated
            result = db.session.execute(
                update(table)
                .where(table.c.id == bindparam("b_id"))
                .where(table.c.guid.is_(None))
                .values(guid=bindparam("b_guid")),
                [{"b_id": i, "b_guid": str(uuid.uuid4())} for i in ids],
            )
            db.session.commit()
            updated += result.rowcount
            if on_batch is not None:
                on_batch(updated)

    @classmethod
    def internal_id(cls, value: Any) -> int:
        """Turn a process_instance_id from a request into the numeric id. Raises 404 if it names nothing."""
        if isinstance(value, int) and not isinstance(value, bool):
            value = str(value)
        if not isinstance(value, str):
            raise _not_found(value)
        if not cls.enabled():
            if not _DIGITS.match(value):
                raise _not_found(value)
            return int(value)

        try:
            # only the canonical form, so one instance has exactly one url
            canonical = str(uuid.UUID(value))
        except ValueError as exception:
            raise _not_found(value) from exception
        if canonical != value:
            raise _not_found(value)
        process_instance_id: int | None = db.session.execute(
            select(ProcessInstanceModel.id).where(ProcessInstanceModel.guid == value)
        ).scalar_one_or_none()
        if process_instance_id is None:
            raise _not_found(value)
        # later lookups in this request, such as error messages, then need no query
        if has_request_context():  # type: ignore[no-untyped-call]
            g.setdefault("external_process_instance_ids", {})[process_instance_id] = value
        return process_instance_id


def external_process_instance_id(process_instance_id: int | None) -> int | str | None:
    """Short form of ProcessInstanceExternalIdService.external_id_for, for messages."""
    return ProcessInstanceExternalIdService.external_id_for(process_instance_id)


def _assert_instance_belongs_to_model(process_instance_id: int, modified_process_model_identifier: str, value: Any) -> None:
    """Permissions are granted on the model path, so the instance must belong to that model.

    Otherwise a path like /process-instances/reports/<guid> (reports permissions) could act on any instance.
    """
    process_model_identifier = db.session.execute(
        select(ProcessInstanceModel.process_model_identifier).where(ProcessInstanceModel.id == process_instance_id)  # type: ignore
    ).scalar_one_or_none()
    if process_model_identifier is None or process_model_identifier.replace("/", ":") != modified_process_model_identifier:
        raise _not_found(value)


def _wrap_with_process_instance_id_resolution(function: Callable) -> Callable:
    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        value = kwargs.get(PARAMETER_NAME)
        if value is not None:
            kwargs[PARAMETER_NAME] = ProcessInstanceExternalIdService.internal_id(value)
            if ProcessInstanceExternalIdService.enabled() and MODEL_PARAMETER_NAME in kwargs:
                _assert_instance_belongs_to_model(kwargs[PARAMETER_NAME], kwargs[MODEL_PARAMETER_NAME], value)
        return function(*args, **kwargs)

    return wrapper


def resolve_handler(operation_id: str) -> Callable:
    """Find an api.yml operation's handler. Handlers that take a process_instance_id argument get a wrapper.

    The wrapper turns the request's value (numeric id, or guid when numeric ids are hidden) into the numeric
    id before the handler runs, so handlers and everything below them keep working with integers.
    api.yml declares these params as strings so a guid can reach the wrapper.
    functools.wraps keeps the function's module and name, which the auth exclusion lists match on.
    """
    function: Callable = get_function_from_name(operation_id)
    if PARAMETER_NAME in inspect.signature(function).parameters and operation_id not in _HANDLERS_NOT_RESOLVED:
        return _wrap_with_process_instance_id_resolution(function)
    return function
