from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    AUTH_MODE: Literal["native", "demo"] = "native"
    PROJECT_NAME: str = "Miootz API"
    DATABASE_URL: str = "sqlite+aiosqlite:///./data/miootz.db"
    #: Separate SQLite database for the audit log (pruned independently of game data)
    AUDIT_DATABASE_URL: str = "sqlite+aiosqlite:///./data/audit.db"
    #: Audit rows older than this are pruned by the hourly job
    AUDIT_RETENTION_DAYS: int = 90

    # Optional: restrict Host header (comma-separated). Empty = disabled.
    TRUSTED_HOSTS: str = ""

    # Comma-separated allowed origins for CORS (browser clients). Empty = no CORS middleware.
    CORS_ORIGINS: str = ""

    # Public app URL for links in push notifications (no trailing slash).
    WEBAUTHN_RP_ID: str = ""
    WEBAUTHN_AUTH_ORIGIN: str = ""
    PUBLIC_APP_URL: str = "http://localhost:5173"

    # Web Push (VAPID) — optional; leave empty to disable browser push subscriptions
    # See .env.example for setup.
    VAPID_PUBLIC_KEY: str = ""
    VAPID_PRIVATE_KEY: str = ""
    #: Contact for push (e.g. mailto:admin@example.com)
    VAPID_SUBJECT: str = "mailto:noreply@localhost"
    #: Host suffix allowlist for user-supplied push endpoints (the server POSTs
    #: to them). Comma-separated; a leading `.` matches subdomains. Override to
    #: add self-hosted push services (e.g. Red Push).
    PUSH_ENDPOINT_HOSTS: str = (
        "fcm.googleapis.com,fcm.x.io,.push.apple.com,"
        "updates.push.services.mozilla.com,push.services.mozilla.com,.moeapp.net,.up.pushin.ca"
    )

    # APScheduler default timezone (per-rule recurrence jobs use their own announce_timezone)
    SCHEDULER_ENABLED: bool = True
    SCHEDULER_TIMEZONE: str = "UTC"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
