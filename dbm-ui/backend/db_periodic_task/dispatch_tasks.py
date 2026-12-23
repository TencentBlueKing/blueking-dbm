# -*- coding: utf-8 -*-
"""DispatchTask implementations owned by ``db_periodic_task`` outside ``local_tasks``.

Discovered via ``ensure_tasks_loaded()`` (which imports ``settings.CELERY_IMPORTS``
and runs ``autodiscover_modules("dispatch_tasks")``).

Convention:
- Tasks defined under ``local_tasks/`` are already loaded through ``CELERY_IMPORTS``
  (``backend.db_periodic_task.local_tasks``) and MUST NOT be imported here, so this
  module stays DB-free at import time and satisfies the ``language_finder`` CI check.
- Standalone tasks defined outside ``local_tasks/`` (preferred for new tasks) are
  exported in their owning app's ``<app>/dispatch_tasks.py``, mirroring
  ``<app>/dispatch_queues.py``.
"""

from backend.db_periodic_task.clb_snapshot.task import ClbSnapshotTask
from backend.db_periodic_task.dispatch.dummy import DummyTask

__all__ = [
    "ClbSnapshotTask",
    "DummyTask",
]
