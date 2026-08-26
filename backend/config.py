# config.py - إعدادات التطبيق من ملف .env
"""
Application configuration loaded from environment variables.
All paths can be overridden via .env file.
"""
import os
from pathlib import Path
from dotenv import load_dotenv

# تحميل .env
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# ============ Database ============
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./edusmart.db")

# ============ JWT Authentication ============
JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "1440"))

# Reject missing, default, or weak secrets so the app never runs with a
# guessable signing key. Known placeholders are blocked regardless of length.
_INSECURE_JWT_SECRETS = {
    "",
    "fallback-secret-key",
    "your-secret-key-change-in-production",
    "changeme",
    "secret",
}
_MIN_JWT_SECRET_LENGTH = 16

if JWT_SECRET.strip() in _INSECURE_JWT_SECRETS or len(JWT_SECRET.strip()) < _MIN_JWT_SECRET_LENGTH:
    raise RuntimeError(
        "JWT_SECRET is missing, weak, or set to a default placeholder. "
        f"Set a strong random JWT_SECRET (>= {_MIN_JWT_SECRET_LENGTH} chars) in backend/.env. "
        "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
    )

# ============ CORS ============
CORS_ORIGINS = os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",")

# ============ App Mode & Demo Safety ============
_TRUTHY = {"1", "true", "yes", "on"}
APP_MODE = os.getenv("APP_MODE", "demo" if DATABASE_URL.startswith("sqlite") else "production").strip().lower()


def validate_production_configuration() -> None:
    """Strict configuration validation when running in durable production mode.
    
    Prevents silent fallback to ephemeral storage, demo resets, SQLite databases,
    or insecure credentials.
    """
    mode = os.getenv("APP_MODE", "demo" if DATABASE_URL.startswith("sqlite") else "production").strip().lower()
    if mode != "production":
        return

    # 1. Database Check (must be managed PostgreSQL)
    db_url = os.getenv("DATABASE_URL", DATABASE_URL).strip()
    if not db_url or db_url.startswith("sqlite"):
        raise RuntimeError(
            "Production mode (APP_MODE=production) requires a managed PostgreSQL DATABASE_URL. "
            "SQLite is prohibited in durable production."
        )

    # 2. Storage Check (must not use local ephemeral storage in production)
    storage_backend = os.getenv("STORAGE_BACKEND", "local").strip().lower()
    if storage_backend == "local":
        raise RuntimeError(
            "Production mode (APP_MODE=production) requires durable object storage (STORAGE_BACKEND=s3). "
            "Local filesystem storage is prohibited in production."
        )
    if storage_backend == "s3":
        bucket = os.getenv("S3_BUCKET_NAME", "").strip()
        if not bucket:
            raise RuntimeError(
                "S3_BUCKET_NAME must be configured when STORAGE_BACKEND=s3 in production."
            )

    # 3. Demo Reset Check (must never reset data in production)
    if os.getenv("DEMO_RESET_ON_BOOT", "").strip().lower() in _TRUTHY:
        raise RuntimeError(
            "DEMO_RESET_ON_BOOT cannot be enabled when APP_MODE is 'production'. "
            "Destructive database reset is blocked in durable production."
        )

    # 4. JWT Secret Check
    jwt_secret = os.getenv("JWT_SECRET", JWT_SECRET).strip()
    if jwt_secret in _INSECURE_JWT_SECRETS or len(jwt_secret) < _MIN_JWT_SECRET_LENGTH:
        raise RuntimeError(
            f"JWT_SECRET is missing, weak, or default. Must be >= {_MIN_JWT_SECRET_LENGTH} characters."
        )

    # 5. CORS Check
    cors_str = os.getenv("CORS_ORIGINS", "")
    origins = [o.strip() for o in cors_str.split(",") if o.strip()] if cors_str else CORS_ORIGINS
    if not origins or "*" in origins:
        raise RuntimeError(
            "CORS_ORIGINS must list exact frontend domains in production without wildcards."
        )


def demo_reset_on_boot() -> bool:
    """Whether the boot sequence should wipe and reseed synthetic demo data.

    Deliberately a separate switch from ENVIRONMENT. The public demo runs with
    ENVIRONMENT=production because that is what disables the API docs, enforces
    an exact CORS origin and turns on HSTS — security settings the demo must
    keep.

    In durable production mode (APP_MODE=production), destructive demo resets are
    strictly prohibited to prevent catastrophic data loss.
    """
    requested = os.getenv("DEMO_RESET_ON_BOOT", "").strip().lower() in _TRUTHY
    if requested:
        mode = os.getenv("APP_MODE", "demo" if DATABASE_URL.startswith("sqlite") else "production").strip().lower()
        if mode == "production":
            raise RuntimeError(
                "DEMO_RESET_ON_BOOT cannot be enabled when APP_MODE is 'production'. "
                "Destructive database reset is blocked in durable production."
            )
    return requested


# Validate production config on boot if APP_MODE == production
if APP_MODE == "production":
    validate_production_configuration()

# ============ Uploads ============
# Single source of truth for where user files live. On a platform deployment
# this points at a mounted persistent disk (e.g. /var/data/uploads); the
# container filesystem is otherwise wiped on every redeploy, which would lose
# every course material and student submission.
UPLOAD_DIR = Path(
    os.getenv("UPLOAD_DIR", str(BASE_DIR / "uploads"))
).resolve()

# ============ Model Paths ============
# All paths are configurable via environment variables with sensible fallbacks

def _get_model_path(env_var: str, default_filename: str, models_dir: Path) -> Path:
    """Get model path from env or use default in models_dir"""
    env_path = os.getenv(env_var)
    if env_path:
        path = Path(env_path)
        if path.is_absolute():
            return path
        return BASE_DIR / path
    return models_dir / default_filename


def _validate_model_paths():
    """Validate that model files exist, warn if not"""
    paths = {
        "OULAD_MODEL": OULAD_MODEL_PATH,
        "OULAD_SCALER": OULAD_SCALER_PATH,
        "AXI_MODEL": AXI_MODEL_PATH,
        "AXI_SCALER": AXI_SCALER_PATH
    }
    
    missing = []
    for name, path in paths.items():
        if not path.exists():
            missing.append(f"  - {name}: {path}")
    
    if missing:
        print("⚠️ Warning: Missing model files:\n" + "\n".join(missing))
        print("  Set correct paths in .env or ensure files exist.")


# Models directory with env override
MODELS_DIR = Path(BASE_DIR / os.getenv("MODELS_DIR", "../Saved_Models")).resolve()

# Individual model paths - all configurable via env
OULAD_MODEL_PATH = _get_model_path("OULAD_MODEL_PATH", "oulad_model_fixed.joblib", MODELS_DIR)
OULAD_SCALER_PATH = _get_model_path("OULAD_SCALER_PATH", "oulad_scaler_fixed.joblib", MODELS_DIR)
AXI_MODEL_PATH = _get_model_path("AXI_MODEL_PATH", "axi_rf_model.joblib", MODELS_DIR)
AXI_SCALER_PATH = _get_model_path("AXI_SCALER_PATH", "axi_scaler.joblib", MODELS_DIR)

# Validate on import (but don't crash)
if os.getenv("SKIP_MODEL_VALIDATION") != "1":
    _validate_model_paths()
