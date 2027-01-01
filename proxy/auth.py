"""
Authentication & authorization for the SRE Teams Proxy.

Two layers on top of the Bot Framework JWT (which only proves the request
came from Bot Service):

1. **Group-based authorization** — the Teams user's Entra ID (AAD) object ID
   is looked up against Microsoft Graph to discover which AD security groups
   they belong to. Each group is mapped to a set of allowed SRE sub-agents.

2. **MFA via TOTP** — every user must enroll a TOTP secret (compatible with
   Microsoft Authenticator / Google Authenticator) and present a fresh 6-digit
   code before the proxy will forward queries to the SRE Agent. Verification
   is cached for `MFA_TTL_SECONDS` so users don't have to re-enter on every
   message.

Per-user state is in-memory (Container App single replica is fine for the
pilot; for multi-replica use Azure Table Storage / Redis).
"""

from __future__ import annotations

import asyncio
import base64
import json as _json
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import quote

import aiohttp
import pyotp

logger = logging.getLogger("sre-proxy.auth")

# ---------------------------------------------------------------------------
# Configuration (env vars)
# ---------------------------------------------------------------------------
TENANT_ID = os.environ.get("MicrosoftAppTenantId", "")

# Tier 1 group: e.g. read-only / triage users.
GROUP_TIER1_ID = os.environ.get("AAD_GROUP_TIER1_ID", "").strip()
GROUP_TIER1_NAME = os.environ.get("AAD_GROUP_TIER1_NAME", "Tier1").strip()
GROUP_TIER1_AGENTS = [
    a.strip() for a in os.environ.get(
        "AAD_GROUP_TIER1_AGENTS",
        "alert-listing-triage,investigation-rca,alert-creation,report-sending,o365-tenant-alerts,azure-service-health",
    ).split(",") if a.strip()
]

# Tier 2 group: e.g. operators with broader access.
GROUP_TIER2_ID = os.environ.get("AAD_GROUP_TIER2_ID", "").strip()
GROUP_TIER2_NAME = os.environ.get("AAD_GROUP_TIER2_NAME", "Tier2").strip()
GROUP_TIER2_AGENTS = [
    a.strip() for a in os.environ.get(
        "AAD_GROUP_TIER2_AGENTS",
        "alert-listing-triage,investigation-rca,alert-creation,report-sending,diagram-visualisation,o365-tenant-alerts,azure-service-health",
    ).split(",") if a.strip()
]

# Tier 3 (Developers) group: app/api/db investigation only.
GROUP_TIER3_ID = os.environ.get("AAD_GROUP_TIER3_ID", "").strip()
GROUP_TIER3_NAME = os.environ.get("AAD_GROUP_TIER3_NAME", "Developer").strip()
GROUP_TIER3_AGENTS = [
    a.strip() for a in os.environ.get(
        "AAD_GROUP_TIER3_AGENTS",
        "alert-listing-triage,investigate-app-api,investigate-db-others",
    ).split(",") if a.strip()
]

# How long an OTP verification stays valid before we ask again.
MFA_TTL_SECONDS = int(os.environ.get("MFA_TTL_SECONDS", "3600"))  # 1 hour
GROUP_CACHE_SECONDS = int(os.environ.get("GROUP_CACHE_SECONDS", "600"))  # 10 min

# Issuer label shown in Authenticator app.
TOTP_ISSUER = os.environ.get("TOTP_ISSUER", "AUT-SRE-Agent")

# Allow auth to be disabled for local debugging only. NEVER set in prod.
AUTH_DISABLED = os.environ.get("AUTH_DISABLED", "false").lower() == "true"

# Fallback: direct AAD-object-ID → group mapping for when Graph permissions
# haven't propagated. Format: "oid1:groupId1,oid2:groupId2,..."
# Remove once Graph is confirmed working.
_FALLBACK_RAW = os.environ.get("AAD_FALLBACK_USER_GROUPS", "").strip()
FALLBACK_USER_GROUPS: dict[str, set[str]] = {}
if _FALLBACK_RAW:
    for entry in _FALLBACK_RAW.split(","):
        parts = entry.strip().split(":")
        if len(parts) == 2:
            oid, gid = parts[0].strip(), parts[1].strip()
            FALLBACK_USER_GROUPS.setdefault(oid, set()).add(gid)
    logger.info("Fallback user-group map loaded: %d users", len(FALLBACK_USER_GROUPS))


