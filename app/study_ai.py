"""
app/study_ai.py - Grok helpers for the study tools (course summary, flashcards).

Uses its own client with a longer timeout than app.ai: these calls read a lot of
text and write a lot, so they can legitimately take longer than the 20s used for chat.
"""
import json
import logging
import re


from app.config import settings
from app import ai

logger = logging.getLogger("imowe.study_ai")

_client = ai.client


def is_configured() -> bool:
    return _client is not None


def parse_json(raw: str | None):
    """Parse model output as JSON, tolerating code fences or stray text around it."""
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S).strip()
    try:
        return json.loads(raw)
    except Exception:
        pass
    match = re.search(r"[\[{].*[\]}]", raw, re.S)
    if match:
        try:
            return json.loads(match.group(0))
        except Exception:
            pass
    return None


def _ask_json(prompt: str):
    return parse_json(_client.chat(prompt, max_tokens=4500, timeout=60))


def _strs(value, limit: int, max_len: int = 400) -> list[str]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        text = str(item).strip()
        if text:
            out.append(text[:max_len])
        if len(out) >= limit:
            break
    return out


def clean_summary(data) -> dict | None:
    if not isinstance(data, dict):
        return None
    overview = str(data.get("overview", "")).strip()[:1500]
    key_points = _strs(data.get("key_points"), 12)

    sections = []
    for sec in (data.get("sections") if isinstance(data.get("sections"), list) else [])[:8]:
        if not isinstance(sec, dict):
            continue
        title = str(sec.get("title", "")).strip()[:150]
        points = _strs(sec.get("points"), 8)
        if title and points:
            sections.append({"title": title, "points": points})

    terms = []
    for t in (data.get("key_terms") if isinstance(data.get("key_terms"), list) else [])[:12]:
        if not isinstance(t, dict):
            continue
        term = str(t.get("term", "")).strip()[:100]
        meaning = str(t.get("meaning", "")).strip()[:400]
        if term and meaning:
            terms.append({"term": term, "meaning": meaning})

    if not overview and not key_points:
        return None
    return {"overview": overview, "key_points": key_points, "sections": sections, "key_terms": terms}


def clean_flashcards(data, limit: int) -> list[dict]:
    if isinstance(data, dict):  # some replies wrap the list: {"flashcards": [...]}
        data = next((v for v in data.values() if isinstance(v, list)), [])
    if not isinstance(data, list):
        return []
    cards = []
    for item in data:
        if not isinstance(item, dict):
            continue
        front = str(item.get("front", "")).strip()[:400]
        back = str(item.get("back", "")).strip()[:800]
        topic = str(item.get("topic", "")).strip()[:150] or "General"
        if front and back:
            cards.append({"front": front, "back": back, "topic": topic})
        if len(cards) >= limit:
            break
    return cards


def generate_summary(material_text: str, course_title: str, topics: list[str]) -> dict | None:
    if not _client or not material_text.strip():
        return None
    topic_hint = f"Topics already identified in these materials: {', '.join(topics)}.\n" if topics else ""
    prompt = (
        f"You are preparing a study summary of the course '{course_title}' for a university student, "
        "based ONLY on the material below. Do not add facts that are not in the material.\n"
        f"{topic_hint}"
        "Respond with ONLY valid JSON in exactly this shape:\n"
        '{"overview": "2-4 sentences saying what the material is about and why it matters", '
        '"key_points": ["5-10 short, self-contained takeaways"], '
        '"sections": [{"title": "a main theme", "points": ["2-5 short points"]}], '
        '"key_terms": [{"term": "...", "meaning": "a plain-language definition"}]}\n'
        "Use 2-6 sections and up to 10 key terms. Write clearly, as if explaining to a first-year student.\n\n"
        f"MATERIAL:\n{material_text}"
    )
    try:
        return clean_summary(_ask_json(prompt))
    except Exception:
        logger.exception("Summary generation failed")
        return None


