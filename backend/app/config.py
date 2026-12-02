from pydantic_settings import BaseSettings, SettingsConfigDict
from pathlib import Path
from sqlalchemy import URL

BASE_DIR = Path(__file__).resolve().parent.parent.parent

class Settings(BaseSettings):
    PROJECT_NAME: str = "Automated Microservices Deployment Platform"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: str = "development"
    
    SECRET_KEY: str = "dev-secret-key-change-in-production-32bytesmin"
    ENV_ENCRYPTION_KEY: str | None = None
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 1 day
    
    # PostgreSQL Configuration
    POSTGRES_HOST: str = "127.0.0.1"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "devops_platform"
    POSTGRES_USER: str = "platform_admin"
    POSTGRES_PASSWORD: str = "placeholder_pass"
    
    # Storage and Artifact directories on G:
    DATA_DIR: Path = BASE_DIR / "data"
    BUILDS_DIR: Path = BASE_DIR / "builds"
    LOGS_DIR: Path = BASE_DIR / "data" / "build-logs"
    
    # Kind and K8s configuration
    KIND_CLUSTER_NAME: str = "devops-platform"
    DEFAULT_NAMESPACE_PREFIX: str = "proj-"
    
    # Resource safety bounds
    MIN_REPLICAS: int = 1
    MAX_REPLICAS: int = 3

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore"
    )

    @property
    def SQLALCHEMY_DATABASE_URI(self) -> URL:
        """Constructs an RFC 1738 compliant database connection URL safely escaping special password characters."""
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.POSTGRES_USER,
            password=self.POSTGRES_PASSWORD,
            host=self.POSTGRES_HOST,
            port=self.POSTGRES_PORT,
            database=self.POSTGRES_DB,
        )

settings = Settings()
