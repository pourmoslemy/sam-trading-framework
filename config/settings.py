from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    BINANCE_API_KEY: str
    BINANCE_SECRET: str
    REDIS_URL: str = "redis://localhost:6379"
    ENV: str = "development"

    class Config:
        env_file = ".env"


settings = Settings()
