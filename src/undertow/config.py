from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (see .env.example)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Must be a direct (session-mode) connection: LISTEN/NOTIFY does not work through a
    # transaction-mode pooler.
    database_url: str = "postgresql+psycopg://undertow:undertow@localhost:5433/undertow"
    secret_key: str = Field(default="dev-only-change-me", min_length=8)
    environment: str = "dev"

    app_name: str = "Undertow Sports"
    base_url: str = "http://localhost:8000"
    # Shown on the privacy page for questions and deletion requests.
    contact_email: str = ""
    # Serve the /preview design mockups even in prod (they are always on outside prod).
    preview_enabled: bool = False

    # Serve sign-up, login and league pages even in prod (they are always on outside prod).
    # Keep off in prod until the launch checklist says accounts open.
    accounts_enabled: bool = False

    # Take new fantasy sign-ups. Off once the season's leagues are full: `/fantasy` then shows
    # Fantasy 101 with a "join us next year" note, and `POST /signup` stores nothing.
    signups_open: bool = False

    # Resend API key for outgoing alert emails (e.g. new signups). Empty disables sending.
    email_api_key: str = ""
    # Where signup alerts go.
    alert_email: str = ""
    # Must be on a domain verified with the email provider (Resend).
    email_from: str = "Undertow Fantasy <notifications@undertowsports.com>"

    # The leagues the site shows, in header order (see undertow.leagues.registry).
    leagues: str = "pwhl"
    # The job groups this worker runs: "core" (site-wide and fantasy jobs) and league names.
    # Empty means core plus every league in LEAGUES. Set it only to split a league's jobs into
    # a worker service of its own.
    worker_leagues: str = ""

    hockeytech_key: str = ""
    hockeytech_client_code: str = "pwhl"
    hockeytech_user_agent: str = "UndertowSports/0.1 (contact: set HOCKEYTECH_USER_AGENT)"

    # How Undertow names itself when it reads lovb.com (undertow.ingest.lovb).
    lovb_user_agent: str = "UndertowSports/0.1 (+https://undertowsports.com; fan site)"
    # The LOVB season to keep in step, by the year it ends in (2027 = the 2026-27 season).
    lovb_season: int = 2027
    # Earlier seasons to load once and keep (the year each one ended in), comma-separated.
    lovb_past_seasons: str = "2025,2026"

    # Major League Volleyball, read from mlvb.com (undertow.ingest.mlv): the same three settings.
    # A season is the year it is played in, as the league titles it.
    mlv_user_agent: str = "UndertowSports/0.1 (+https://undertowsports.com; fan site)"
    mlv_season: int = 2027
    mlv_past_seasons: str = "2025,2026"

    # Comma-separated HockeyTech season IDs the worker keeps in sync (11 = 2026-27 regular season).
    ingest_season_ids: str = "11"

    # The worker stores a prediction for each upcoming game (see undertow.predict.job). Turn off
    # to stop new predictions being stored; stored ones are never removed.
    prediction_job_enabled: bool = True
    # Serve the public /predictions page even in prod (it is always on outside prod). Keep off in
    # prod until the backtest has been reviewed.
    predictions_enabled: bool = False
    # Posting to the Facebook Page (see undertow.content.social_job). "off": no job. "preview":
    # nothing is posted; each post is emailed to ALERT_EMAIL instead. "live": posts are published.
    facebook_mode: str = "off"
    # YouTube Data API key for the highlights job (content/highlights_job.py). Empty: no job.
    youtube_api_key: str = ""
    facebook_page_id: str = ""
    # A Page access token with pages_manage_posts. A secret: set it only in the environment.
    facebook_page_token: str = ""

    # Set by Railway on each deploy; recorded with every model run.
    railway_git_commit_sha: str = ""

    @field_validator("facebook_mode", "facebook_page_id", "facebook_page_token", mode="before")
    @classmethod
    def _tidy_typed_value(cls, value: object) -> object:
        """These are typed or pasted by hand into Railway: a stray space, a newline or a pair of
        quotes around the value must not switch posting off or spoil the token."""
        if not isinstance(value, str):
            return value
        return value.strip().strip("\"'").strip()

    @field_validator("facebook_mode")
    @classmethod
    def _mode_in_lower_case(cls, value: str) -> str:
        return value.lower()  # "Live" means live

    @property
    def season_ids(self) -> list[int]:
        return [int(x) for x in self.ingest_season_ids.split(",") if x.strip()]

    @property
    def is_prod(self) -> bool:
        return self.environment == "prod"


@lru_cache
def get_settings() -> Settings:
    return Settings()
