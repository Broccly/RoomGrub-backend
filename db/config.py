import os

_REQUIRED_ENV_VARS = [
  "DB_NAME",
  "DB_HOST",
  "DB_PORT",
  "DB_USER",
  "DB_PASSWORD",
  "DB_POOL_SIZE",
  "DB_MAX_OVERFLOW",
  "JWT_SECRET",
  "REDIS_URL",
  "GOOGLE_CLIENT_ID",
]

def validate_env() -> None:
  missing = [key for key in _REQUIRED_ENV_VARS if key not in os.environ]
  if missing:
    raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")

def get_db_name():
  return os.environ["DB_NAME"]

def get_db_host():
  return os.environ["DB_HOST"]

def get_db_port():
  return os.environ["DB_PORT"]

def get_db_user():
  return os.environ["DB_USER"]

def get_db_password():
  return os.environ["DB_PASSWORD"]

def get_db_pool_size():
  return int(os.environ["DB_POOL_SIZE"])

def get_db_max_overflow():
  return int(os.environ["DB_MAX_OVERFLOW"])

def get_jwt_secret():
  return os.environ["JWT_SECRET"]

def get_jwt_access_expiry_minutes() -> int:
  access_expiry_minutes = int(os.environ.get("JWT_ACCESS_EXPIRY_MINUTES", "15"))
  if access_expiry_minutes <= 0:
    raise ValueError("JWT_ACCESS_EXPIRY_MINUTES must be positive")
  return access_expiry_minutes

def get_refresh_token_expiry_days() -> int:
  refresh_expiry_days = int(os.environ.get("REFRESH_TOKEN_EXPIRY_DAYS", "90"))
  if refresh_expiry_days <= 0:
    raise ValueError("REFRESH_TOKEN_EXPIRY_DAYS must be positive")
  return refresh_expiry_days

def get_redis_url():
  return os.environ["REDIS_URL"]

def get_cache_ttl_seconds() -> int:
  return int(os.environ.get("CACHE_TTL_SECONDS", "604800"))

def get_trusted_proxy_ip_header() -> str | None:
  # Header the proxy in front of the app writes the real client IP into (x-real-ip on
  # Vercel). Unset means no trusted proxy: the header is ignored, since anyone can send it.
  return os.environ.get("TRUSTED_PROXY_IP_HEADER") or None

def get_guest_signup_global_limit_per_hour() -> int:
  limit = int(os.environ.get("GUEST_SIGNUP_GLOBAL_LIMIT_PER_HOUR", "50"))
  if limit <= 0:
    raise ValueError("GUEST_SIGNUP_GLOBAL_LIMIT_PER_HOUR must be positive")
  return limit

def get_google_client_id():
  return os.environ["GOOGLE_CLIENT_ID"]

def get_firebase_credentials_json() -> str | None:
  return os.environ.get("FIREBASE_CREDENTIALS_JSON")

# Cloudflare R2 (S3-compatible) for avatar uploads. All optional: when any is missing,
# the avatar upload routes return 503 and everything else works.
def get_r2_account_id() -> str | None:
  return os.environ.get("R2_ACCOUNT_ID") or None

def get_r2_access_key_id() -> str | None:
  return os.environ.get("R2_ACCESS_KEY_ID") or None

def get_r2_secret_access_key() -> str | None:
  return os.environ.get("R2_SECRET_ACCESS_KEY") or None

def get_r2_bucket() -> str | None:
  return os.environ.get("R2_BUCKET") or None

def get_avatar_public_base_url() -> str | None:
  # Public origin the bucket is served from, e.g. https://avatars.roomgrub.app
  url = os.environ.get("AVATAR_PUBLIC_BASE_URL") or None
  return url.rstrip("/") if url else None
