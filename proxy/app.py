"""
Teams-to-ThreadAPI Proxy for Azure SRE Agent.

Architecture:
  Teams user -> Bot Service -> THIS PROXY (/api/messages) -> Thread API -> SRE Agent

Features:
  - Per-user session management (reuses threads within 2-min activity window)
  - Filters out internal reasoning/thinking messages
  - Validates Bot Framework JWT tokens
  - Sends typing indicators during processing
"""

import asyncio
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass  # noqa: F401  (kept for future use)
from typing import Optional

import jwt  # PyJWT — for token validation
import aiohttp
from aiohttp import web
from azure.identity.aio import ManagedIdentityCredential, DefaultAzureCredential

import auth  # local: group authorization + TOTP MFA
import images  # local: extract & embed diagrams/images for Teams
import sessions  # local: Redis-backed per-user session store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
    force=True,
)
logger = logging.getLogger("sre-proxy")
logger.info("=== SRE Teams Proxy starting ===")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
MICROSOFT_APP_ID = os.environ.get("MicrosoftAppId", "")
MICROSOFT_APP_TYPE = os.environ.get("MicrosoftAppType", "UserAssignedMSI")
MICROSOFT_APP_TENANT_ID = os.environ.get("MicrosoftAppTenantId", "")
SRE_PLATFORM_URL = os.environ.get("SRE_PLATFORM_URL", "")
SRE_PLATFORM_AUDIENCE = os.environ.get(
    "SRE_PLATFORM_AUDIENCE", "59f0a04a-b322-4310-adc9-39ac41e9631e"
)
SRE_AGENT_NAME = os.environ.get("SRE_AGENT_NAME", "")  # Empty = use default agent
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL_SECONDS", "3"))
POLL_TIMEOUT = int(os.environ.get("POLL_TIMEOUT_SECONDS", "600"))  # 10 minutes max
NO_ACTIVITY_TIMEOUT = int(os.environ.get("NO_ACTIVITY_TIMEOUT_SECONDS", "480"))  # 8 min — only if no msgs at all
MIN_WAIT_BEFORE_IDLE = int(os.environ.get("MIN_WAIT_SECONDS", "60"))  # Don't accept Idle until 60s
TYPING_INTERVAL = 15  # Send typing indicator every 15s
SESSION_TIMEOUT = int(os.environ.get("SESSION_TIMEOUT_SECONDS", "600"))  # 10 minutes
PORT = int(os.environ.get("PORT", "3978"))

if not MICROSOFT_APP_ID or not SRE_PLATFORM_URL:
    logger.fatal("MicrosoftAppId and SRE_PLATFORM_URL are required")
    sys.exit(1)

logger.info(
    "Config: AppId=%s..., Platform=%s, Agent=%s, SessionTimeout=%ds",
    MICROSOFT_APP_ID[:8], SRE_PLATFORM_URL[:50], SRE_AGENT_NAME, SESSION_TIMEOUT
)

# ---------------------------------------------------------------------------
# Session Management
# ---------------------------------------------------------------------------
# Per-user session metadata (last activity, recent thread ids, message count)
# is stored in Azure Cache for Redis via the `sessions` module with a sliding
# 10-minute TTL. The Thread API still requires a new thread per user message,
# but the session record gives us multi-replica continuity, observability,
# and an authoritative "is this user idle?" signal.


# ---------------------------------------------------------------------------
# Shared HTTP client (connection pooling)
# ---------------------------------------------------------------------------
# A single aiohttp.ClientSession is reused across all outbound HTTP calls so
# that TCP/TLS connections are pooled (keep-alive). Created on app startup
# and closed on shutdown; access via `get_http_session()`.
_http_session: Optional[aiohttp.ClientSession] = None


def get_http_session() -> aiohttp.ClientSession:
    """Return the shared aiohttp ClientSession; create on first use."""
    global _http_session
    if _http_session is None or _http_session.closed:
        timeout = aiohttp.ClientTimeout(total=120, connect=10)
        connector = aiohttp.TCPConnector(limit=64, ttl_dns_cache=300)
        _http_session = aiohttp.ClientSession(timeout=timeout, connector=connector)
        logger.info("Created shared aiohttp ClientSession (pool=64)")
    return _http_session


async def _close_http_session(_app: web.Application) -> None:
    global _http_session
    if _http_session is not None and not _http_session.closed:
        await _http_session.close()
        logger.info("Closed shared aiohttp ClientSession")


# ---------------------------------------------------------------------------
# Bot Framework Token Validation
# ---------------------------------------------------------------------------
BF_OPENID_METADATA = "https://login.botframework.com/v1/.well-known/openidconfiguration"
BF_VALID_ISSUERS = [
    "https://api.botframework.com",
    "https://sts.windows.net/<GUID>/",
    "https://login.microsoftonline.com/<GUID>/v2.0",
    "https://sts.windows.net/<GUID>/",
    "https://login.microsoftonline.com/<GUID>/v2.0",
]

