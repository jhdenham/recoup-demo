"""Run the Case API and the event gateway in one process.

    uv run uvicorn combined:app --app-dir deploy

The gateway still calls the Case API through its HTTP client, so splitting
them into separate deployments is a configuration change, not a code change.
"""

from fastapi import FastAPI

from recoup_cases.main import app as cases_app
from recoup_gateway.main import app as gateway_app

app = FastAPI(title="Recoup (combined)")
app.mount("/gateway", gateway_app)
app.mount("/", cases_app)
