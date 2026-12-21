"""Where the chain backends are: environment variables and, for db-sync, the tool's .env file."""

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


class DbSyncSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DBSYNC_", env_file=ENV_FILE, extra="ignore")

    host: str = "localhost"
    port: int = 5432
    name: str = "cexplorer"
    user: str = "readonly"
    password: str = ""


class PhoenixSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PHOENIX_", env_file=ENV_FILE, extra="ignore")

    url: str = ""
    campaign_id: str = ""
    token: SecretStr = SecretStr("")  # for `publish` only; never printed or logged


class YaciSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="YACI_")

    url: str = ""
    project_id: str = ""