_jwks_cache = {}
_jwks_cache_time = 0
JWKS_CACHE_TTL = 3600


async def _fetch_jwks():
    """Fetch the Bot Framework signing keys from OpenID metadata."""
    global _jwks_cache, _jwks_cache_time
    now = time.time()
    if _jwks_cache and (now - _jwks_cache_time) < JWKS_CACHE_TTL:
        return _jwks_cache

    async with aiohttp.ClientSession() as session:
        async with session.get(BF_OPENID_METADATA) as resp:
            openid_config = await resp.json()
        jwks_uri = openid_config.get("jwks_uri")
        if not jwks_uri:
            raise ValueError("No jwks_uri in OpenID config")
        async with session.get(jwks_uri) as resp:
            jwks_data = await resp.json()

    _jwks_cache = jwks_data
    _jwks_cache_time = now
    logger.info("Fetched JWKS with %d keys", len(jwks_data.get("keys", [])))
    return jwks_data


async def validate_bot_framework_token(auth_header: str) -> bool:
    """Validate the Bot Framework JWT from the Authorization header."""
    if not auth_header.startswith("Bearer "):
        return False

    token = auth_header[7:]

    try:
        unverified_header = jwt.get_unverified_header(token)
        kid = unverified_header.get("kid")
        unverified = jwt.decode(token, options={"verify_signature": False})
        issuer = unverified.get("iss", "")
        audience = unverified.get("aud", "")

        if issuer not in BF_VALID_ISSUERS:
            logger.warning("Invalid issuer: %s", issuer)
            return False

        if audience != MICROSOFT_APP_ID:
            logger.warning("Audience mismatch: got %s, expected %s", audience, MICROSOFT_APP_ID)
            return False

        jwks_data = await _fetch_jwks()
        signing_key = None
        for key_data in jwks_data.get("keys", []):
            if key_data.get("kid") == kid:
                signing_key = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(key_data))
                break

        if not signing_key:
            logger.warning("No matching key for kid=%s", kid)
            return False

        jwt.decode(
            token, signing_key, algorithms=["RS256"],
            audience=MICROSOFT_APP_ID, issuer=BF_VALID_ISSUERS,
            options={"verify_exp": True},
        )
        return True

    except jwt.ExpiredSignatureError:
        logger.warning("Token expired")
        return False
    except jwt.InvalidTokenError as e:
        logger.warning("Invalid token: %s", e)
        return False
    except Exception as e:
        logger.error("Token validation error: %s", e)
        return False


# ---------------------------------------------------------------------------
# Azure Credentials
# ---------------------------------------------------------------------------
_credential = None


def get_credential():
    global _credential
    if _credential is None:
        client_id = os.environ.get("AZURE_CLIENT_ID", MICROSOFT_APP_ID)
        try:
            _credential = ManagedIdentityCredential(client_id=client_id)
            logger.info("Using ManagedIdentityCredential (client_id=%s...)", client_id[:8])
        except Exception:
            logger.warning("ManagedIdentityCredential failed, using DefaultAzureCredential")
            _credential = DefaultAzureCredential()
    return _credential


async def get_sre_token() -> str:
    """Get an Azure AD token for the SRE platform."""
    cred = get_credential()
    token = await cred.get_token(f"{SRE_PLATFORM_AUDIENCE}/.default")
    return token.token


async def get_bf_token() -> str:
    """Get a token for Bot Framework (to send replies back)."""
    cred = get_credential()
    token = await cred.get_token("https://api.botframework.com/.default")
    return token.token


# ---------------------------------------------------------------------------
# Message Filtering — aggressive filtering of internal reasoning/thinking
# ---------------------------------------------------------------------------
# Patterns that indicate internal thinking/reasoning messages to filter out
FILTER_PATTERNS = [
    # Self-narration / thinking aloud — agent describing what it's doing
    r"^(Thinking|Processing|Interpreting|Delegating|Handing off)\b",
    r"^(Let me|I'll |I will |Actually|Hmm|Alright)\b",
    r"^(Investigating|Analyzing|Scanning|Digging)\b",
    r"^(About to|Going to|Will now)\b",
    # Agent orchestration noise
    r"Parallel subagent execution",
    r"Memory Search: Found \d+",
    r"sub-?agent (should|ran|completed|may|finished|returned)",
    r"TaskTool\.TaskToolResult",
    r"ToolOutputs/",
    # SRE platform step markers / internal reasoning
    r"^\[SRE-STEP-\w+\]",
    r"\[TEAMS_USER:",
    r"(does not start with|fallback procedure|resolving user)",
    # Tool/file operations
    r"^Read file:",
    r"tmp/ToolOutputs",
    # Reasoning transitions (kept conservative — must be at line start)
    r"^(This may take|may take a moment)",
]
_filter_regex = re.compile("|".join(FILTER_PATTERNS), re.IGNORECASE)

