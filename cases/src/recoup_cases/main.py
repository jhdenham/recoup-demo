from fastapi import FastAPI

from .problems import install_problem_handling
from .stubs import load_spec, register_stub_routes

app = FastAPI(title="Recoup Case API", version="0.1.0")
install_problem_handling(app)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "cases"}


# Real routes above. Everything in openapi.yaml without one gets a stub (or a 501 if planned).
register_stub_routes(app, load_spec())
