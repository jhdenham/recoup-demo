"""Run the Temporal worker: python -m recoup_worker"""

import asyncio

from temporalio.client import Client
from temporalio.worker import Worker

from recoup_shared.settings import Settings

TASK_QUEUE = "recovery"


async def main() -> None:
    settings = Settings()
    client = await Client.connect(settings.temporal_address, namespace=settings.temporal_namespace)
    # Workflows and activities are registered here as they are built.
    worker = Worker(client, task_queue=TASK_QUEUE, workflows=[], activities=[])
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