def generate_flashcards(material_text: str, topics: list[str], count: int) -> list[dict]:
    if not _client or not material_text.strip():
        return []
    topic_hint = (
        "Give each card a 'topic'; where one fits, use EXACTLY one of these existing topic names: "
        f"{', '.join(topics)}.\n" if topics else "Give each card a short 'topic' label (2-4 words).\n"
    )
    prompt = (
        f"Create {count} flashcards for a university student, based ONLY on the material below. "
        "Each card tests one idea: the 'front' is a clear question or a term, and the 'back' is a short, "
        "accurate answer (1-3 sentences). Cover the material broadly; do not repeat ideas.\n"
        f"{topic_hint}"
        "Respond with ONLY valid JSON: "
        '[{"front": "...", "back": "...", "topic": "..."}]\n\n'
        f"MATERIAL:\n{material_text}"
    )
    try:
        return clean_flashcards(_ask_json(prompt), count)
    except Exception:
        logger.exception("Flashcard generation failed")
        return []


def read_file_with_ai(data: bytes, mime_type: str) -> str:
    """Transcribe the text in a scanned PDF or an image (printed or handwritten). Returns '' on failure."""
    if not _client or not data:
        return ""
    prompt = (
        "Transcribe ALL the text in this file exactly as written, in reading order. "
        "Keep headings and list structure as plain text. If there is a diagram, chart or "
        "picture that carries information, describe it briefly in [square brackets]. "
        "Output only the transcription - no introduction and no commentary."
    )
    try:
        return _client.vision(data, mime_type, prompt, max_tokens=16000, timeout=90)
    except Exception:
        logger.exception("AI file reading failed")
        return ""


def clean_video_script(data) -> dict | None:
    if not isinstance(data, dict):
        return None
    scenes = []
    for sc in (data.get("scenes") if isinstance(data.get("scenes"), list) else [])[:8]:
        if not isinstance(sc, dict):
            continue
        heading = str(sc.get("heading", "")).strip()[:90]
        narration = str(sc.get("narration", "")).strip()[:900]
        if not heading or not narration:
            continue
        scene = {"heading": heading, "bullets": _strs(sc.get("bullets"), 4, 130), "narration": narration}
        visual = str(sc.get("visual", "")).strip()[:500]
        if visual:
            scene["visual"] = visual
        scenes.append(scene)
    if not scenes:
        return None
    style = str(data.get("style", "")).strip()[:220]
    if style:
        for scene in scenes:
            scene["style"] = style
    title = str(data.get("title", "")).strip()[:120] or scenes[0]["heading"]
    return {"title": title, "scenes": scenes}


def generate_video_script(answer_text: str, question: str, course_title: str | None) -> dict | None:
    """Turn a tutor answer into a short scene-by-scene lesson (slides + narration)."""
    if not _client or not answer_text.strip():
        return None
    where = f"for the course '{course_title}' " if course_title else ""
    asked = f"The student asked: {question.strip()[:400]}\n" if (question or "").strip() else ""
    prompt = (
        f"You are a friendly tutor making a short narrated slide lesson {where}for a university student. "
        "Base it ONLY on the explanation below; do not add new facts.\n"
        f"{asked}"
        "Split it into 4-6 scenes that build on each other: start by framing the idea, end with a quick recap. "
        "Each scene has a short 'heading', 2-4 short on-screen 'bullets' (a few words each), and a 'narration' "
        "of 2-4 spoken sentences written to be read aloud: natural, warm, no markdown, no lists, no symbols.\n"
        "Each scene also gets a 'visual': a vivid, concrete, filmable description of ONE real-world example, "
        "demonstration or analogy that makes that scene's idea click (what the camera sees, the action, the setting, "
        "the camera movement). Show the idea happening, do not describe a slide. Use physical people, objects, nature, "
        "animation of the process, or a cinematic metaphor. NEVER ask for any text, letters, numbers, equations, "
        "captions, logos or screens with writing, because video models garble text. Keep it under 60 words, and make "
        "every scene's visual feel like part of the same film. Also give one shared 'style' line (look, lighting, "
        "colour mood, e.g. 'warm cinematic documentary, soft natural light, shallow depth of field').\n"
        "Write in the same language as the explanation. Respond with ONLY valid JSON: "
        '{"title": "...", "style": "...", "scenes": [{"heading": "...", "bullets": ["..."], "narration": "...", "visual": "..."}]}\n\n'
        f"EXPLANATION:\n{answer_text[:6000]}"
    )
    try:
        return clean_video_script(_ask_json(prompt))
    except Exception:
        logger.exception("Video script generation failed")
        return None


