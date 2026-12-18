import logging

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.deps import get_current_user
from app import models, ai
from app.ratelimit import narration_limit, narration_summary_limit, explain_limit
from app import entitlements

logger = logging.getLogger("imowe.narration")

router = APIRouter(prefix="/narration", tags=["narration"])

XAI_TTS_URL = "https://api.x.ai/v1/tts"
XAI_STT_URL = "https://api.x.ai/v1/stt"

DEFAULT_VOICE = "ara"
# Grok voices. Every voice can speak every supported language (language is auto-detected).
ALLOWED_VOICES = {
    "ara", "eve", "leo", "rex", "sal",
    "luna", "cosmo", "lumen", "ursa", "celeste", "naksh", "rigel",
}
# Old Edge-TTS ids that an older cached frontend may still send.
LEGACY_VOICES = {
    "en-US-AriaNeural": "ara", "en-US-GuyNeural": "rex", "en-US-JennyNeural": "eve",
    "en-NG-EzinneNeural": "luna", "en-NG-AbeoNeural": "sal",
    "en-GB-SoniaNeural": "eve", "en-GB-RyanNeural": "leo", "fr-FR-DeniseNeural": "ara",
}
MAX_CHARS = 4000
MAX_AUDIO_BYTES = 25 * 1024 * 1024


class NarrationIn(BaseModel):
    text: str
    voice: str | None = None


def _require_key():
    if not settings.XAI_API_KEY:
        raise HTTPException(status_code=503, detail="Voice isn't configured yet - XAI_API_KEY is missing.")


async def _speak(text: str, voice: str = DEFAULT_VOICE) -> Response:
    _require_key()
    body = {
        "text": text[:MAX_CHARS],
        "voice_id": voice,
        "language": "auto",
        "text_normalization": True,
        "output_format": {"codec": "mp3", "sample_rate": 24000, "bit_rate": 128000},
    }
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(XAI_TTS_URL, json=body,
                             headers={"Authorization": f"Bearer {settings.XAI_API_KEY}"})
    except httpx.HTTPError:
        logger.exception("Grok TTS request failed")
        raise HTTPException(status_code=502, detail="Voice service could not be reached.")
    if r.status_code == 429:
        raise HTTPException(status_code=429, detail="Voice is busy right now. Please try again shortly.")
    if r.status_code >= 400:
        logger.warning("Grok TTS error %s: %s", r.status_code, r.text[:300])
        raise HTTPException(status_code=502, detail="Voice generation failed.")
    return Response(content=r.content, media_type="audio/mpeg", headers={"Cache-Control": "no-cache"})


@router.post("/speak", dependencies=[Depends(narration_limit)])
async def speak(
    payload: NarrationIn,
    current_user: models.User = Depends(get_current_user),
):
    """
    Text-to-speech via Grok (xAI). Reads exactly what's given - no summarization.
    Returns MP3 audio; nothing is stored.
    """
    text = (payload.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is required")
    voice = (payload.voice or "").strip()
    voice = LEGACY_VOICES.get(voice, voice).lower()
    if voice not in ALLOWED_VOICES:
        voice = DEFAULT_VOICE
    return await _speak(text, voice)


@router.post("/transcribe", dependencies=[Depends(narration_limit)])
async def transcribe(
    file: UploadFile = File(...),
    current_user: models.User = Depends(get_current_user),
):
    """Speech-to-text via Grok (xAI). Used by voice messages. Audio is not stored."""
    _require_key()
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="No audio received.")
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="That recording is too long. Keep it under a few minutes.")
    try:
        async with httpx.AsyncClient(timeout=90) as c:
            r = await c.post(
                XAI_STT_URL,
                headers={"Authorization": f"Bearer {settings.XAI_API_KEY}"},
                data={"model": "grok-voice-transcribe-2.0", "format": "false"},
                files={"file": (file.filename or "voice.webm", data, file.content_type or "audio/webm")},
            )
    except httpx.HTTPError:
        logger.exception("Grok STT request failed")
        raise HTTPException(status_code=502, detail="Transcription service could not be reached.")
    if r.status_code == 429:
        raise HTTPException(status_code=429, detail="Transcription is busy right now. Please try again shortly.")
    if r.status_code >= 400:
        logger.warning("Grok STT error %s: %s", r.status_code, r.text[:300])
        raise HTTPException(status_code=502, detail="Could not transcribe that recording.")
    return {"text": (r.json().get("text") or "").strip()}


@router.get("/material/{material_id}", dependencies=[Depends(narration_summary_limit)])
async def speak_material_summary(
    material_id: str,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """
    Summarizes a material (with examples where useful) via Grok, then
    reads THAT aloud - not a word-for-word reading of the source text.
    """
    material = (
        db.query(models.Material)
        .join(models.StudySpace, models.Material.study_space_id == models.StudySpace.id)
        .filter(models.Material.id == material_id, models.StudySpace.user_id == current_user.id)
        .first()
    )
    if not material:
        raise HTTPException(status_code=404, detail="Material not found.")
    if not material.extracted_text:
        raise HTTPException(status_code=400, detail="This material has no extracted text yet.")

    import asyncio
    script = await asyncio.to_thread(ai.generate_narration_script, material.extracted_text, material.filename)
    if not script:
        raise HTTPException(status_code=502, detail="Could not generate a summary for narration.")

    return await _speak(script, DEFAULT_VOICE)


class ExplainIn(BaseModel):
    material_id: str
    passage: str
    question: str | None = None


@router.post("/explain", dependencies=[Depends(explain_limit), Depends(entitlements.gate("explain"))])
async def explain(
    payload: ExplainIn,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """
    The student paused a read-aloud and asked what it just read. Explains that passage in plain
    language and breaks down hard words / long sentences where it helps.
    """
    passage = " ".join((payload.passage or "").split())
    if not passage:
        raise HTTPException(status_code=400, detail="passage is required")
    material = (
        db.query(models.Material)
        .join(models.StudySpace, models.Material.study_space_id == models.StudySpace.id)
        .filter(models.Material.id == payload.material_id, models.StudySpace.user_id == current_user.id)
        .first()
    )
    if not material:
        raise HTTPException(status_code=404, detail="Material not found.")
    if not ai.is_configured():
        raise HTTPException(status_code=503, detail="Explanations aren't configured yet - XAI_API_KEY is missing.")

    import asyncio
    result = await asyncio.to_thread(ai.explain_passage, passage[-2500:], material.filename, payload.question or "")
    if not result:
        raise HTTPException(status_code=502, detail="Couldn't explain that right now. Please try again.")
    return result
