from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    DATABASE_URL: str = "sqlite+aiosqlite:///./timetabler.db"
    SECRET_KEY: str = "change_me_generate_with_python_secrets_token_hex_32"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    SOLVER_TIME_LIMIT_SECONDS: int = 120
    SA_INITIAL_TEMP: float = 500.0
    SA_COOLING_RATE: float = 0.995
    SA_MAX_ITERATIONS: int = 50000
    LOG_LEVEL: str = "INFO"
    APP_VERSION: str = "1.0.0"
    CORS_ORIGINS: str = "http://localhost:8000"
    ANALYTICS_API_TOKEN: str = "change_me"


settings = Settings()
