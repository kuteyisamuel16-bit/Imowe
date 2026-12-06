"""
app/skillpath_ai.py - Gemini helpers for SkillPath (research -> curriculum -> lesson).

Pipeline for a new course:
  1. research_skill()      Gemini with Google Search grounding writes research notes and we
                           keep the sources it actually used.
  2. build_curriculum()    Turns the notes into outcomes, prerequisites, modules and lessons.
  3. build_lesson()        (lazily, per lesson) writes slides + narration, a practice task
                           with a rubric, and a short knowledge check.

Search results are discovery routes, not proof. Sources are stored with the course so a
learner (and a reviewer) can see where it came from.
"""
import logging

from google import genai
from google.genai import types

from app.config import settings
from app.ai import GEMINI_MODEL
from app.study_ai import parse_json, _strs

logger = logging.getLogger("imowe.skillpath_ai")

_client = genai.Client(
    api_key=settings.GEMINI_API_KEY,
    http_options=types.HttpOptions(timeout=90000),
) if settings.GEMINI_API_KEY else None

LEVELS = ("beginner", "intermediate", "advanced")


def is_configured() -> bool:
    return _client is not None


# ---------------------------------------------------------------- research

def research_skill(skill: str, level: str) -> tuple[str, list[dict], bool]:
    """Returns (notes, sources, researched). `researched` is False if web search was unavailable
    and the notes come from the model's own knowledge only."""
    prompt = (
        f"You are researching how to teach the practical skill '{skill}' to a {level} learner.\n"
        "Find authoritative, current material: official documentation, university or "
        "institutional courses, research publications and reputable tutorials. Write research "
        "notes covering: what a competent person at this level can actually do; the core concepts "
        "and techniques in a sensible teaching order; common beginner mistakes and misconceptions; "
        "realistic practice projects; and anything that changes quickly or where sources disagree. "
        "Prefer primary sources. Be concrete and factual. No filler."
    )
    try:
        resp = _client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                max_output_tokens=4000,
            ),
        )
        notes = (resp.text or "").strip()
        sources, seen = [], set()
        try:
            gm = resp.candidates[0].grounding_metadata
            for ch in (gm.grounding_chunks or []):
                web = getattr(ch, "web", None)
                if not web or not web.uri or web.uri in seen:
                    continue
                seen.add(web.uri)
                sources.append({"title": (web.title or "Source")[:200], "url": web.uri[:1000]})
                if len(sources) >= 10:
                    break
        except Exception:
            pass
        if notes:
            return notes, sources, bool(sources)
    except Exception as e:
        logger.warning("Grounded research failed for %r: %s", skill, e)

    try:  # fallback: no web search
        resp = _client.models.generate_content(
            model=GEMINI_MODEL, contents=prompt,
            config=types.GenerateContentConfig(max_output_tokens=3500),
        )
        return (resp.text or "").strip(), [], False
    except Exception as e:
        logger.warning("Research fallback failed for %r: %s", skill, e)
        return "", [], False


# ---------------------------------------------------------------- curriculum

def clean_curriculum(data) -> dict | None:
    if not isinstance(data, dict):
        return None
    risk = str(data.get("risk", "low")).strip().lower()
    if risk not in ("low", "physical", "high"):
        risk = "low"
    category = str(data.get("category", "")).strip()
    if category not in ("Technology", "Creative & Digital", "Business & Communication", "Media"):
        category = "Technology"
    title = str(data.get("title", "")).strip()[:160]
    summary = str(data.get("summary", "")).strip()[:900]
    outcomes = _strs(data.get("outcomes"), 8, 220)
    prereqs = _strs(data.get("prerequisites"), 6, 160)
    try:
        hours = max(1, min(200, int(float(data.get("duration_hours", 8)))))
    except Exception:
        hours = 8

    modules = []
    raw_modules = data.get("modules") if isinstance(data.get("modules"), list) else []
    for m in raw_modules[:8]:
        if not isinstance(m, dict):
            continue
        mt = str(m.get("title", "")).strip()[:150]
        lessons = []
        for l in (m.get("lessons") if isinstance(m.get("lessons"), list) else [])[:6]:
            if not isinstance(l, dict):
                continue
            lt = str(l.get("title", "")).strip()[:150]
            obj = str(l.get("objective", "")).strip()[:300]
            if lt:
                lessons.append({"title": lt, "objective": obj})
        if mt and lessons:
            modules.append({"title": mt, "summary": str(m.get("summary", "")).strip()[:300], "lessons": lessons})

    if not title or len(modules) < 2:
        return None
    return {"category": category, "title": title, "summary": summary, "outcomes": outcomes, "prerequisites": prereqs,
            "duration_hours": hours, "risk": risk, "modules": modules}


