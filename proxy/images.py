"""
Image / diagram extraction & embedding for Teams replies.

The SRE Agent platform can emit images / diagrams in three ways:

1. **Message attachments** — `message["attachments"]` is a non-empty list whose
   entries look something like:
       {"url": "...", "contentType": "image/png", "fileName": "diagram.png"}
   or `{"contentUrl": ...}` / `{"fileUrl": ...}` (the schema isn't fully
   documented so we defensively check several keys).

2. **Markdown image references** in `text`, e.g. `![diagram](https://...)`.

3. **Mermaid code blocks** in `text` — the Generate Diagram subagent often
   returns the raw Mermaid markup wrapped in ```mermaid ... ``` fences. Teams
   doesn't render Mermaid natively, so we render it via the public
   https://mermaid.ink service which returns a PNG.

For (1) and (2), the SRE platform URL requires the bearer token used for the
thread API, so Teams cannot fetch it directly — that's the "image not
available" you were seeing. We download it server-side, base64-encode it, and
inline it as a `data:image/...;base64,...` Teams attachment.

For (3), `https://mermaid.ink/img/<base64-mermaid>` is a public PNG endpoint
Teams can fetch directly, so we just attach the URL.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import zlib  # noqa: F401  (kept for future pako-encoded payloads)
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

import aiohttp

logger = logging.getLogger("sre-proxy.images")

# Base URL of the SRE platform — used to resolve relative image paths like
# `/api/files/ThreadFiles/<thread>/diagram.png` into absolute URLs we can GET.
_SRE_BASE = os.environ.get("SRE_PLATFORM_URL", "").rstrip("/")


_THREADFILES_RE = re.compile(r"/api/files/ThreadFiles/", re.IGNORECASE)


def _resolve_url(url: str) -> str:
    """Prepend the SRE platform base URL to relative image paths and
    normalise the SRE platform's malformed `/api/files/ThreadFiles/<guid>/...`
    URLs (the live API expects `/api/files/<guid>/...` and rejects the
    `ThreadFiles` segment with HTTP 400 `threadId is not valid`)."""
    if not url:
        return url
    # Strip the bogus `/ThreadFiles` segment the agent inserts.
    url = _THREADFILES_RE.sub("/api/files/", url)
    low = url.lower()
    if low.startswith(("http://", "https://", "data:")):
        return url
    if url.startswith("/") and _SRE_BASE:
        return _SRE_BASE + url
    return url


# ---------------------------------------------------------------------------
# Data shapes
# ---------------------------------------------------------------------------
@dataclass
class ImageRef:
    """An image discovered in an SRE-Agent message."""
    url: Optional[str] = None        # http(s) URL on the SRE platform
    data_uri: Optional[str] = None   # already-inlined data URI
    name: str = "diagram"
    content_type: str = "image/png"
    needs_auth: bool = False         # whether to send the SRE bearer token


# Markdown image: ![alt](url)
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")

# Bare image URL anywhere in text: matches absolute URLs ending in an image
# extension AND relative paths under /api/files/ that look image-y.
_BARE_IMG_URL_RE = re.compile(
    r"(https?://[^\s)<>\"']+?\.(?:png|jpe?g|gif|svg|webp)(?:\?[^\s)<>\"']*)?|"
    r"/api/files/[^\s)<>\"']+?\.(?:png|jpe?g|gif|svg|webp)(?:\?[^\s)<>\"']*)?)",
    re.IGNORECASE,
)

# ```mermaid ... ```  fenced block (case-insensitive lang)
_MERMAID_BLOCK_RE = re.compile(
    r"```\s*mermaid\s*\n(.*?)```", re.IGNORECASE | re.DOTALL
)

# Common keys SRE platform might use for the file URL inside an attachment.
_URL_KEYS = ("url", "contentUrl", "fileUrl", "downloadUrl", "src")
_NAME_KEYS = ("name", "fileName", "filename", "title")
_CT_KEYS = ("contentType", "mimeType", "mediaType")

_IMAGE_CT_PREFIXES = ("image/", "application/pdf")


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------
def extract_from_message(msg: dict) -> list[ImageRef]:
    """Pull every image reference out of one SRE-Agent thread message."""
    refs: list[ImageRef] = []

    # Diagnostic: if a message has any of the image-ish hints but we end up
    # finding nothing, log the message shape so we can tune the extractor.
    text_for_log = (msg.get("text") or msg.get("content") or "") if isinstance(msg, dict) else ""
    if not isinstance(text_for_log, str):
        text_for_log = ""
    looks_image_ish = (
        bool(msg.get("attachments"))
        or msg.get("isImageContent")
        or any(s in text_for_log.lower() for s in (
            ".png", ".jpg", ".jpeg", ".svg", "threadfiles", "/api/files/",
            "diagram", "image:", "![",
        ))
    )

    # (1) Structured attachments array.
    atts = msg.get("attachments") or []
    if isinstance(atts, list):
        for a in atts:
            if not isinstance(a, dict):
                continue
            url = next((a[k] for k in _URL_KEYS if a.get(k)), None)
            ct = next((a[k] for k in _CT_KEYS if a.get(k)), "image/png") or "image/png"
            name = next((a[k] for k in _NAME_KEYS if a.get(k)), "diagram") or "diagram"
            # Some platforms nest the file ref under a "content" object.
            if not url and isinstance(a.get("content"), dict):
                inner = a["content"]
                url = next((inner[k] for k in _URL_KEYS if inner.get(k)), None)
                ct = next((inner[k] for k in _CT_KEYS if inner.get(k)), ct) or ct
                name = next((inner[k] for k in _NAME_KEYS if inner.get(k)), name) or name
            if url and any(ct.startswith(p) for p in _IMAGE_CT_PREFIXES):
                resolved = _resolve_url(url)
                refs.append(ImageRef(url=resolved, name=name, content_type=ct,
                                     needs_auth=_url_needs_auth(resolved)))
            elif url and url.lower().split("?", 1)[0].endswith(
                (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")
            ):
                resolved = _resolve_url(url)
                refs.append(ImageRef(url=resolved, name=name, content_type=_guess_ct(url),
                                     needs_auth=_url_needs_auth(resolved)))

    # (2) Markdown image refs in body text.
    text = msg.get("text") or msg.get("content") or ""
    if isinstance(text, str):
        for m in _MD_IMAGE_RE.finditer(text):
            alt, url = m.group(1).strip() or "diagram", m.group(2).strip()
            # Skip data: URIs (already inline) — re-emit as-is.
            if url.startswith("data:"):
                refs.append(ImageRef(data_uri=url, name=alt, needs_auth=False))
            else:
                resolved = _resolve_url(url)
                refs.append(ImageRef(url=resolved, name=alt,
                                     content_type=_guess_ct(resolved),
                                     needs_auth=_url_needs_auth(resolved)))

    # (3) Mermaid blocks → render via mermaid.ink (public, no auth).
    if isinstance(text, str):
        for m in _MERMAID_BLOCK_RE.finditer(text):
            mermaid_src = m.group(1).strip()
            url = mermaid_to_inkurl(mermaid_src)
            if url:
                refs.append(ImageRef(url=url, name="diagram.png",
                                     content_type="image/png", needs_auth=False))

    # (4) Whole-message image flag — text may itself be a URL.
    if msg.get("isImageContent"):
        if isinstance(text, str) and text.strip():
            t = text.strip()
            if t.startswith("http://") or t.startswith("https://") or t.startswith("/"):
                resolved = _resolve_url(t)
                refs.append(ImageRef(url=resolved, name="diagram",
                                     content_type=_guess_ct(resolved),
                                     needs_auth=_url_needs_auth(resolved)))

    # (5) Bare image URLs in text (no markdown), e.g. message body is just
    #     "/api/files/ThreadFiles/<id>/diagram.png" or
    #     "https://platform/.../diagram.png".
    if isinstance(text, str) and text.strip():
        for raw in _BARE_IMG_URL_RE.findall(text):
            resolved = _resolve_url(raw.strip())
            # de-dupe against URLs already collected
            if any(getattr(r, "url", None) == resolved for r in refs):
                continue
            refs.append(ImageRef(url=resolved, name="diagram",
                                 content_type=_guess_ct(resolved),
                                 needs_auth=_url_needs_auth(resolved)))

    # Agent output can echo untrusted text, so only keep images from known hosts.
    blocked = [r for r in refs if r.url and not _is_allowed_url(r.url)]
    if blocked:
        logger.warning("Dropped %d image ref(s) from untrusted hosts", len(blocked))
        refs = [r for r in refs if not r.url or _is_allowed_url(r.url)]

    # Diagnostic dump if we expected an image and didn't find one.
    if looks_image_ish and not refs:
        try:
            keys = sorted(msg.keys()) if isinstance(msg, dict) else []
            atts_preview = msg.get("attachments")
            if isinstance(atts_preview, list) and atts_preview:
                atts_preview = [
                    sorted(a.keys()) if isinstance(a, dict) else type(a).__name__
                    for a in atts_preview[:3]
                ]
            logger.warning(
                "Image-ish message produced 0 refs. keys=%s atts=%s text_head=%r",
                keys, atts_preview, text_for_log[:300],
            )
        except Exception:
            pass
    elif refs:
        logger.info(
            "Extracted %d image ref(s) from message: %s",
            len(refs),
            [(getattr(r, "url", None) or "data:")[:80] for r in refs],
        )

    return refs


def strip_image_markdown(text: str) -> str:
    """Remove ![](url) tags and ```mermaid``` blocks from agent text."""
    if not text:
        return text
    text = _MD_IMAGE_RE.sub("", text)
    text = _MERMAID_BLOCK_RE.sub("_(diagram attached)_", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ---------------------------------------------------------------------------
# Mermaid → mermaid.ink URL
# ---------------------------------------------------------------------------
def mermaid_to_inkurl(src: str) -> Optional[str]:
    """
    Build a mermaid.ink URL for the given Mermaid source.

    mermaid.ink's /img/{encoded} endpoint expects the **raw Mermaid source**
    encoded as base64url (no JSON envelope, no pako). The previous JSON-wrap
    form returned 400 and Teams showed a broken-image placeholder.
    """
    if not src or len(src) > 8000:
        return None
    try:
        b64 = base64.urlsafe_b64encode(src.encode("utf-8")).decode("ascii").rstrip("=")
        return f"https://mermaid.ink/img/{b64}?type=png&bgColor=white"
    except Exception:
        logger.warning("Failed to encode mermaid source", exc_info=True)
        return None


# ---------------------------------------------------------------------------
# Download + inline
# ---------------------------------------------------------------------------
async def fetch_as_data_uri(
    ref: ImageRef,
    sre_token: Optional[str],
    *,
    max_bytes: int = 900_000,
) -> Optional[str]:
    """
    Download the image and return a `data:<ct>;base64,...` URI suitable for
    use as a Teams attachment `contentUrl`. Returns None on failure or if the
    file is too large to inline.
    """
    if ref.data_uri:
        return ref.data_uri
    if not ref.url:
        return None

    headers: dict[str, str] = {"Accept": "image/*,*/*;q=0.5"}
    # Re-check the destination here so the token can only go to the SRE platform.
    if ref.needs_auth and sre_token and _url_needs_auth(ref.url):
        headers["Authorization"] = f"Bearer {sre_token}"

    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(ref.url, headers=headers, allow_redirects=True) as resp:
                if resp.status != 200:
                    body_preview = (await resp.text())[:200]
                    logger.warning(
                        "Image fetch failed: HTTP %d url=%s ct=%s body=%s",
                        resp.status, ref.url,
                        resp.headers.get("Content-Type", ""),
                        body_preview,
                    )
                    return None
                ct = resp.headers.get("Content-Type", ref.content_type).split(";")[0].strip()
                data = await resp.read()
                logger.info(
                    "Image fetched: %s (%d bytes, ct=%s)",
                    ref.url[:100], len(data), ct,
                )
                if len(data) > max_bytes:
                    logger.warning(
                        "Image %s too large (%d > %d) \u2014 sending URL only",
                        ref.url, len(data), max_bytes,
                    )
                    return None
                b64 = base64.b64encode(data).decode("ascii")
                return f"data:{ct};base64,{b64}"
    except Exception:
        logger.exception("Failed to download image %s", ref.url)
        return None


async def to_teams_attachments(
    refs: list[ImageRef], sre_token: Optional[str],
) -> list[dict]:
    """
    Convert a list of `ImageRef`s into Teams Bot-Framework `attachments[]`
    entries (image/* with `contentUrl` set to a data URI or public URL).
    """
    out: list[dict] = []
    for ref in refs:
        # Public URLs that don't need auth: send the URL directly (Teams will
        # fetch it). Use this for mermaid.ink and any pre-signed URLs.
        if not ref.needs_auth and ref.url:
            out.append({
                "contentType": ref.content_type or "image/png",
                "contentUrl": ref.url,
                "name": ref.name,
            })
            continue

        # Authenticated URLs: download + inline.
        data_uri = await fetch_as_data_uri(ref, sre_token)
        if not data_uri:
            continue
        ct = data_uri.split(";", 1)[0][5:] or "image/png"
        out.append({
            "contentType": ct,
            "contentUrl": data_uri,
            "name": ref.name,
        })
    return out


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _guess_ct(url: str) -> str:
    u = url.lower().split("?", 1)[0]
    if u.endswith(".png"):
        return "image/png"
    if u.endswith(".jpg") or u.endswith(".jpeg"):
        return "image/jpeg"
    if u.endswith(".gif"):
        return "image/gif"
    if u.endswith(".svg"):
        return "image/svg+xml"
    if u.endswith(".webp"):
        return "image/webp"
    return "image/png"


# Extra https hosts that images may be loaded from (comma-separated).
_PUBLIC_IMAGE_HOSTS = {
    "mermaid.ink", "raw.githubusercontent.com", "i.imgur.com", "imgur.com",
} | {
    h.strip().lower()
    for h in os.environ.get("IMAGE_ALLOWED_HOSTS", "").split(",") if h.strip()
}


def _origin(url: str) -> Optional[tuple[str, str, int]]:
    """Return (scheme, host, port), or None if the URL is malformed or ambiguous."""
    if not url or "\\" in url or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
            return None
        return scheme, parts.hostname, parts.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None


def _url_needs_auth(url: str) -> bool:
    """Only the SRE platform's own origin may ever receive the bearer token."""
    origin = _origin(url)
    return origin is not None and origin == _origin(_SRE_BASE)


def _is_allowed_url(url: str) -> bool:
    """True for the SRE platform itself and allow-listed public https hosts."""
    if _url_needs_auth(url):
        return True
    origin = _origin(url)
    return origin is not None and origin[0] == "https" and origin[1] in _PUBLIC_IMAGE_HOSTS
