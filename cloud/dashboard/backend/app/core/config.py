import os
import math
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy.engine import URL

# Find .env in the parent directory of app (backend/). A persistent external
# secret store is loaded first, so values in the local .env cannot overwrite
# secrets injected by a deployment/bootstrap provider.
dotenv_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), '.env')
secret_store_path = Path(
    os.getenv("CLOUD_SECRET_STORE_PATH")
    or (Path.home() / ".smart-campus-cloud" / "production-secrets.env")
).expanduser()
load_dotenv(dotenv_path=secret_store_path, override=False)
load_dotenv(dotenv_path=dotenv_path, override=False)

class Settings:
    DB_HOST: str = os.getenv("DB_HOST", "localhost")
    DB_PORT: str = os.getenv("DB_PORT", "3306")
    DB_USER: str = os.getenv("DB_USER", "smart_campus_app")
    DB_PASSWORD: str = os.getenv("DB_PASSWORD", "")
    DB_NAME: str = os.getenv("DB_NAME", "biometric_rag_db")
    
    @property
    def DATABASE_URL(self) -> URL:
        host = self.DB_HOST.strip()
        if host.lower() == "localhost":
            # Avoid Windows IPv6 (::1) DNS fallback latency on every TCP connection
            host = "127.0.0.1"
        return URL.create(
            "mysql+mysqlconnector",
            username=self.DB_USER,
            password=self.DB_PASSWORD,
            host=host,
            port=int(self.DB_PORT),
            database=self.DB_NAME,
        )

    # There is intentionally no fallback for credentials.  The application can
    # be imported for tooling/tests, but startup validates these values before
    # accepting traffic.
    JWT_SECRET: str = os.getenv("JWT_SECRET", "")
    JWT_ALGORITHM: str = os.getenv("JWT_ALGORITHM", "HS256")
    MAPPING_JWT_SECRET: str = os.getenv("MAPPING_JWT_SECRET", "")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "120"))
    SESSION_EXTEND_GRACE_MINUTES: int = int(os.getenv("SESSION_EXTEND_GRACE_MINUTES", "720"))
    SURVEILLANCE_RETENTION_DAYS: int = int(os.getenv("SURVEILLANCE_RETENTION_DAYS", "90"))
    MAX_SURVEILLANCE_CLIP_BYTES: int = int(os.getenv("MAX_SURVEILLANCE_CLIP_BYTES", str(100 * 1024 * 1024)))
    EDGE_ACCESS_PAD_THRESHOLD: float = float(os.getenv("EDGE_ACCESS_PAD_THRESHOLD", "0.75"))
    APP_ENV: str = os.getenv("APP_ENV", "development").lower()
    CAMPUS_TIMEZONE: str = os.getenv("CAMPUS_TIMEZONE", os.getenv("RAG_CAMPUS_TIMEZONE", "Asia/Kuala_Lumpur")).strip() or "Asia/Kuala_Lumpur"
    DASHBOARD_ORIGINS: tuple[str, ...] = tuple(
        origin.strip() for origin in os.getenv("DASHBOARD_ORIGINS", "http://127.0.0.1:5173").split(",") if origin.strip()
    )
    TRUSTED_PROXY_IPS: tuple[str, ...] = tuple(
        value.strip() for value in os.getenv("TRUSTED_PROXY_IPS", "").split(",") if value.strip()
    )
    DEVICE_CREDENTIAL_KEY: str = os.getenv("DEVICE_CREDENTIAL_KEY", "")
    RATE_LIMIT_BACKEND: str = os.getenv(
        "RATE_LIMIT_BACKEND",
        "database" if os.getenv("APP_ENV", "development").lower() == "production" else "memory",
    ).strip().lower()
    PRIVATE_STORAGE_ROOT: Path = Path(
        os.getenv("PRIVATE_STORAGE_ROOT", str(Path(__file__).resolve().parents[4] / "runtime-data" / "private"))
    ).expanduser().resolve()
    MAX_DOCUMENT_BYTES: int = int(os.getenv("MAX_DOCUMENT_BYTES", str(25 * 1024 * 1024)))
    MAX_BIOMETRIC_BYTES: int = int(os.getenv("MAX_BIOMETRIC_BYTES", str(10 * 1024 * 1024)))
    MAX_SURVEILLANCE_BYTES: int = int(os.getenv("MAX_SURVEILLANCE_BYTES", str(10 * 1024 * 1024)))
    MAX_AI_CONCURRENCY: int = int(os.getenv("MAX_AI_CONCURRENCY", "8"))
    CSRF_COOKIE_NAME: str = "csrf_token"
    ACCESS_COOKIE_NAME: str = "access_token"
    PORTAL_ACCESS_COOKIE_NAME: str = "portal_access_token"
    COOKIE_SECURE: bool = os.getenv("COOKIE_SECURE", "true").lower() in {"1", "true", "yes", "on"}

    # Google SSO (University Google Workspace OAuth 2.0 / OIDC)
    GOOGLE_CLIENT_ID: str = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    GOOGLE_CLIENT_SECRET: str = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    GOOGLE_REDIRECT_URI: str = os.getenv("GOOGLE_REDIRECT_URI", "").strip()
    GOOGLE_ALLOWED_DOMAINS: tuple[str, ...] = tuple(
        domain.strip().lower().lstrip("@")
        for domain in os.getenv("GOOGLE_ALLOWED_DOMAINS", "").split(",")
        if domain.strip()
    )
    GOOGLE_OAUTH_STATE_COOKIE_NAME: str = "google_oauth_state"

    @property
    def GOOGLE_SSO_ENABLED(self) -> bool:
        return bool(self.GOOGLE_CLIENT_ID and self.GOOGLE_CLIENT_SECRET)

    def validate_jwt_config(self) -> None:
        secret = self.JWT_SECRET.strip()
        weak_values = {"", "secret", "change-me", "changeme", "password", "jwt_secret"}
        if secret.lower() in weak_values or len(secret) < 32:
            raise RuntimeError("JWT_SECRET must be provided externally and contain at least 32 non-default characters")
        if self.JWT_ALGORITHM not in {"HS256", "HS384", "HS512"}:
            raise RuntimeError("Only HMAC JWT algorithms configured by the deployment are supported")

    def ensure_storage_dirs(self) -> None:
        self.PRIVATE_STORAGE_ROOT.mkdir(parents=True, exist_ok=True)

    def validate_security(self) -> None:
        if not math.isfinite(self.EDGE_ACCESS_PAD_THRESHOLD) or not 0.0 < self.EDGE_ACCESS_PAD_THRESHOLD <= 1.0:
            raise RuntimeError("EDGE_ACCESS_PAD_THRESHOLD must be greater than 0 and no more than 1")
        self.validate_jwt_config()
        if self.APP_ENV == "production" and not self.DEVICE_CREDENTIAL_KEY:
            raise RuntimeError("DEVICE_CREDENTIAL_KEY must be provided by production secret storage")
        if self.APP_ENV == "production" and self.RATE_LIMIT_BACKEND not in {"database", "mysql"}:
            raise RuntimeError("RATE_LIMIT_BACKEND must be 'database' (MySQL) in production")
        if self.APP_ENV == "production" and (self.DB_USER.strip().lower() == "root" or not self.DB_PASSWORD.strip()):
            raise RuntimeError("Production requires a least-privilege database account with a password")
        if self.APP_ENV == "production" and not self.COOKIE_SECURE:
            raise RuntimeError("COOKIE_SECURE must be enabled in production")

