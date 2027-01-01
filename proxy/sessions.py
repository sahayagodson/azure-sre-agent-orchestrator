"""
Per-user session store backed by Azure Cache for Redis.

A "session" represents a user's recent conversation activity. It tracks:
  - started_at:      when the session began
  - last_activity:   epoch of the most recent message
  - thread_ids:      ordered list of recent thread ids (capped)
  - message_count:   number of messages exchanged

Sliding TTL: every call to record_activity refreshes the key TTL to
SESSION_IDLE_TTL_SECONDS (default 600s = 10 min). If the user is idle
for that long the key auto-expires and the session is gone.

If Redis is unavailable, an in-memory fallback is used (single-replica
only — for multi-replica deployments Redis MUST be configured).
"""
import asyncio
import json
import logging
import os
import time
from typing import Optional

logger = logging.getLogger("sre-proxy.sessions")

REDIS_URL = os.environ.get("REDIS_URL", "")
REDIS_KEY_PREFIX = "sre-proxy:session:"
SESSION_IDLE_TTL_SECONDS = int(os.environ.get("SESSION_IDLE_TTL_SECONDS", "600"))
MAX_THREADS_PER_SESSION = 20  # cap to bound memory

_redis = None
_redis_init_lock = asyncio.Lock()
_redis_init_failed = False

# In-memory fallback {user_id: (expires_at, payload_dict)}
_memory: dict[str, tuple[float, dict]] = {}
_memory_lock = asyncio.Lock()


async def _init_redis():
    """Lazily connect to Redis (async client). Returns None if unavailable."""
    global _redis, _redis_init_failed
    if _redis is not None or _redis_init_failed:
        return _redis
    if not REDIS_URL:
        return None
    async with _redis_init_lock:
        if _redis is not None or _redis_init_failed:
            return _redis
        try:
            from redis.asyncio import Redis as AsyncRedis
            client = AsyncRedis.from_url(REDIS_URL, decode_responses=True)
            await client.ping()
            _redis = client
            logger.info("Sessions Redis connected (TTL=%ds)", SESSION_IDLE_TTL_SECONDS)
            return _redis
        except Exception:
            logger.warning("Sessions Redis unavailable, using in-memory fallback", exc_info=True)
            _redis_init_failed = True
            return None


def _key(user_id: str) -> str:
    return REDIS_KEY_PREFIX + user_id


async def _memory_get(user_id: str) -> Optional[dict]:
    now = time.time()
    async with _memory_lock:
        entry = _memory.get(user_id)
        if not entry:
            return None
        expires_at, payload = entry
        if expires_at < now:
            _memory.pop(user_id, None)
            return None
        return payload


async def _memory_set(user_id: str, payload: dict) -> None:
    async with _memory_lock:
        _memory[user_id] = (time.time() + SESSION_IDLE_TTL_SECONDS, payload)
        # Opportunistic GC of expired entries
        if len(_memory) > 100:
            now = time.time()
            for k in [k for k, (e, _) in _memory.items() if e < now]:
                _memory.pop(k, None)


async def _memory_del(user_id: str) -> None:
    async with _memory_lock:
        _memory.pop(user_id, None)


async def get_session(user_id: str) -> Optional[dict]:
    """Return the active session payload for a user, or None if none/expired."""
    r = await _init_redis()
    if r is None:
        return await _memory_get(user_id)
    try:
        raw = await r.get(_key(user_id))
        return json.loads(raw) if raw else None
    except Exception:
        logger.warning("Session get failed for %s", user_id, exc_info=True)
        return None


async def record_activity(user_id: str, display_name: str = "",
                          thread_id: Optional[str] = None) -> dict:
    """Record a new message for this user.

    Creates the session if not present, otherwise refreshes its TTL
    (sliding expiration). Returns the updated payload.
    """
    now = time.time()
    existing = await get_session(user_id) or {}
    payload = {
        "user_id": user_id,
        "display_name": display_name or existing.get("display_name", ""),
        "started_at": existing.get("started_at", now),
        "last_activity": now,
        "message_count": int(existing.get("message_count", 0)) + 1,
        "thread_ids": list(existing.get("thread_ids", [])),
    }
    if thread_id:
        # Append, deduplicate while preserving order, cap length
        if thread_id not in payload["thread_ids"]:
            payload["thread_ids"].append(thread_id)
        if len(payload["thread_ids"]) > MAX_THREADS_PER_SESSION:
            payload["thread_ids"] = payload["thread_ids"][-MAX_THREADS_PER_SESSION:]

    r = await _init_redis()
    if r is None:
        await _memory_set(user_id, payload)
        return payload
    try:
        await r.setex(_key(user_id), SESSION_IDLE_TTL_SECONDS, json.dumps(payload))
    except Exception:
        logger.warning("Session save failed for %s, using memory fallback", user_id, exc_info=True)
        await _memory_set(user_id, payload)
    return payload