# Message types that are always internal
_INTERNAL_MSG_TYPES = {"Reasoning", "FunctionCall", "FunctionResult", "ToolCall", "ToolResult"}

# Short messages (under this char count) that don't contain structured content
# are almost always progress narration, not actual results.
# Real answers have tables, bullets, headings, or are long.
SHORT_MSG_THRESHOLD = 250

# Pattern: SRE session-context prefix like [A1B3C5D7] or [64cfaf09-469d-...]
# Messages with this prefix are REAL agent responses, never progress narration.
_SESSION_PREFIX_RE = re.compile(r"^\[[0-9a-fA-F]{6,}")


def _has_structured_content(text: str) -> bool:
    """Check if text contains structured formatting that indicates a real response."""
    indicators = [
        "\n",       # Multi-line
        "|",        # Table separator
        "•",        # Bullet
        "**",       # Bold (markdown)
        "---",      # Horizontal rule
        "1.",       # Numbered list
        "- ",       # Dash list
        "ALT-",     # Alert ID reference in results
        "Sev0", "Sev1", "Sev2", "Sev3", "Sev4",  # Severity
        "Recommendation",
        "Root Cause",
        "Investigation",
        "Summary",
        "?",        # Questions — real responses ask the user something
        "Kia Ora",  # SRE greeting
        "would you like",
        "Pick a number",
        "Type '",   # Action prompts like "Type 'fix' to..."
        "options",
    ]
    return any(ind in text for ind in indicators)


def is_internal_message(text: str, msg_type: str) -> bool:
    """Check if a message is internal reasoning that should be filtered."""
    # Known internal message types
    if msg_type in _INTERNAL_MSG_TYPES:
        return True
    # Empty messages
    if not text or not text.strip():
        return True
    stripped = text.strip()
    # Very short messages are usually status updates (< 5 chars like "Done")
    # unless they look like a menu option number
    if len(stripped) < 5 and not stripped.isdigit():
        return True
    # Messages with an SRE session-context prefix are always real responses.
    if _SESSION_PREFIX_RE.match(stripped):
        return False
    # Check if text matches internal thinking patterns
    if _filter_regex.search(stripped[:300]):
        return True
    # Short messages without structured content are progress narration
    if len(stripped) < SHORT_MSG_THRESHOLD and not _has_structured_content(stripped):
        return True
    return False


# ---------------------------------------------------------------------------
# Response line-level cleanup (for metadata embedded in substantive messages)
# ---------------------------------------------------------------------------
_LINE_STRIP_PATTERNS = [
    re.compile(r"^\[SRE-STEP-\w+\]"),            # Step markers (decimal or hex)
    re.compile(r"^\[[0-9a-f]{8}-[0-9a-f]{4}-", re.IGNORECASE),   # UUID session headers
    re.compile(r"^\[[0-9a-fA-F]{6,}\]\s*"),       # Short hex session prefix [A1B3C5D7]
    re.compile(r"^Session started:"),               # Session started lines
]

# Inline strip: remove a leading [hex] tag (with trailing space) from the
# very first line of a response so users don't see "[A1B3C5D7] Kia Ora…".
_INLINE_HEX_PREFIX_RE = re.compile(r"^\[[0-9a-fA-F]{6,}\]\s*")


def _clean_response_lines(text: str) -> str:
    """Remove internal metadata lines from agent responses."""
    lines = text.split("\n")
    cleaned = [
        line for line in lines
        if not any(p.search(line.strip()) for p in _LINE_STRIP_PATTERNS)
    ]
    out = "\n".join(cleaned).strip()
    # Also strip an inline hex prefix from the first line (in case the prefix
    # is followed by real content on the same line, which the line-level
    # filter above would have deleted entirely).
    if out:
        first, _, rest = out.partition("\n")
        first = _INLINE_HEX_PREFIX_RE.sub("", first)
        out = first + ("\n" + rest if rest else "")
    return out


# ---------------------------------------------------------------------------
# Thread API Interaction
# ---------------------------------------------------------------------------
async def _create_thread(user_id: str, display_name: str, initial_text: str) -> Optional[str]:
    """Create a new thread in the SRE Agent platform."""
    token = await get_sre_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    start_msg = {
        "text": initial_text,
        "userId": user_id,
        "displayName": display_name,
    }
    if SRE_AGENT_NAME:
        start_msg["agent"] = SRE_AGENT_NAME

    payload = {
        "startMessage": start_msg,
        "source": "Conversation",
        "threadOrigin": "UserInitiated",
    }

    session = get_http_session()
    create_url = f"{SRE_PLATFORM_URL}/api/v1/threads"
    async with session.post(create_url, headers=headers, json=payload) as resp:
        if resp.status not in (200, 201):
            body = await resp.text()
            logger.error("Thread create failed: %d %s", resp.status, body[:500])
            return None
        data = await resp.json()

    thread_id = data.get("id") or data.get("threadId")
    logger.info("Thread created: %s", thread_id)
    return thread_id