settings = Settings()


def get_development_device_credential_key() -> str:
    """Return a persistent local-only device key for development.

    Production never uses this fallback. It must receive
    DEVICE_CREDENTIAL_KEY from deployment secret storage.
    """
    if os.getenv("DEVICE_CREDENTIAL_KEY"):
        return os.getenv("DEVICE_CREDENTIAL_KEY")
    if settings.APP_ENV != "development":
        return ""

    try:
        from cryptography.fernet import Fernet
    except ImportError:
        return ""

    configured_path = os.getenv("DEVICE_CREDENTIAL_KEY_PATH")
    key_path = Path(configured_path).expanduser() if configured_path else Path.home() / ".smart-campus-cloud" / "device_credential.key"
    key_path.parent.mkdir(parents=True, exist_ok=True)
    if key_path.is_file():
        key = key_path.read_text(encoding="utf-8").strip()
        try:
            Fernet(key.encode())
        except Exception as exc:
            raise RuntimeError(f"Invalid development device credential key: {key_path}") from exc
    else:
        key = Fernet.generate_key().decode()
        temporary_path = key_path.with_suffix(key_path.suffix + ".tmp")
        temporary_path.write_text(key + "\n", encoding="utf-8")
        os.replace(temporary_path, key_path)
        try:
            key_path.chmod(0o600)
        except OSError:
            pass
    settings.DEVICE_CREDENTIAL_KEY = key
    return key
