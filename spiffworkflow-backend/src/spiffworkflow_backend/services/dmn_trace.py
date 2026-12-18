"""Short-lived, source-free DMN diagnostics for operators."""

import json
from hashlib import sha256

import redis
from flask import current_app

from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_instance_event import ProcessInstanceEventModel


def trace_key(event: ProcessInstanceEventModel, namespace: str) -> str:
    installation = sha256(namespace.encode()).hexdigest()
    return f"dmn:trace:{installation}:{event.process_instance_id}:{event.task_guid}:{event.id}"


def decision_trace(event: ProcessInstanceEventModel, frames: list[str] | None = None) -> list[str]:
    """Save or retrieve a trace. Diagnostics must never block recording the original failure."""
    ttl = current_app.config.get("SPIFFWORKFLOW_BACKEND_DMN_TRACE_TTL_SECONDS", 0)
    url = current_app.config.get("SPIFFWORKFLOW_BACKEND_CELERY_RESULT_BACKEND") or ""
    # Cloned installations can share both a backend URL and event identities.
    namespace = (current_app.config.get("SPIFFWORKFLOW_BACKEND_DMN_TRACE_NAMESPACE") or "").strip()
    if ttl <= 0 or not namespace or not url.startswith(("redis://", "rediss://")):
        return []
    if frames is not None and not event.id:
        # Use the database identity. A float timestamp can round differently
        # when PostgreSQL stores it as DECIMAL, and a task can fail more than once.
        db.session.flush([event])
    key = trace_key(event, namespace)
    try:
        with redis.Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1) as client:
            if frames is not None:
                client.set(key, json.dumps(frames), ex=ttl)
            else:
                value = client.get(key)
                if isinstance(value, bytes):
                    return list(json.loads(value))
    except (redis.RedisError, ValueError, TypeError):
        current_app.logger.warning("DMN trace storage unavailable")
    return []