async def send_message_to_thread(thread_id: str, user_id: str, 
                                  display_name: str, text: str) -> bool:
    """Send a follow-up message to an existing thread."""
    token = await get_sre_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    payload = {
        "text": text,
        "userId": user_id,
        "displayName": display_name,
        "role": "User",
    }

    session = get_http_session()
    url = f"{SRE_PLATFORM_URL}/api/v1/threads/{thread_id}/messages"
    async with session.post(url, headers=headers, json=payload) as resp:
        if resp.status not in (200, 201):
            body = await resp.text()
            logger.error("Message send failed: %d %s", resp.status, body[:500])
            return False
        logger.info("Message sent to thread %s", thread_id[:8])
        return True


async def poll_for_response(thread_id: str, user_id: str, 
                            initial_seen_ids: set,
                            teams_ctx: Optional[dict] = None) -> tuple[str, list]:
    """
    Poll the thread for new agent responses.
    
    Strategy: wait for thread to reach Idle state, then collect ONLY
    substantive agent messages (filtering all internal reasoning).
    If the thread stays busy too long, return what we have.
    
    teams_ctx: optional dict with {service_url, conversation_id, bot_id}
               to send typing indicators while waiting.

    Returns (text, image_refs) — image_refs is a list of `images.ImageRef`
    objects discovered across all substantive agent messages.
    """
    token = await get_sre_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    messages_url = (
        f"{SRE_PLATFORM_URL}/api/v1/threads/{thread_id}/messages"
        f"?skip=0&top=100&orderby=timestamp"
    )
    
    # poll_seen tracks ALL message IDs seen during polling (including internal)
    # This is separate from initial_seen_ids which tracks what the user already saw
    poll_seen: set[str] = set()
    elapsed = 0
    last_activity_time = time.time()  # ANY message (including internal) resets this
    last_typing_time = 0.0
    thread_reached_idle = False
    saw_processing = False  # True once thread transitions to Processing/non-Idle

    session = get_http_session()
    if True:  # keep original indent block for diff minimisation
        while elapsed < POLL_TIMEOUT:
            await asyncio.sleep(POLL_INTERVAL)
            elapsed += POLL_INTERVAL

            # Send typing indicator every TYPING_INTERVAL seconds
            if teams_ctx and (time.time() - last_typing_time) > TYPING_INTERVAL:
                try:
                    asyncio.ensure_future(
                        send_typing(
                            teams_ctx["service_url"],
                            teams_ctx["conversation_id"],
                            teams_ctx["bot_id"],
                        )
                    )
                    last_typing_time = time.time()
                except Exception:
                    pass

            # Refresh token every 60 seconds
            if elapsed % 60 == 0:
                token = await get_sre_token()
                headers["Authorization"] = f"Bearer {token}"

            try:
                async with session.get(messages_url, headers=headers) as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.json()
            except Exception:
                continue

            messages = data.get("value", data) if isinstance(data, dict) else data
            if not isinstance(messages, list):
                messages = []
            thread_state = data.get("state", "") if isinstance(data, dict) else ""

            # Track when agent starts processing (non-Idle state)
            if thread_state and thread_state != "Idle":
                saw_processing = True

            # Track ALL new messages (including internal/reasoning) for activity detection
            # This is critical: internal messages prove the agent is still working
            for m in messages:
                mid = m.get("id", "")
                if mid and mid not in poll_seen and mid not in initial_seen_ids:
                    poll_seen.add(mid)
                    last_activity_time = time.time()  # Agent is still working

            if elapsed % 15 == 0:
                logger.info(
                    "Thread %s: polling %ds, state=%s, new_msgs=%d, saw_processing=%s",
                    thread_id[:8], elapsed, thread_state, len(poll_seen), saw_processing
                )

            # PRIMARY signal: thread reached Idle state — agent is done
            # BUT: only accept Idle if:
            #   1. We saw the thread enter Processing first (state transition), OR
            #   2. Enough time has passed (MIN_WAIT_BEFORE_IDLE) to avoid
            #      race condition where thread hasn't started processing yet
            if thread_state == "Idle" and (saw_processing or elapsed >= MIN_WAIT_BEFORE_IDLE):
                thread_reached_idle = True
                # Grace period for final messages to flush
                await asyncio.sleep(3)
                # Re-fetch to get any final messages
                try:
                    async with session.get(messages_url, headers=headers) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            messages = data.get("value", data) if isinstance(data, dict) else data
                            if not isinstance(messages, list):
                                messages = []
                except Exception:
                    pass
                logger.info("Thread %s: reached Idle at %ds (saw_processing=%s)", thread_id[:8], elapsed, saw_processing)
                break

            # LAST RESORT: if absolutely no activity (no messages at all) for 4 min, bail
            no_activity_elapsed = time.time() - last_activity_time
            if no_activity_elapsed > NO_ACTIVITY_TIMEOUT:
                logger.warning(
                    "Thread %s: no activity for %ds, giving up",
                    thread_id[:8], int(no_activity_elapsed)
                )
                break

    # --- Post-processing: extract only substantive agent messages ---
    all_agent_texts: list[str] = []
    all_image_refs: list = []  # list[images.ImageRef]
    all_seen: set[str] = set(initial_seen_ids)  # start with previously-seen
    all_seen.update(poll_seen)  # add everything we saw during polling
    
    for m in messages:
        mid = m.get("id", "")
        all_seen.add(mid)
        
        role = (m.get("role") or m.get("author", {}).get("role", "")).lower()
        msg_type = m.get("messageType", "")
        text = m.get("text", m.get("content", ""))

        # Skip user messages and already-seen messages (from prior interactions)
        if role in ("user", ""):
            continue
        if mid in initial_seen_ids:
            continue

        # Diagnostic: log message shape if it looks image-related so we can
        # tune the extractor against real platform payloads.
        try:
            if (
                m.get("attachments")
                or m.get("isImageContent")
                or (isinstance(text, str) and any(
                    s in text.lower()
                    for s in (".png", ".jpg", "threadfiles", "/api/files/", "diagram", "![")
                ))
            ):
                logger.info(
                    "Image-bearing msg keys=%s atts=%s text_head=%r",
                    sorted(m.keys()),
                    json.dumps(m.get("attachments"))[:400] if m.get("attachments") else None,
                    (text or "")[:300] if isinstance(text, str) else type(text).__name__,
                )
        except Exception:
            pass

        # Always pull images out (even if the surrounding text is filtered).
        msg_images = images.extract_from_message(m)
        if msg_images:
            all_image_refs.extend(msg_images)

        # Skip internal reasoning/thinking messages
        if is_internal_message(text, msg_type):
            logger.info("Filtered [%s]: %.100s", msg_type or "agent", (text or "")[:100])
            continue

        if text and text.strip():
            # Strip ![](url) and ```mermaid``` since we'll attach them.
            cleaned = images.strip_image_markdown(text.strip())
            if cleaned:
                all_agent_texts.append(cleaned)

    # Update session with ALL seen message IDs (so next interaction skips them)
    # NOTE: dead code path removed — each user message starts a new thread, so
    # there is no cross-thread seen_ids state to maintain.

    logger.info(
        "Thread %s: %d substantive messages after filtering (idle=%s, elapsed=%ds)",
        thread_id[:8], len(all_agent_texts), thread_reached_idle, elapsed
    )

    if not all_agent_texts:
        return (
            "The SRE Agent is still processing your request. "
            f"Check the thread here: {SRE_PLATFORM_URL}/#/threads/{thread_id}"
        ), all_image_refs

    # Deduplicate identical consecutive messages (platform sometimes sends duplicates)
    deduped: list[str] = []
    for t in all_agent_texts:
        if not deduped or t != deduped[-1]:
            deduped.append(t)
    all_agent_texts = deduped

    # If there are multiple parts, often the LAST one is the final answer
    # and earlier ones are intermediate. Return last substantive message
    # if they're clearly sequential reasoning, otherwise join them.
    if len(all_agent_texts) == 1:
        return all_agent_texts[0], all_image_refs
    
    # Check if earlier messages look like intermediate steps leading to final answer
    # Heuristic: if the last message is significantly longer or contains formatting
    # (bullets, headers, etc.), it's likely the real response
    last_msg = all_agent_texts[-1]
    if (
        len(last_msg) > 100 
        or any(marker in last_msg for marker in ["\n", "\u2022", "**", "|", "---", "1.", "- "])
    ):
        return last_msg, all_image_refs
    
    # Otherwise return all substantive messages joined
    return "\n\n".join(all_agent_texts), all_image_refs


