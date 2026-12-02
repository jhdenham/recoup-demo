from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings read from the environment (and a local .env file)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://recoup:recoup@localhost:5432/recoup"
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    case_api_base_url: str = "http://localhost:8000"
    stripe_webhook_secret: str = ""
    # Path to the Case API contract; blank means openapi.yaml at the repository root.
    openapi_path: str = ""
