"""
app/grok_video.py - AI video clips for video lessons, via Grok Imagine (xAI).

Video generation is asynchronous: start a job (POST /v1/videos/generations -> request_id), poll
GET /v1/videos/{request_id} until it is done, then download the mp4 from the temporary URL.
"""
import asyncio
import logging

import httpx

from app.config import settings

logger = logging.getLogger("imowe.grok_video")

BASE = "https://api.x.ai/v1"
POLL_EVERY_SECONDS = 5
GIVE_UP_AFTER_SECONDS = 12 * 60
NO_TEXT = "No text, no captions, no letters, no numbers, no logos, no watermarks anywhere in the frame."


def is_enabled() -> bool:
    return bool(settings.XAI_API_KEY and settings.GROK_VIDEO_CLIPS)


def build_prompt(scene: dict) -> str:
    visual = (scene.get("visual") or scene.get("heading") or "").strip()
    style = (scene.get("style") or "cinematic educational film, soft natural light, smooth camera movement").strip()
    return f"{visual}. Style: {style}. {NO_TEXT}"


def _headers():
    return {"Authorization": f"Bearer {settings.XAI_API_KEY}", "Content-Type": "application/json"}


async def make_clip(prompt: str) -> tuple[str, bytes]:
    """Returns (request_id, mp4 bytes). Raises RuntimeError with a short reason on failure."""
    body = {
        "model": settings.GROK_VIDEO_MODEL,
        "prompt": prompt,
        "duration": max(1, min(15, settings.GROK_VIDEO_SECONDS)),
        "aspect_ratio": "16:9",
        "resolution": settings.GROK_VIDEO_RESOLUTION,
        "generate_audio": False,  # our own narration plays over the clip
    }
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(f"{BASE}/videos/generations", headers=_headers(), json=body)
        if r.status_code >= 400:
            raise RuntimeError(f"start failed ({r.status_code}): {r.text[:160]}")
        request_id = r.json()["request_id"]

        waited = 0
        while waited < GIVE_UP_AFTER_SECONDS:
            await asyncio.sleep(POLL_EVERY_SECONDS)
            waited += POLL_EVERY_SECONDS
            p = await c.get(f"{BASE}/videos/{request_id}", headers=_headers())
            if p.status_code >= 500 or p.status_code == 429:
                continue
            if p.status_code >= 400:
                raise RuntimeError(f"poll failed ({p.status_code})")
            data = p.json()
            status = str(data.get("status", "")).lower()
            video = data.get("video") or {}
            if status == "done" or (video.get("url") and status not in ("processing", "pending", "queued")):
                if video.get("respect_moderation") is False:
                    raise RuntimeError("blocked by content moderation")
                url = video.get("url")
                if not url:
                    raise RuntimeError("finished without a video")
                d = await c.get(url, timeout=120, follow_redirects=True)
                if d.status_code >= 400 or not d.content:
                    raise RuntimeError(f"download failed ({d.status_code})")
                return request_id, d.content
            if status in ("failed", "error", "expired", "cancelled", "canceled"):
                raise RuntimeError(f"generation {status}")
        raise RuntimeError("timed out")
