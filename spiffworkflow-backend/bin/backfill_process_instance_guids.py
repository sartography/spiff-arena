"""Give process instances that predate the guid column a guid.

Run this before turning on SPIFFWORKFLOW_BACKEND_HIDE_NUMERIC_PROCESS_INSTANCE_IDS. It is safe to run while
the app serves requests, to stop, and to rerun. Run it again after every app server and worker runs a version
that sets the guid on new rows, so rows that older versions wrote get one too.

    uv run python bin/backfill_process_instance_guids.py [batch_size]
"""

import sys
import time

from spiffworkflow_backend import create_app
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.process_instance import ProcessInstanceModel
from spiffworkflow_backend.services.process_instance_external_id_service import ProcessInstanceExternalIdService

MAX_BATCH_SIZE = 10000


def main(batch_size: int) -> None:
    app = create_app()
    with app.app.app_context():
        start = time.time()
        total = ProcessInstanceExternalIdService.backfill_guids(
            batch_size=batch_size,
            on_batch=lambda updated: print(
                f"gave {updated} process instances a guid so far ({time.time() - start:.0f}s)", flush=True
            ),
        )
        remaining = db.session.query(ProcessInstanceModel).filter(ProcessInstanceModel.guid.is_(None)).count()
        print(f"done: gave {total} process instances a guid. rows still without one: {remaining}")
        if remaining:
            sys.exit(1)


if __name__ == "__main__":
    argument = sys.argv[1] if len(sys.argv) > 1 else "1000"
    if not argument.isdigit() or not 1 <= int(argument) <= MAX_BATCH_SIZE:
        sys.exit(f"batch_size must be a number from 1 to {MAX_BATCH_SIZE}, got {argument}")
    main(int(argument))
