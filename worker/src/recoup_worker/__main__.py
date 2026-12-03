"""Run the Temporal worker: python -m recoup_worker

The worker only makes outbound connections (to Temporal, the Case API and, if set, a
Slack webhook). It opens no ports and has no database access.
"""

import asyncio
import logging

from temporalio.client import Client
from temporalio.worker import Worker

from recoup_shared.settings import Settings
from recoup_shared.workflow_contract import TASK_QUEUE

from .activities import RecoveryActivities
from .case_api import CaseApi
from .payments import FakePaymentProvider
from .workflows import RecoveryWorkflow


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings()
    client = await Client.connect(settings.temporal_address, namespace=settings.temporal_namespace)
    api = CaseApi.from_settings(settings)
    activities = RecoveryActivities(api, FakePaymentProvider(), settings)
    worker = Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=[RecoveryWorkflow],
        activities=activities.all(),
    )
    logging.getLogger(__name__).info(
        "Worker started: polling task queue %r on %s", TASK_QUEUE, settings.temporal_address
    )
    try:
        await worker.run()
    finally:
        await api.aclose()


if __name__ == "__main__":
    asyncio.run(main())
