"""HTTP client for Pocket ID admin API (API key auth)."""

import logging
import time
from typing import Any

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

# Short-TTL cache for get_user_by_id: a single request may look up the same
# sub several times (invite linking + JIT provisioning + background sync).
_USER_CACHE_TTL_SECONDS = 60.0
_user_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}


def _headers() -> dict[str, str]:
    """Build auth headers for Pocket ID admin API.

    Prefers POCKET_ID_STATIC_API_KEY (always valid) over POCKET_ID_API_KEY
    (JWT-based, may become stale after Pocket ID resets).
    """
    key = (
        getattr(settings, "POCKET_ID_STATIC_API_KEY", None)
        or getattr(settings, "POCKET_ID_API_KEY", None)
        or ""
    )
    if not key:
        logger.warning(
            "POCKET_ID_STATIC_API_KEY / POCKET_ID_API_KEY not set — admin API calls will fail"
        )
    return {
        "X-API-Key": key,
        "Content-Type": "application/json",
    }


def _base_url() -> str:
    return settings.POCKET_ID_INTERNAL_URL.rstrip("/")


async def _resolve_live_members_group_id(client: httpx.AsyncClient) -> str | None:
    """Look up the members group id live from Pocket ID."""
    groups = await client.get(
        f"{_base_url()}/api/user-groups",
        headers=_headers(),
        params={"search": "members"},
    )
    groups.raise_for_status()
    return next(
        (g["id"] for g in groups.json().get("data", []) if g.get("name") == "members"),
        None,
    )


async def _post_signup_token(
    client: httpx.AsyncClient, url: str, group_id: str
) -> dict[str, Any] | None:
    """POST a signup token; return it only if Pocket ID actually assigned the group."""
    body = {"ttl": "168h", "usageLimit": 1, "userGroupIds": [group_id]}
    r = await client.post(url, headers=_headers(), json=body)
    r.raise_for_status()
    invite = r.json()
    assigned_groups = {group["id"] for group in invite.get("userGroups", [])}
    if not invite.get("token") or group_id not in assigned_groups:
        return None
    return invite


async def create_signup_token() -> dict[str, Any] | None:
    """Create a seven-day, single-use invite with the configured members group.

    A configured POCKET_ID_MEMBERS_GROUP_ID can drift from reality (stale
    UUID after a Pocket ID data reset). If Pocket ID doesn't assign the
    configured group, retry once with the live members group instead of
    failing the invite.
    """
    url = f"{_base_url()}/api/signup-tokens"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            configured = getattr(settings, "POCKET_ID_MEMBERS_GROUP_ID", None)
            invite = (
                await _post_signup_token(client, url, configured) if configured else None
            )
            if invite is None:
                live_group_id = await _resolve_live_members_group_id(client)
                if not live_group_id:
                    logger.error("Pocket ID has no members group for signup invites")
                    return None
                invite = await _post_signup_token(client, url, live_group_id)
            if invite is None:
                logger.error("Pocket ID did not return a signup invite with the required group")
            return invite
    except Exception as e:
        logger.error("Failed to create signup token: %s", e)
        return None


class SignupAuditUnavailable(Exception):
    """Pocket ID could not verify whether an account redeemed an invite."""


async def get_redeemed_signup_token(user_id: str) -> str | None:
    """Read the signup token from Pocket ID's account creation event for this subject."""
    params = {"filters[userID]": user_id, "filters[event]": "ACCOUNT_CREATED"}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                f"{_base_url()}/api/audit-logs/all", headers=_headers(), params=params
            )
            response.raise_for_status()
            events = response.json()["data"]
            for event in events:
                if event["userID"] == user_id and event["event"] == "ACCOUNT_CREATED":
                    return (event.get("data") or {}).get("signupToken")
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SignupAuditUnavailable from exc
    return None


async def list_signup_tokens(
    *, newest_first: bool = False, limit: int | None = None
) -> list[dict[str, Any]]:
    """
    List signup tokens from Pocket ID.

    Returns:
        List of token dicts.
    """
    url = f"{_base_url()}/api/signup-tokens"
    params: dict[str, str] = {}
    if newest_first:
        params["sort[column]"] = "createdAt"
        params["sort[direction]"] = "desc"
    if limit:
        params["pagination[limit]"] = str(limit)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(url, headers=_headers(), params=params or None)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, list):
                return data
            if isinstance(data, dict):
                return data.get("tokens", data.get("data", []))
            return []
    except Exception as e:
        logger.error("Failed to list signup tokens: %s", e)
        return []


async def get_user_by_id(user_id: str) -> dict[str, Any] | None:
    """
    Fetch a user from Pocket ID by their user ID (UUID).

    Returns the user dict (with username, displayName, userGroups, etc.) or None.
    Results are cached for ~60s to dedupe repeated lookups within/between
    requests (group changes propagate within a minute).
    """
    now = time.monotonic()
    cached = _user_cache.get(user_id)
    if cached is not None and now - cached[0] < _USER_CACHE_TTL_SECONDS:
        return cached[1]

    result = await _fetch_user_by_id(user_id)
    if len(_user_cache) > 500:
        _user_cache.clear()
    _user_cache[user_id] = (now, result)
    return result


async def _fetch_user_by_id(user_id: str) -> dict[str, Any] | None:
    """Uncached fetch against the Pocket ID admin API."""
    url = f"{_base_url()}/api/users/{user_id}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(url, headers=_headers())
            r.raise_for_status()
            return r.json()
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return None
        logger.error("Failed to fetch user %s from Pocket ID: %s", user_id, e)
        return None
    except Exception as e:
        logger.error("Failed to fetch user %s from Pocket ID: %s", user_id, e)
        return None


async def delete_user(user_id: str) -> bool:
    """
    Delete a user from Pocket ID.

    Args:
        user_id: The Pocket ID user UUID

    Returns:
        True if successful, False otherwise.
    """
    url = f"{_base_url()}/api/users/{user_id}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.delete(url, headers=_headers())
            r.raise_for_status()
            return True
    except Exception as e:
        logger.error("Failed to delete user %s from Pocket ID: %s", user_id, e)
        return False


async def delete_signup_token(token_id: str) -> bool:
    """
    Delete a signup token by its ID.

    Args:
        token_id: The token ID (not the token string itself)

    Returns:
        True if successful, False otherwise.
    """
    url = f"{_base_url()}/api/signup-tokens/{token_id}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.delete(url, headers=_headers())
            r.raise_for_status()
            return True
    except Exception as e:
        logger.error("Failed to delete signup token %s: %s", token_id, e)
        return False