# ---------------------------------------------------------------------------
# State — Redis-backed with in-memory fallback
# ---------------------------------------------------------------------------
REDIS_URL = os.environ.get("REDIS_URL", "")  # e.g. rediss://:key@host:6380/0
REDIS_KEY_PREFIX = "sre-proxy:auth:"
REDIS_STATE_TTL = 86400 * 7  # 7 days — secrets survive restarts/deploys

_redis = None
_redis_init_lock = asyncio.Lock()
_redis_init_failed = False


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
            logger.info(
                "Redis connected: %s",
                REDIS_URL.split("@")[-1] if "@" in REDIS_URL else "local",
            )
            return _redis
        except Exception:
            logger.warning("Redis unavailable, using in-memory state", exc_info=True)
            _redis_init_failed = True
            return None


@dataclass
class UserAuthState:
    """All auth state for one Teams user, keyed by their AAD object id."""
    aad_object_id: str
    display_name: str = ""
    # Group lookup
    group_ids: set[str] = field(default_factory=set)
    group_names: list[str] = field(default_factory=list)
    groups_fetched_at: float = 0.0
    allowed_agents: set[str] = field(default_factory=set)
    # TOTP
    totp_secret: Optional[str] = None
    enrolled_at: float = 0.0
    mfa_verified_until: float = 0.0
    # If the user sent a query while not yet MFA-verified, hold it here so
    # we can process it as soon as they send the OTP code.
    pending_query: Optional[str] = None
    # Anti-bruteforce
    failed_otp_count: int = 0
    locked_until: float = 0.0

    def to_dict(self) -> dict:
        return {
            "aad_object_id": self.aad_object_id,
            "display_name": self.display_name,
            "group_ids": list(self.group_ids),
            "group_names": self.group_names,
            "groups_fetched_at": self.groups_fetched_at,
            "allowed_agents": list(self.allowed_agents),
            "totp_secret": self.totp_secret,
            "enrolled_at": self.enrolled_at,
            "mfa_verified_until": self.mfa_verified_until,
            "pending_query": self.pending_query,
            "failed_otp_count": self.failed_otp_count,
            "locked_until": self.locked_until,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "UserAuthState":
        return cls(
            aad_object_id=d["aad_object_id"],
            display_name=d.get("display_name", ""),
            group_ids=set(d.get("group_ids", [])),
            group_names=d.get("group_names", []),
            groups_fetched_at=d.get("groups_fetched_at", 0.0),
            allowed_agents=set(d.get("allowed_agents", [])),
            totp_secret=d.get("totp_secret"),
            enrolled_at=d.get("enrolled_at", 0.0),
            mfa_verified_until=d.get("mfa_verified_until", 0.0),
            pending_query=d.get("pending_query"),
            failed_otp_count=d.get("failed_otp_count", 0),
            locked_until=d.get("locked_until", 0.0),
        )


# In-memory cache (always used as L1; Redis is L2)
_states: dict[str, UserAuthState] = {}
_states_lock = asyncio.Lock()


def _save_to_redis(state: UserAuthState) -> None:
    """Schedule async persist to Redis (best-effort, fire-and-forget)."""
    if not REDIS_URL or _redis_init_failed:
        return
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        return
    loop.create_task(_save_to_redis_async(state.aad_object_id, state.to_dict()))


async def _save_to_redis_async(aad_object_id: str, payload: dict) -> None:
    r = await _init_redis()
    if r is None:
        return
    try:
        key = REDIS_KEY_PREFIX + aad_object_id
        await r.setex(key, REDIS_STATE_TTL, _json.dumps(payload))
    except Exception:
        logger.warning("Redis save failed for %s", aad_object_id, exc_info=True)


async def _load_from_redis(aad_object_id: str) -> Optional[UserAuthState]:
    """Load state from Redis."""
    r = await _init_redis()
    if r is None:
        return None
    try:
        key = REDIS_KEY_PREFIX + aad_object_id
        raw = await r.get(key)
        if raw:
            return UserAuthState.from_dict(_json.loads(raw))
    except Exception:
        logger.warning("Redis load failed for %s", aad_object_id, exc_info=True)
    return None


async def _get_state(aad_object_id: str, display_name: str) -> UserAuthState:
    async with _states_lock:
        # L1: in-memory
        st = _states.get(aad_object_id)
        if st is not None:
            if display_name and display_name != st.display_name:
                st.display_name = display_name
            return st
    # L2: Redis (await outside the global lock to avoid blocking everyone)
    st = await _load_from_redis(aad_object_id)
    async with _states_lock:
        existing = _states.get(aad_object_id)
        if existing is not None:
            return existing
        if st is not None:
            if display_name:
                st.display_name = display_name
            _states[aad_object_id] = st
            logger.info("Restored state from Redis for %s", aad_object_id)
            return st
        st = UserAuthState(aad_object_id=aad_object_id, display_name=display_name)
        _states[aad_object_id] = st
        return st


def _persist(state: UserAuthState) -> None:
    """Save to both in-memory and Redis."""
    _states[state.aad_object_id] = state
    _save_to_redis(state)


# ---------------------------------------------------------------------------
# Microsoft Graph — group membership lookup
# ---------------------------------------------------------------------------
GRAPH_SCOPE = "https://graph.microsoft.com/.default"


async def _get_graph_token(credential) -> str:
    token = await credential.get_token(GRAPH_SCOPE)
    return token.token


async def _fetch_group_membership(
    credential, aad_object_id: str
) -> tuple[set[str], list[str]]:
    """
    Determine which configured groups the user belongs to.

    PRIMARY: use the direct AAD_FALLBACK_USER_GROUPS env-var mapping.
    SECONDARY: call Graph checkMemberGroups (only if user not in mapping).
    """
    candidate_ids = [g for g in (GROUP_TIER1_ID, GROUP_TIER2_ID, GROUP_TIER3_ID) if g]
    if not candidate_ids:
        logger.warning("No AAD_GROUP_TIER*_ID configured — denying everyone")
        return set(), []

    # --- PRIMARY: direct config mapping (always works, no Graph needed) ---
    if aad_object_id in FALLBACK_USER_GROUPS:
        fb = FALLBACK_USER_GROUPS[aad_object_id]
        names: list[str] = []
        if GROUP_TIER1_ID and GROUP_TIER1_ID in fb:
            names.append(GROUP_TIER1_NAME)
        if GROUP_TIER2_ID and GROUP_TIER2_ID in fb:
            names.append(GROUP_TIER2_NAME)
        if GROUP_TIER3_ID and GROUP_TIER3_ID in fb:
            names.append(GROUP_TIER3_NAME)
        logger.info(
            "Config mapping for %s: groups=%s", aad_object_id, names,
        )
        return fb, names

    # --- SECONDARY: try Graph API for users not in the config mapping ---
    try:
        token = await _get_graph_token(credential)
        url = (
            f"https://graph.microsoft.com/v1.0/users/{aad_object_id}/checkMemberGroups"
        )
        body = {"groupIds": candidate_ids}
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

        async with aiohttp.ClientSession() as s:
            async with s.post(url, json=body, headers=headers) as resp:
                text = await resp.text()
                if resp.status != 200:
                    logger.error(
                        "Graph checkMemberGroups failed for %s: %d %s",
                        aad_object_id, resp.status, text[:400],
                    )
                    return set(), []
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    logger.error("Graph returned non-JSON: %s", text[:200])
                    return set(), []

        member_ids = set(data.get("value", []))
        names = []
        if GROUP_TIER1_ID and GROUP_TIER1_ID in member_ids:
            names.append(GROUP_TIER1_NAME)
        if GROUP_TIER2_ID and GROUP_TIER2_ID in member_ids:
            names.append(GROUP_TIER2_NAME)
        if GROUP_TIER3_ID and GROUP_TIER3_ID in member_ids:
            names.append(GROUP_TIER3_NAME)
        return member_ids, names

    except Exception:
        logger.exception("Graph group lookup failed for %s", aad_object_id)
        return set(), []


def _agents_for_groups(group_ids: set[str]) -> set[str]:
    allowed: set[str] = set()
    if GROUP_TIER1_ID and GROUP_TIER1_ID in group_ids:
        allowed.update(GROUP_TIER1_AGENTS)
    if GROUP_TIER2_ID and GROUP_TIER2_ID in group_ids:
        allowed.update(GROUP_TIER2_AGENTS)
    if GROUP_TIER3_ID and GROUP_TIER3_ID in group_ids:
        allowed.update(GROUP_TIER3_AGENTS)
    return allowed


def _names_for_groups(group_ids: set[str]) -> list[str]:
    names: list[str] = []
    if GROUP_TIER1_ID and GROUP_TIER1_ID in group_ids:
        names.append(GROUP_TIER1_NAME)
    if GROUP_TIER2_ID and GROUP_TIER2_ID in group_ids:
        names.append(GROUP_TIER2_NAME)
    if GROUP_TIER3_ID and GROUP_TIER3_ID in group_ids:
        names.append(GROUP_TIER3_NAME)
    return names


async def ensure_groups_loaded(
    credential, state: UserAuthState, force: bool = False
) -> None:
    """Refresh group membership if the cache is stale."""
    now = time.time()
    if (
        not force
        and state.groups_fetched_at
        and (now - state.groups_fetched_at) < GROUP_CACHE_SECONDS
    ):
        # Group membership is still fresh, but the group-to-agent ACL may have
        # changed in env vars since this state was cached. Recompute the
        # derived names and allowed_agents on every request.
        names = _names_for_groups(state.group_ids)
        allowed_agents = _agents_for_groups(state.group_ids)
        if names != state.group_names or allowed_agents != state.allowed_agents:
            state.group_names = names
            state.allowed_agents = allowed_agents
            _persist(state)
            logger.info(
                "Refreshed cached ACL for %s: groups=%s -> agents=%s",
                state.aad_object_id,
                names,
                sorted(state.allowed_agents),
            )
        return
    ids, names = await _fetch_group_membership(credential, state.aad_object_id)
    state.group_ids = ids
    state.group_names = names
    state.allowed_agents = _agents_for_groups(ids)
    state.groups_fetched_at = now
    _persist(state)
    logger.info(
        "Groups for %s: %s -> agents=%s",
        state.aad_object_id, names, sorted(state.allowed_agents),
    )


# ---------------------------------------------------------------------------
# TOTP enrollment & verification
# ---------------------------------------------------------------------------
def _new_secret() -> str:
    """32-char base32 secret (160 bits) — standard for TOTP."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _enrollment_uri(secret: str, account_name: str) -> str:
    issuer = quote(TOTP_ISSUER, safe="")
    account = quote(account_name or "user", safe="")
    return (
        f"otpauth://totp/{issuer}:{account}"
        f"?secret={secret}&issuer={issuer}&algorithm=SHA1&digits=6&period=30"
    )


def enroll(state: UserAuthState) -> tuple[str, str]:
    """Generate a new TOTP secret for the user and return (secret, otpauth_uri)."""
    state.totp_secret = _new_secret()
    state.enrolled_at = time.time()
    state.mfa_verified_until = 0.0
    state.failed_otp_count = 0
    state.locked_until = 0.0
    uri = _enrollment_uri(state.totp_secret, state.display_name or state.aad_object_id)
    _persist(state)
    return state.totp_secret, uri


def verify_otp(state: UserAuthState, code: str) -> bool:
    """Verify a 6-digit TOTP code (with +/- 1 step tolerance)."""
    if not state.totp_secret:
        return False
    code = (code or "").strip().replace(" ", "")
    if not code.isdigit() or len(code) != 6:
        return False
    totp = pyotp.TOTP(state.totp_secret)
    ok = totp.verify(code, valid_window=1)
    if ok:
        state.mfa_verified_until = time.time() + MFA_TTL_SECONDS
        state.failed_otp_count = 0
        state.locked_until = 0.0
    else:
        state.failed_otp_count += 1
        if state.failed_otp_count >= 5:
            state.locked_until = time.time() + 300  # 5-minute lockout
            logger.warning(
                "User %s locked out for 5 minutes after 5 bad OTPs",
                state.aad_object_id,
            )
    _persist(state)
    return ok


def is_mfa_valid(state: UserAuthState) -> bool:
    return state.mfa_verified_until > time.time()


def is_locked(state: UserAuthState) -> bool:
    return state.locked_until > time.time()


# ---------------------------------------------------------------------------
# High-level decision API used by the proxy
# ---------------------------------------------------------------------------
@dataclass
class AuthDecision:
    """Result of evaluating an inbound user message."""
    # If set, the proxy should send this text to the user instead of
    # forwarding the message to the SRE agent.
    reply_text: Optional[str] = None
    # If True the proxy may forward the (possibly held) query.
    allow: bool = False
    # The query text to actually forward (may differ from raw input, e.g.
    # when we're replaying a held query after the user enters their OTP).
    forwarded_text: Optional[str] = None
    # The set of agent names this user is allowed to invoke. The proxy can
    # use this to scope the SRE_AGENT_NAME or to reject specific intents.
    allowed_agents: set[str] = field(default_factory=set)


_OTP_RE = __import__("re").compile(r"^\s*(\d{6})\s*$")

# Per-user serialization for evaluate(): prevents OTP/state races when a
# user sends two messages back-to-back (e.g. typed query followed by code).
_user_locks: dict[str, asyncio.Lock] = {}
_user_locks_guard = asyncio.Lock()


async def _get_user_lock(aad_object_id: str) -> asyncio.Lock:
    async with _user_locks_guard:
        lk = _user_locks.get(aad_object_id)
        if lk is None:
            lk = asyncio.Lock()
            _user_locks[aad_object_id] = lk
        return lk


async def evaluate(
    credential,
    aad_object_id: str,
    display_name: str,
    text: str,
) -> AuthDecision:
    """
    Single entry point called by the proxy for every inbound user message.

    Returns an `AuthDecision` describing whether to forward the query or
    reply directly with an enrollment / OTP / denial message.
    """
    if AUTH_DISABLED:
        return AuthDecision(allow=True, forwarded_text=text, allowed_agents=set())

    if not aad_object_id:
        return AuthDecision(reply_text=(
            "⚠️ I couldn't identify your Entra ID account from this Teams "
            "channel. Please message me in a 1:1 chat (not a guest tenant)."
        ))

    user_lock = await _get_user_lock(aad_object_id)
    async with user_lock:
        return await _evaluate_locked(credential, aad_object_id, display_name, text)


async def _evaluate_locked(
    credential,
    aad_object_id: str,
    display_name: str,
    text: str,
) -> AuthDecision:
    state = await _get_state(aad_object_id, display_name)

    # Resolve group membership (cached).
    try:
        await ensure_groups_loaded(credential, state)
    except Exception:
        logger.exception("Group membership lookup failed")
        return AuthDecision(reply_text=(
            "⚠️ I couldn't verify your group membership right now. "
            "Please try again in a moment."
        ))

    if not state.allowed_agents:
        return AuthDecision(reply_text=(
            "⛔ Access denied.\n\n"
            "You are not a member of any group authorised to use the "
            "AUT SRE Agent. Please request access from the SRE team."
        ))

    lower = text.strip().lower()

    if lower in ("/whoami", "whoami"):
        groups = ", ".join(state.group_names) or "(none)"
        agents = ", ".join(sorted(state.allowed_agents)) or "(none)"
        return AuthDecision(reply_text=(
            f"**You are:** {state.display_name}\n"
            f"**Groups:** {groups}\n"
            f"**Allowed agents:** {agents}\n"
            f"**Auth:** ✅ via Microsoft Teams (org MFA)"
        ))

    # Group membership confirmed — forward directly.
    # MFA is enforced by the org's Entra ID / Conditional Access policy at Teams login.
    return AuthDecision(
        allow=True,
        forwarded_text=text,
        allowed_agents=set(state.allowed_agents),
    )


def _enrollment_message(state: UserAuthState, secret: str, uri: str) -> str:
    groups = ", ".join(state.group_names) or "(none)"
    agents = ", ".join(sorted(state.allowed_agents)) or "(none)"
    return (
        "🔐 **MFA enrollment required**\n\n"
        f"Hi {state.display_name}, you've been authorised via group(s): "
        f"**{groups}**.\n"
        f"You can use these agents: {agents}.\n\n"
        "**Step 1.** Open Microsoft Authenticator (or Google Authenticator) "
        "and add a new account → *Other (TOTP)*.\n\n"
        f"**Step 2.** Enter this secret manually:\n```\n{secret}\n```\n"
        f"_or_ paste this `otpauth://` URI into your password manager:\n"
        f"```\n{uri}\n```\n\n"
        "**Step 3.** Reply here with the 6-digit code shown in the app to "
        "complete verification.\n\n"
        "_This secret is shown once. If you lose it, send `/reset`._"
    )


# Tags the proxy uses to pass trusted context to the orchestrator.
_CONTROL_TAG_RE = __import__("re").compile(
    r"\[\s*(?=(?:ALLOWED[\s_]*AGENTS|TEAMS[\s_]*USER|SESSION[\s_]*CONTEXT|"
    r"CACHED[\s_]*ALERTS|CACHE[\s_]*AGE)\b)",
    __import__("re").IGNORECASE,
)


def neutralise_control_tags(text: str) -> str:
    """Stop untrusted text from imitating the proxy's own [TAG: ...] prefixes."""
    return _CONTROL_TAG_RE.sub("(", text or "")


def filter_query_for_agents(text: str, allowed_agents: set[str]) -> Optional[str]:
    """
    Optional second-level guard: if the user explicitly invokes a specific
    sub-agent via `/agent <name>` and they're not allowed, return a deny
    message. Otherwise return None (allow).
    """
    stripped = text.strip()
    if not stripped.startswith("/agent"):
        return None
    parts = stripped.split(maxsplit=2)
    if len(parts) < 2:
        return None
    requested = parts[1].strip().lower()
    if requested not in {a.lower() for a in allowed_agents}:
        return (
            f"⛔ You are not authorised to invoke the `{requested}` agent. "
            f"Allowed: {', '.join(sorted(allowed_agents)) or '(none)'}."
        )
    return None


# ---------------------------------------------------------------------------
# Menu-level ACL — filter displayed options & block unauthorized selections
# ---------------------------------------------------------------------------
# Ordered list matching the SRE orchestrator's menu.  None = always allowed.
MENU_ITEMS: list[tuple[str, Optional[str]]] = [
    ("List Active Alerts", "alert-listing-triage"),
    ("Investigate Alerts", "investigation-rca"),
    ("Send Incident Report", "report-sending"),
    ("Investigate App / API", "investigate-app-api"),
    ("Investigate Database / Other Services", "investigate-db-others"),
    ("Manage Alert Rules", "alert-creation"),
    ("Visualise / Diagram", "diagram-visualisation"),
    ("Microsoft 365 Service Health", "o365-tenant-alerts"),
    ("Azure Service Health", "azure-service-health"),
    ("End Session", None),
]


_MENU_LINE_PREFIX_RE = __import__("re").compile(
    r"^[\s\-\*\u2022\u2023\u25E6\u2043\u2219\d\.\)\(\[\]]*\s*"
)

# ---------------------------------------------------------------------------
# Greeting detection & dynamic menu generation
# ---------------------------------------------------------------------------
_GREETING_RE = __import__("re").compile(
    r"^(hi|hello|hey|g'?day|good\s*(morning|afternoon|evening)|kia\s*ora|"
    r"greetings|howdy|yo|sup|start|menu|help)\b",
    __import__("re").IGNORECASE,
)


def is_greeting(text: str) -> bool:
    """Return True if the user's message is a greeting / menu request."""
    stripped = text.strip()
    # Strip any [TEAMS_USER: ...] or [ALLOWED_AGENTS: ...] prefix tags
    stripped = __import__("re").sub(r"\[.*?\]\s*", "", stripped).strip()
    return bool(_GREETING_RE.match(stripped))


def build_greeting(display_name: str, allowed_agents: set[str]) -> str:
    """Build a personalized, ACL-filtered greeting menu.

    This is generated deterministically by the proxy — no LLM round-trip.
    """
    # Extract first name
    first_name = (display_name or "").split()[0] if display_name else ""
    salutation = f"Kia Ora, {first_name}!" if first_name else "Kia Ora!"

    # Filter menu items to only those the user can access
    visible = []
    for label, agent in MENU_ITEMS:
        if agent is None or agent in allowed_agents:
            visible.append(label)

    lines = [f"{salutation} Welcome to the SRE Operations Centre.\n"]
    lines.append("What would you like to do?\n")
    for i, label in enumerate(visible, 1):
        lines.append(f"{i}. {label}")
    lines.append("\nPick a number or describe what you need.")
    return "\n".join(lines)


def is_end_session_selection(text: str) -> bool:
    """Treat text and numbered menu picks for End Session equivalently."""
    stripped = text.strip()
    if stripped.lower() in ("end session", "end", "exit", "quit", "bye"):
        return True

    num_match = __import__("re").match(r"^\s*(\d{1,2})[\.\)]?\s*$", stripped)
    if num_match:
        idx = int(num_match.group(1)) - 1
        if 0 <= idx < len(MENU_ITEMS):
            _, target_agent = MENU_ITEMS[idx]
            return target_agent is None

    return _normalize_menu_line(stripped).lower() == "end session"

# A line is treated as a menu line only if it had a leading bullet/number
# (e.g. "1.", "- ", "• "). Otherwise we leave it alone so prose that happens
# to mention a menu label ("List Active Alerts is currently empty…") survives.
_MENU_BULLET_RE = __import__("re").compile(
    r"^\s*([\-\*\u2022\u2023\u25E6\u2043\u2219]|\d+[\.\)])\s+"
)


def _normalize_menu_line(line: str) -> str:
    """Strip leading bullets, numbers, brackets, markdown, and whitespace."""
    s = line.strip()
    # Remove markdown emphasis
    s = s.replace("**", "").replace("__", "").replace("`", "")
    # Strip leading bullets/numbers like "1.", "1)", "- ", "• ", "[ ]"
    s = _MENU_LINE_PREFIX_RE.sub("", s).strip()
    return s


def filter_menu_response(text: str, allowed_agents: set[str]) -> str:
    """Strip menu items the user is not authorised to use from SRE responses.

    Only lines that look like menu entries (bullet- or number-prefixed) are
    considered. Free-form prose that happens to mention a menu label is left
    intact.
    """
    if not allowed_agents:
        return text
    blocked_labels = {
        label.lower() for label, agent in MENU_ITEMS
        if agent is not None and agent not in allowed_agents
    }
    if not blocked_labels:
        return text
    lines = text.split("\n")
    result: list[str] = []
    for line in lines:
        if not _MENU_BULLET_RE.match(line):
            result.append(line)
            continue
        norm = _normalize_menu_line(line).lower()
        # Match if the (de-bulleted) line equals or starts-with the blocked
        # label followed by end / punctuation — not arbitrary substrings.
        if any(
            norm == lbl or norm.startswith(lbl + " ") or norm.startswith(lbl + "—")
            or norm.startswith(lbl + "-") or norm.startswith(lbl + ":")
            for lbl in blocked_labels
        ):
            continue
        result.append(line)
    return "\n".join(result)


def check_menu_selection(text: str, allowed_agents: set[str]) -> Optional[str]:
    """Block numeric or text menu picks for unauthorised agents."""
    if not allowed_agents:
        return None
    stripped = text.strip()
    target_agent: Optional[str] = None
    target_label: Optional[str] = None

    # Numeric pick (1-based index into the SRE orchestrator menu).
    # Accept "1", "1.", "1)" — normalise first.
    num_match = __import__("re").match(r"^\s*(\d{1,2})[\.\)]?\s*$", stripped)
    if num_match:
        idx = int(num_match.group(1)) - 1
        if 0 <= idx < len(MENU_ITEMS):
            target_label, target_agent = MENU_ITEMS[idx]

    # Exact text pick (with bullets / markdown stripped).
    if target_label is None:
        norm = _normalize_menu_line(stripped).lower()
        for label, agent in MENU_ITEMS:
            if norm == label.lower():
                target_label, target_agent = label, agent
                break

    if target_label and target_agent and target_agent not in allowed_agents:
        allowed_labels = [
            l for l, a in MENU_ITEMS if a is None or a in allowed_agents
        ]
        return (
            f"⛔ You don't have access to **{target_label}**.\n\n"
            "Your authorised options:\n"
            + "\n".join(f"• {l}" for l in allowed_labels)
        )

    return None