# Detect alert-listing intent from user text (fast regex match)
_ALERT_LIST_RE = re.compile(
    r"\b(list\s*(active\s*)?alerts?|show\s*alerts?|active\s*alerts?|alert\s*list|option\s*1)\b",
    re.IGNORECASE,
)


def _is_alert_listing_request(text: str) -> bool:
    return bool(_ALERT_LIST_RE.search(text))


async def handle_user_message(user_id: str, display_name: str, text: str,
                              teams_ctx: Optional[dict] = None,
                              allowed_agents: Optional[set] = None) -> tuple[str, list]:
    """Handle a user message — always creates a new thread.
    
    The Thread API POST /messages endpoint does NOT trigger the agent.
    Only POST /threads with a startMessage activates processing.
    So every user message needs a new thread.

    Returns (reply_text, image_refs).
    """
    # Detect explicit "end session" so we can clear the Redis session record.
    if auth.is_end_session_selection(text):
        try:
            await sessions.end_session(user_id)
            await sessions.clear_session_context(user_id)
        except Exception:
            logger.warning("end_session failed for %s", user_id, exc_info=True)
        return "Session ended. Send any message to start a new one.", []

    # Prefix with user identity so the SRE orchestrator knows who is asking
    # Untrusted text must not be able to forge the proxy's control tags.
    text = auth.neutralise_control_tags(text)
    safe_name = re.sub(r"[\[\]\r\n]", " ", display_name)
    prefixed = f"[TEAMS_USER: {safe_name}] {text}"
    # Inject allowed-agent list so the orchestrator enforces tier ACL
    if allowed_agents:
        prefixed = f"[ALLOWED_AGENTS: {','.join(sorted(allowed_agents))}] {prefixed}"

    # Alert results are only shared between users with the same permissions
    alert_scope = ",".join(sorted(allowed_agents or ()))

    # Inject cached alert snapshot for alert-listing requests to speed up repeat scans
    if _is_alert_listing_request(text):
        cached = await sessions.get_cached_alerts(alert_scope)
        if cached:
            age = int(time.time() - cached.get("timestamp", 0))
            prefixed = f"[CACHED_ALERTS: {auth.neutralise_control_tags(json.dumps(cached['alerts']))}] [CACHE_AGE: {age}s] {prefixed}"
            logger.info("Injected cached alerts (age=%ds, count=%d) for user %s",
                        age, len(cached.get("alerts", [])), user_id[:8])

    # Inject session context from previous thread so orchestrator has continuity
    prev_context = await sessions.get_session_context(user_id)
    if prev_context:
        prefixed = f"[SESSION_CONTEXT: {auth.neutralise_control_tags(prev_context)}] {prefixed}"
        logger.info("Injected session context (%d chars) for user %s",
                    len(prev_context), user_id[:8])

    thread_id = await _create_thread(user_id, display_name, prefixed)
    if not thread_id:
        return "Failed to connect to SRE Agent. Please try again.", []

    # Record activity in Redis (sliding 10-min TTL). Best-effort: never block reply.
    try:
        await sessions.record_activity(user_id, display_name=display_name, thread_id=thread_id)
    except Exception:
        logger.warning("session record_activity failed for %s", user_id, exc_info=True)

    # Poll for response with no prior seen IDs (fresh thread)
    reply_text, image_refs = await poll_for_response(thread_id, user_id, set(), teams_ctx=teams_ctx)

    # Save agent response as session context for next message continuity
    if reply_text:
        try:
            await sessions.set_session_context(user_id, reply_text)
        except Exception:
            logger.warning("Failed to save session context for %s", user_id[:8], exc_info=True)

    # Cache alert results for cross-user reuse (best-effort)
    if _is_alert_listing_request(text) and reply_text and "ALT-" in reply_text:
        try:
            await sessions.set_cached_alerts({
                "timestamp": time.time(),
                "alerts": reply_text,
                "thread_id": thread_id,
            }, alert_scope)
            logger.info("Cached alert results for cross-user reuse")
        except Exception:
            logger.warning("Failed to cache alert results", exc_info=True)

    return reply_text, image_refs


