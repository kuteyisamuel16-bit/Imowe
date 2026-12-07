from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DATABASE_URL: str
    JWT_SECRET_KEY: str
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 10080
    CORS_ORIGINS: str = "http://localhost:5173"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    XAI_API_KEY: str = ""  # Grok key; AI features are disabled until this is set
    GROK_MODEL: str = "grok-4.3"  # any chat model id from your xAI console (GET https://api.x.ai/v1/models)
    GROK_REASONING_EFFORT: str = "none"  # none | low | medium | high ; "" to omit. "none" = fastest, best for a tutor
    GEMINI_API_KEY: str = ""  # optional: retrieval embeddings only
settings = Settings()