def generate_chapter_batch(sections: list[tuple[str, str]], course_title: str | None) -> list[dict] | None:
    """Summarise a few consecutive sections of one document. sections = [(title_hint, text), ...].
    Returns one dict per section, in order: {"title", "summary", "key_points"}."""
    if not _client or not sections:
        return None
    where = f" for the course '{course_title}'" if course_title else ""
    blocks = []
    for i, (hint, body) in enumerate(sections):
        blocks.append(f"=== SECTION {i} (heading found in the document: {hint or 'none'}) ===\n{body}")
    prompt = (
        f"You are summarising sections of a long study document{where} for a university student. "
        "Use ONLY the text given; do not add facts.\n"
        "For EACH section write: a clear 'title' (use the document's own heading when there is one, otherwise a short "
        "descriptive title), a 'summary' of 2-4 plain sentences, and 3-5 'key_points' (short, self-contained takeaways).\n"
        f"Respond with ONLY valid JSON, a list with exactly {len(sections)} items in the same order: "
        '[{"index": 0, "title": "...", "summary": "...", "key_points": ["..."]}]\n\n'
        + "\n\n".join(blocks)
    )
    try:
        data = _ask_json(prompt)
    except Exception:
        logger.exception("Chapter summary batch failed")
        return None
    if isinstance(data, dict):
        data = data.get("chapters") or data.get("sections") or []
    if not isinstance(data, list):
        return None
    by_index = {}
    for pos, item in enumerate(data):
        if not isinstance(item, dict):
            continue
        idx = item.get("index", pos)
        if not isinstance(idx, int) or not 0 <= idx < len(sections):
            idx = pos if 0 <= pos < len(sections) else None
        if idx is None or idx in by_index:
            continue
        summary = str(item.get("summary", "")).strip()[:900]
        if not summary:
            continue
        by_index[idx] = {
            "title": (str(item.get("title", "")).strip()[:140] or sections[idx][0] or f"Part {idx + 1}"),
            "summary": summary,
            "key_points": _strs(item.get("key_points"), 6, 220),
        }
    if len(by_index) < len(sections):
        return [by_index.get(i) for i in range(len(sections))]  # None entries = missing, caller fills them
    return [by_index[i] for i in range(len(sections))]


def generate_meeting_notes(transcript: str, title: str) -> dict | None:
    """Short notes from the text chat of a study meeting. Audio is never recorded, so this is all there is."""
    if not _client or not transcript.strip():
        return None
    prompt = (
        f"Below is the text chat from a student study meeting called '{title}'. "
        "Write brief notes based ONLY on what was written. Do not invent anything. "
        "If the chat is only greetings or has nothing useful, return empty lists.\n"
        "Respond with ONLY valid JSON in exactly this shape:\n"
        '{"summary": "2-4 sentences on what was discussed", '
        '"key_points": ["up to 8 short takeaways"], '
        '"action_items": ["up to 6 things someone agreed to do, if any"]}\n\n'
        f"CHAT:\n{transcript[:12000]}"
    )
    try:
        data = _ask_json(prompt)
    except Exception:
        logger.exception("Meeting notes generation failed")
        return None
    if not isinstance(data, dict):
        return None
    return {
        "summary": str(data.get("summary") or "").strip()[:1200],
        "key_points": _strs(data.get("key_points"), 8),
        "action_items": _strs(data.get("action_items"), 6),
    }