# ---------------------------------------------------------------------------
# Send Reply to Teams
# ---------------------------------------------------------------------------
async def send_reply(service_url: str, conversation_id: str,
                     activity_id: str, recipient: dict,
                     bot_id: str, text: str,
                     attachments: Optional[list] = None):
    """Send a reply activity back to Bot Framework / Teams.

    `attachments` is an optional list of Bot-Framework Attachment dicts
    (e.g. {contentType, contentUrl, name}) — used to embed diagrams/images.
    """
    bf_token = await get_bf_token()
    base = service_url.rstrip("/")
    url = f"{base}/v3/conversations/{conversation_id}/activities/{activity_id}"

    # Bot Framework rejects an Activity with empty text AND no attachments
    # (HTTP 400 BadSyntax). Substitute a placeholder so the user always sees
    # something rather than dead silence.
    if not (text and text.strip()) and not attachments:
        text = "(no content)"

    reply = {
        "type": "message",
        "from": {"id": bot_id},
        "conversation": {"id": conversation_id},
        "recipient": recipient,
        "text": text,
        "replyToId": activity_id,
    }
    if attachments:
        reply["attachments"] = attachments
        # Hint to the channel that text + attachments share the same activity
        reply["attachmentLayout"] = "list"

    async with aiohttp.ClientSession() as session:
        async with session.post(
            url, json=reply,
            headers={
                "Authorization": f"Bearer {bf_token}",
                "Content-Type": "application/json",
            },
        ) as resp:
            if resp.status in (200, 201):
                logger.info("Reply sent (HTTP %d)", resp.status)
            else:
                body = await resp.text()
                logger.error("Reply failed: HTTP %d %s", resp.status, body[:500])


