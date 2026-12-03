from pydantic_settings import BaseSettings, SettingsConfigDict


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
    case_api_base_url: str = "http://localhost:8000"
    # The worker's bearer token for the Case API (prototype auth: `dev-<persona>`).
    worker_api_token: str = "dev-worker"
    # Seconds in a policy "day" when the workflow sets timers: 10 makes "7 days" 70 seconds.
    demo_day_seconds: float = 86400.0
    # Slack incoming webhook for owner alerts; blank means timeline only.
    slack_webhook_url: str = ""
    # The gateway's bearer token for the Case API (prototype auth: `dev-<persona>`).
    gateway_api_token: str = "dev-gateway"
    # Signing secret for Stripe webhooks; blank means the gateway rejects every Stripe event.
    stripe_webhook_secret: str = ""
    # Path to the Case API contract; blank means openapi.yaml at the repository root.
    openapi_path: str = ""