def build_curriculum(skill: str, level: str, notes: str) -> dict | None:
    prompt = (
        f"Design a practical course that teaches '{skill}' to a {level} learner, using these "
        "research notes as the basis.\n\n"
        f"RESEARCH NOTES:\n{notes[:9000]}\n\n"
        "Rules:\n"
        "- 3 to 6 modules, each with 2 to 5 lessons, in a sensible teaching order.\n"
        "- Every lesson objective must be something that can be practised and assessed.\n"
        "- Include at least one hands-on project lesson near the end.\n"
        "- 'risk' is 'low' for digital/knowledge skills, 'physical' if learning it needs "
        "physical technique or supervision (sport, martial arts, cooking with fire, etc.), or "
        "'high' if mistakes could cause serious harm (medical, electrical, chemical, legal advice).\n"
        "- 'category' is exactly one of: Technology, Creative & Digital, Business & Communication, Media.\n"
        "- duration_hours is the honest total study time for the whole course.\n"
        "Respond with ONLY valid JSON in this shape:\n"
        '{"title": "...", "category": "Technology", "summary": "2-3 sentences", "risk": "low", "duration_hours": 8, '
        '"outcomes": ["learners can ..."], "prerequisites": ["..."], '
        '"modules": [{"title": "...", "summary": "...", "lessons": [{"title": "...", "objective": "..."}]}]}'
    )
    try:
        resp = _client.models.generate_content(
            model=GEMINI_MODEL, contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json", max_output_tokens=5000),
        )
        return clean_curriculum(parse_json(resp.text))
    except Exception as e:
        logger.warning("Curriculum failed for %r: %s", skill, e)
        return None


# ---------------------------------------------------------------- lesson

def clean_lesson(data) -> dict | None:
    if not isinstance(data, dict):
        return None
    scenes = []
    for s in (data.get("scenes") if isinstance(data.get("scenes"), list) else [])[:7]:
        if not isinstance(s, dict):
            continue
        heading = str(s.get("heading", "")).strip()[:120]
        bullets = _strs(s.get("bullets"), 4, 140)
        narration = str(s.get("narration", "")).strip()[:900]
        if heading and bullets and narration:
            scenes.append({"heading": heading, "bullets": bullets, "narration": narration})
    if len(scenes) < 2:
        return None

    practice = data.get("practice") if isinstance(data.get("practice"), dict) else {}
    task = str(practice.get("task", "")).strip()[:900]
    rubric = _strs(practice.get("rubric"), 6, 200)

    check = []
    for q in (data.get("check") if isinstance(data.get("check"), list) else [])[:4]:
        if not isinstance(q, dict):
            continue
        opts = q.get("options")
        try:
            ci = int(q.get("correct_index"))
        except Exception:
            continue
        if isinstance(opts, list) and len(opts) == 4 and 0 <= ci <= 3 and str(q.get("question", "")).strip():
            check.append({"question": str(q["question"]).strip()[:300],
                          "options": [str(o).strip()[:200] for o in opts], "correct_index": ci,
                          "why": str(q.get("why", "")).strip()[:300]})
    return {"scenes": scenes, "practice": {"task": task, "rubric": rubric}, "check": check,
            "takeaway": str(data.get("takeaway", "")).strip()[:300]}


def build_lesson(course_title: str, level: str, module_title: str, lesson_title: str,
                 objective: str, outcomes: list[str]) -> dict | None:
    prompt = (
        f"Write one lesson for the course '{course_title}' ({level}).\n"
        f"Module: {module_title}\nLesson: {lesson_title}\nObjective: {objective}\n"
        f"Course outcomes: {'; '.join(outcomes[:6])}\n\n"
        "Teach it like a patient instructor. Use a concrete example. Be accurate; if something "
        "depends on version or context, say so instead of guessing.\n"
        "- 4 to 6 'scenes'. Each scene has a short 'heading', 2-4 short 'bullets' shown on the "
        "slide, and 'narration' (2-4 spoken sentences, natural prose, no markdown) that explains "
        "the slide rather than reading the bullets.\n"
        "- 'practice': one realistic task the learner can do and submit, plus a 'rubric' of 3-5 "
        "observable criteria that say what good work looks like.\n"
        "- 'check': 3 multiple-choice questions, exactly 4 options each, with correct_index (0-3) "
        "and a one-sentence 'why'.\n"
        "- 'takeaway': one sentence.\n"
        "Respond with ONLY valid JSON:\n"
        '{"scenes": [{"heading": "...", "bullets": ["..."], "narration": "..."}], '
        '"practice": {"task": "...", "rubric": ["..."]}, '
        '"check": [{"question": "...", "options": ["...","...","...","..."], "correct_index": 0, "why": "..."}], '
        '"takeaway": "..."}'
    )
    try:
        resp = _client.models.generate_content(
            model=GEMINI_MODEL, contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json", max_output_tokens=5000),
        )
        return clean_lesson(parse_json(resp.text))
    except Exception as e:
        logger.warning("Lesson failed for %r: %s", lesson_title, e)
        return None


def answer_question(course_title: str, lesson_title: str, lesson_text: str, question: str) -> str:
    prompt = (
        f"You are the IMOWE instructor for the course '{course_title}'. The learner is on the "
        f"lesson '{lesson_title}'. Lesson content:\n{lesson_text[:5000]}\n\n"
        f"Learner's question: {question[:800]}\n\n"
        "Answer clearly and concisely in plain language with an example if it helps. Stay "
        "accurate; say so if you are unsure. No markdown headers."
    )
    try:
        resp = _client.models.generate_content(
            model=GEMINI_MODEL, contents=prompt,
            config=types.GenerateContentConfig(max_output_tokens=1200),
        )
        return (resp.text or "").strip()
    except Exception as e:
        logger.warning("SkillPath answer failed: %s", e)
        return ""
