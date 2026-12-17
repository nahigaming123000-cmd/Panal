import os
import secrets
from dataclasses import dataclass


def _load_dotenv(path: str = ".env") -> None:
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except OSError:
        pass


_load_dotenv()


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_float(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Config:
    secret_key: str
    admin_email: str
    admin_password: str
    session_cookie_secure: bool
    trusted_proxy_hops: int
    db_path: str
    backup_max_upload_mb: int
    start_balance_usdt: float
    ingest_key: str
    web_threads: int
    pull_worker: bool
    pull_workers: int
    port: int
    host: str


def load_config() -> Config:
    env_secret = os.environ.get("SECRET_KEY", "").strip()
    secret_key = env_secret if env_secret else secrets.token_hex(32)

    return Config(
        secret_key=secret_key,
        admin_email=os.environ.get("ADMIN_EMAIL", "").strip().lower(),
        admin_password=os.environ.get("ADMIN_PASSWORD", ""),
        session_cookie_secure=_env_bool("SESSION_COOKIE_SECURE", False),
        trusted_proxy_hops=_env_int("TRUSTED_PROXY_HOPS", 0, 0),
        db_path=os.environ.get("DB_PATH", "").strip() or "fastxotp.sqlite3",
        backup_max_upload_mb=_env_int("BACKUP_MAX_UPLOAD_MB", 256, 1),
        start_balance_usdt=_env_float("START_BALANCE_USDT", 0.0, 0.0),
        ingest_key=os.environ.get("INGEST_KEY", "").strip(),
        web_threads=_env_int("WEB_THREADS", 32, 2),
        pull_worker=_env_bool("PULL_WORKER", True),
        pull_workers=_env_int("PULL_WORKERS", 8, 1),
        port=_env_int("PORT", 8080, 1),
        host=os.environ.get("HOST", "").strip() or "0.0.0.0",
    )


CONFIG = load_config()
