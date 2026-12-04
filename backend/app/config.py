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

    # Deployment Engine Phase 4A Timeouts & Limits
    GIT_CLONE_TIMEOUT_SEC: int = 120
    DOCKER_BUILD_TIMEOUT_SEC: int = 300
    KIND_LOAD_TIMEOUT_SEC: int = 120
    K8S_ROLLOUT_TIMEOUT_SEC: int = 120
    MAX_LOG_BYTES: int = 512 * 1024  # 512 KiB per deployment log file

    # Default Kubernetes Pod Resource Bounds (for 7.44 GiB host protection)
    DEFAULT_POD_CPU_REQUEST: str = "50m"
    DEFAULT_POD_CPU_LIMIT: str = "250m"
    DEFAULT_POD_MEMORY_REQUEST: str = "64Mi"
    DEFAULT_POD_MEMORY_LIMIT: str = "256Mi"

    # GitHub CI/CD Webhook Settings (Phase 5A)
    WEBHOOK_MAX_PAYLOAD_BYTES: int = 1024 * 1024  # 1 MiB raw request body cap
    WEBHOOK_RATE_LIMIT_PER_MIN: int = 20
    GITHUB_API_TIMEOUT_SEC: int = 10
    GITHUB_CI_READ_TOKEN: str | None = None

    # Monitoring Stack Integration (Phase 6B - bounded read-only local access)
    PROMETHEUS_URL: str = "http://127.0.0.1:9090"
    GRAFANA_URL: str = "http://127.0.0.1:3000"
    PROMETHEUS_TIMEOUT_SEC: float = 3.0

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