async def end_session(user_id: str) -> None:
    """Explicitly end the session (e.g. user picked 'End Session')."""
    r = await _init_redis()
    if r is not None:
        try:
            await r.delete(_key(user_id))
        except Exception:
            logger.warning("Session delete failed for %s", user_id, exc_info=True)
    await _memory_del(user_id)
    logger.info("Session ended for user %s", user_id[:8])


# ---------------------------------------------------------------------------
# Shared Alert Cache — cross-user, short TTL
# ---------------------------------------------------------------------------
ALERT_CACHE_KEY = "sre-proxy:alert-cache"
ALERT_CACHE_TTL_SECONDS = int(os.environ.get("ALERT_CACHE_TTL_SECONDS", "120"))

# In-memory fallback for alert cache
_alert_cache: dict[str, tuple[float, dict]] = {}


async def get_cached_alerts(scope: str) -> Optional[dict]:
    """Return the alert cache for one permission scope if still valid, else None."""
    r = await _init_redis()
    if r is not None:
        try:
            raw = await r.get(f"{ALERT_CACHE_KEY}:{scope}")
            if raw:
                return json.loads(raw)
        except Exception:
            logger.warning("Alert cache get failed", exc_info=True)
    # Fallback to in-memory
    entry = _alert_cache.get(scope)
    if entry is not None:
        expires_at, payload = entry
        if expires_at > time.time():
            return payload
        _alert_cache.pop(scope, None)
    return None


async def set_cached_alerts(payload: dict, scope: str) -> None:
    """Store alert results for users with the same permission scope (2-min TTL)."""
    r = await _init_redis()
    if r is not None:
        try:
            await r.setex(f"{ALERT_CACHE_KEY}:{scope}", ALERT_CACHE_TTL_SECONDS, json.dumps(payload))
            return
        except Exception:
            logger.warning("Alert cache set failed", exc_info=True)
    # Fallback
    _alert_cache[scope] = (time.time() + ALERT_CACHE_TTL_SECONDS, payload)


# ---------------------------------------------------------------------------
# Per-user Session Context — carries previous response into new threads
# ---------------------------------------------------------------------------
SESSION_CONTEXT_PREFIX = "sre-proxy:ctx:"
SESSION_CONTEXT_TTL_SECONDS = int(os.environ.get("SESSION_CONTEXT_TTL_SECONDS", "600"))
MAX_CONTEXT_LENGTH = 4000  # Truncate to avoid oversized messages

# In-memory fallback
_ctx_memory: dict[str, tuple[float, str]] = {}


async def get_session_context(user_id: str) -> Optional[str]:
    """Return the stored session context (last agent response) for a user."""
    r = await _init_redis()
    if r is not None:
        try:
            raw = await r.get(SESSION_CONTEXT_PREFIX + user_id)
            if raw:
                return raw
        except Exception:
            logger.warning("Session context get failed for %s", user_id, exc_info=True)
    # Fallback
    entry = _ctx_memory.get(user_id)
    if entry:
        expires_at, ctx = entry
        if expires_at > time.time():
            return ctx
        _ctx_memory.pop(user_id, None)
    return None


async def set_session_context(user_id: str, context: str) -> None:
    """Store the last agent response as session context (10-min TTL)."""
    # Truncate to avoid Redis bloat
    if len(context) > MAX_CONTEXT_LENGTH:
        context = context[:MAX_CONTEXT_LENGTH] + "\n...[truncated]"
    r = await _init_redis()
    if r is not None:
        try:
            await r.setex(SESSION_CONTEXT_PREFIX + user_id,
                          SESSION_CONTEXT_TTL_SECONDS, context)
            return
        except Exception:
            logger.warning("Session context set failed for %s", user_id, exc_info=True)
    # Fallback
    _ctx_memory[user_id] = (time.time() + SESSION_CONTEXT_TTL_SECONDS, context)


async def clear_session_context(user_id: str) -> None:
    """Clear session context (on end session)."""
    r = await _init_redis()
    if r is not None:
        try:
            await r.delete(SESSION_CONTEXT_PREFIX + user_id)
        except Exception:
            pass
    _ctx_memory.pop(user_id, None)
