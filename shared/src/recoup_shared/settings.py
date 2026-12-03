from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelPrice(BaseModel):
    """A model's prices per million tokens, in USD."""

    input: float = Field(gt=0)
    output: float = Field(gt=0)


class Settings(BaseSettings):
    """Settings read from the environment (and a local .env file)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://recoup:recoup@localhost:5432/recoup"
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    # How long the Case API waits for Temporal at startup (and for a workflow query) before
    # carrying on without it.
    temporal_timeout_seconds: float = 3.0
    # How long a person's action waits for the workflow's Update to be applied.
    temporal_update_timeout_seconds: float = 10.0
    # Share of customers (0-100) whose cases are holdouts: no automated recovery, for comparison.
    holdout_percent: float = 0.0
    # Days before the newest fact of each type is stale in the customer snapshot; 0 means
    # never stale (payments are events, not readings, so they don't go stale by default).
    stale_after_days_usage_daily: int = 3
    stale_after_days_account: int = 45
    stale_after_days_support: int = 7
    stale_after_days_payment: int = 0

    case_api_base_url: str = "http://localhost:8000"
    # The worker's bearer token for the Case API (prototype auth: `dev-<persona>`).
    worker_api_token: str = "dev-worker"
    # Seconds in a policy "day" when the workflow sets timers: 10 makes "7 days" 70 seconds.
    demo_day_seconds: float = 86400.0
    # Slack incoming webhook for owner alerts; blank means timeline only.
    slack_webhook_url: str = ""
    # The case assessment's LLM, behind the worker's adapter layer (`recoup_worker.llm`).
    # Blank provider (or a blank key for it) means rules only: no model is called.
    llm_provider: str = ""  # "openai"
    llm_model: str = "gpt-6-luna"
    # Seconds to wait for the model before falling back to rules.
    llm_timeout_seconds: float = 20.0
    # Prices per million tokens (USD) by `provider:model`, as JSON, e.g.
    # {"openai:gpt-6-luna": {"input": 0.10, "output": 0.50}}. Each call's cost is stored with
    # the prices used, so it stays right when prices change. A model with no entry gets no
    # cost (tokens are still recorded); there is deliberately no default price.
    llm_prices_per_mtok: dict[str, ModelPrice] = {}
    openai_api_key: str = ""
    # The gateway's bearer token for the Case API (prototype auth: `dev-<persona>`).
    gateway_api_token: str = "dev-gateway"
    # Signing secret for Stripe webhooks; blank means the gateway rejects every Stripe event.
    stripe_webhook_secret: str = ""
    # Path to the Case API contract; blank means openapi.yaml at the repository root.
    openapi_path: str = ""

    def stale_after_days(self) -> dict[str, int]:
        """Staleness limits in days by fact type, for the types that have one."""
        limits = {
            "usage_daily": self.stale_after_days_usage_daily,
            "account": self.stale_after_days_account,
            "support": self.stale_after_days_support,
            "payment": self.stale_after_days_payment,
        }
        return {fact_type: days for fact_type, days in limits.items() if days > 0}