async def send_typing(service_url: str, conversation_id: str, bot_id: str):
    """Send typing indicator."""
    bf_token = await get_bf_token()
    base = service_url.rstrip("/")
    url = f"{base}/v3/conversations/{conversation_id}/activities"

    activity = {
        "type": "typing",
        "from": {"id": bot_id},
        "conversation": {"id": conversation_id},
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(
            url, json=activity,
            headers={
                "Authorization": f"Bearer {bf_token}",
                "Content-Type": "application/json",
            },
        ) as resp:
            pass  # Best effort


# ---------------------------------------------------------------------------
# Background Message Processing
# ---------------------------------------------------------------------------
async def _process_and_reply(
    user_id: str, display_name: str, user_text: str,
    service_url: str, conversation_id: str, activity_id: str,
    bot_id: str, from_user: dict,
    aad_object_id: str,
):
    """
    Process a user message in the background and send the reply via Bot Framework.
    This runs as an async task so the HTTP handler can return 200 immediately.
    """
    try:
        # ---- AUTH GATE: group membership + TOTP MFA ------------------
        decision = await auth.evaluate(
            credential=get_credential(),
            aad_object_id=aad_object_id,
            display_name=display_name,
            text=user_text,
        )

        # If auth produced a reply (enrollment, OTP prompt, deny), send it.
        if decision.reply_text and service_url and conversation_id and activity_id:
            await send_reply(
                service_url, conversation_id, activity_id,
                from_user, bot_id, decision.reply_text,
            )

        # If we're not allowed to forward, stop here.
        if not decision.allow:
            return

        forwarded_text = decision.forwarded_text or user_text

        # Per-agent ACL: block unauthorized menu selections or /agent cmds.
        deny = auth.check_menu_selection(forwarded_text, decision.allowed_agents)
        if not deny:
            deny = auth.filter_query_for_agents(forwarded_text, decision.allowed_agents)
        if deny:
            if service_url and conversation_id and activity_id:
                await send_reply(
                    service_url, conversation_id, activity_id,
                    from_user, bot_id, deny,
                )
            return
        # ---------------------------------------------------------------

        # GREETING SHORT-CIRCUIT: if the user sent a greeting, build the
        # personalized menu directly from the proxy (no LLM round-trip).
        if auth.is_greeting(forwarded_text) and decision.allowed_agents:
            greeting = auth.build_greeting(display_name, decision.allowed_agents)
            logger.info("Greeting shortcut for %s (agents=%s)", display_name, decision.allowed_agents)
            if service_url and conversation_id and activity_id:
                await send_reply(
                    service_url, conversation_id, activity_id,
                    from_user, bot_id, greeting,
                )
            return

        # Build Teams context for typing indicators during polling
        teams_ctx = None
        if service_url and conversation_id:
            teams_ctx = {
                "service_url": service_url,
                "conversation_id": conversation_id,
                "bot_id": bot_id,
            }
            await send_typing(service_url, conversation_id, bot_id)

        # Handle the message (session management + thread API + polling)
        reply_text, image_refs = await handle_user_message(
            user_id, display_name, forwarded_text, teams_ctx=teams_ctx,
            allowed_agents=decision.allowed_agents,
        )

        # Clean internal metadata lines and filter unauthorized menu items
        reply_text = _clean_response_lines(reply_text)
        if decision.allowed_agents:
            reply_text = auth.filter_menu_response(reply_text, decision.allowed_agents)

        # Build Teams attachments from any diagrams/images we found.
        teams_attachments: list[dict] = []
        if image_refs:
            try:
                sre_token = await get_sre_token()
                teams_attachments = await images.to_teams_attachments(image_refs, sre_token)
                logger.info(
                    "Embedding %d image attachment(s) (from %d ref(s))",
                    len(teams_attachments), len(image_refs),
                )
            except Exception:
                logger.exception("Failed to build image attachments")

        # Send reply back to Teams
        if service_url and conversation_id and activity_id:
            MAX_LEN = 25000
            # Guard against empty Activity (text + no attachments) which Bot
            # Framework rejects with HTTP 400 BadSyntax — user sees nothing.
            if not (reply_text and reply_text.strip()) and not teams_attachments:
                logger.warning(
                    "Empty reply after filtering (image_refs=%d, attachments=%d) — sending fallback",
                    len(image_refs or []), len(teams_attachments),
                )
                reply_text = (
                    "The agent finished but no displayable content was returned. "
                    "If you requested a diagram, the image could not be retrieved. "
                    "Please try again or rephrase your request."
                )
            if len(reply_text) <= MAX_LEN:
                await send_reply(
                    service_url, conversation_id, activity_id,
                    from_user, bot_id, reply_text,
                    attachments=teams_attachments or None,
                )
            else:
                # First chunk gets the attachments; subsequent chunks are text only.
                first = True
                for i in range(0, len(reply_text), MAX_LEN):
                    await send_reply(
                        service_url, conversation_id, activity_id,
                        from_user, bot_id, reply_text[i : i + MAX_LEN],
                        attachments=(teams_attachments or None) if first else None,
                    )
                    first = False

        logger.info("Background processing complete for user %s", display_name)

    except Exception:
        logger.exception("Error in background processing for user %s", display_name)
        # Try to send error message to user
        try:
            if service_url and conversation_id and activity_id:
                await send_reply(
                    service_url, conversation_id, activity_id,
                    from_user, bot_id,
                    "⚠️ Sorry, something went wrong processing your request. Please try again.",
                )
        except Exception:
            logger.exception("Failed to send error reply")


# ---------------------------------------------------------------------------
# HTTP Handlers
# ---------------------------------------------------------------------------
async def handle_messages(request: web.Request) -> web.Response:
    """POST /api/messages — Bot Framework entry point."""
    auth_header = request.headers.get("Authorization", "")

    valid = await validate_bot_framework_token(auth_header)
    if not valid:
        logger.warning("Token validation failed")
        return web.Response(status=401, text="Unauthorized")

    try:
        body = await request.json()
    except Exception:
        return web.Response(status=400, text="Invalid JSON")

    activity_type = body.get("type", "")
    from_user = body.get("from", {})
    logger.info("Activity: type=%s from=%s", activity_type, from_user.get("name", "?"))

    if activity_type == "message":
        user_text = (body.get("text") or "").strip()
        # Strip bot mention — Teams sends <at>BotName</at> or @BotName: prefix
        user_text = re.sub(r'<at>[^<]*</at>\s*', '', user_text).strip()
        user_text = re.sub(r'^@[\w-]+:?\s*', '', user_text).strip()
        if not user_text:
            return web.Response(status=200)

        service_url = body.get("serviceUrl", "")
        conversation_id = body.get("conversation", {}).get("id", "")
        activity_id = body.get("id", "")
        bot_id = body.get("recipient", {}).get("id", MICROSOFT_APP_ID)
        user_id = from_user.get("id", "unknown")
        display_name = from_user.get("name", "Teams User")
        # Teams puts the user's Entra ID object id here; this is what Graph
        # needs to look up group membership.
        aad_object_id = from_user.get("aadObjectId", "")

        # IMPORTANT: Return HTTP 200 immediately to Bot Framework.
        # Bot Framework expects a response within 15 seconds.
        # Process the message and send the reply asynchronously.
        asyncio.ensure_future(
            _process_and_reply(
                user_id=user_id,
                display_name=display_name,
                user_text=user_text,
                service_url=service_url,
                conversation_id=conversation_id,
                activity_id=activity_id,
                bot_id=bot_id,
                from_user=from_user,
                aad_object_id=aad_object_id,
            )
        )

        return web.Response(status=200)

    elif activity_type == "conversationUpdate":
        members_added = body.get("membersAdded", [])
        recipient_id = body.get("recipient", {}).get("id", "")
        service_url = body.get("serviceUrl", "")
        conversation_id = body.get("conversation", {}).get("id", "")
        bot_id = body.get("recipient", {}).get("id", MICROSOFT_APP_ID)

        for member in members_added:
            if member.get("id") != recipient_id:
                welcome = (
                    "👋 Hello! I'm the **AUT SRE Agent**.\n\n"
                    "🔐 You're signed in through Microsoft Teams, and your access "
                    "depends on your Entra ID groups.\n\n"
                    "I can help you with:\n"
                    "• **List Alerts** — View active Azure Monitor alerts\n"
                    "• **Investigate** — Deep-dive into incidents\n"
                    "• **Report Outage** — Document and communicate issues\n"
                    "• **Manage Alert Rules** — Create/modify alert configurations\n\n"
                    "Useful command: `/whoami`"
                )
                if service_url and conversation_id:
                    bf_token = await get_bf_token()
                    base = service_url.rstrip("/")
                    url = f"{base}/v3/conversations/{conversation_id}/activities"
                    activity = {
                        "type": "message",
                        "from": {"id": bot_id},
                        "conversation": {"id": conversation_id},
                        "recipient": member,
                        "text": welcome,
                    }
                    async with aiohttp.ClientSession() as session:
                        async with session.post(
                            url, json=activity,
                            headers={
                                "Authorization": f"Bearer {bf_token}",
                                "Content-Type": "application/json",
                            },
                        ) as resp:
                            logger.info("Welcome sent: HTTP %d", resp.status)

        return web.Response(status=200)

    else:
        return web.Response(status=200)


async def handle_health(request: web.Request) -> web.Response:
    """GET /health — liveness probe."""
    return web.json_response({
        "status": "healthy",
        "service": "sre-teams-proxy",
    })


def create_app() -> web.Application:
    app = web.Application()
    app.router.add_post("/api/messages", handle_messages)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/", handle_health)
    app.on_cleanup.append(_close_http_session)
    return app


if __name__ == "__main__":
    logger.info("Starting SRE Teams Proxy on port %d", PORT)
    app = create_app()
    web.run_app(app, host="0.0.0.0", port=PORT)
