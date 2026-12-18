"""
Shared Grok (xAI) client and helpers, used by ai_tutor, materials (topic
extraction), narration (audio summaries), quiz, study tools and SkillPath.

xAI's API is OpenAI-compatible, so this talks to it with plain httpx.
Embeddings (RAG) are not offered by xAI, so those stay on Gemini, optionally:
set GEMINI_API_KEY only if you want AI Tutor retrieval over long materials.
"""
import base64
import json
import logging

import httpx

from app.config import settings

logger = logging.getLogger("imowe.ai")

XAI_BASE = "https://api.x.ai/v1"
GROK_MODEL = settings.GROK_MODEL
MAX_PDF_PAGES_FOR_VISION = 20


class GrokError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _messages(content, system):
    """content: a prompt string, or a list of {"role": "user"|"assistant", "content": ...}."""
    msgs = [{"role": "system", "content": system}] if system else []
    if isinstance(content, str):
        msgs.append({"role": "user", "content": content})
    else:
        msgs.extend(content)
    return msgs


class GrokClient:
    def __init__(self, api_key: str, model: str):
        self.model = model
        self._headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    def _body(self, content, system, max_tokens, stream=False, search=False):
        body = {"model": self.model, "messages": _messages(content, system), "max_tokens": max_tokens}
        if settings.GROK_REASONING_EFFORT:
            body["reasoning_effort"] = settings.GROK_REASONING_EFFORT
        if stream:
            body["stream"] = True
        if search:
            body["search_parameters"] = {"mode": "auto", "return_citations": True, "max_search_results": 10}
        return body

    @staticmethod
    def _check(r: httpx.Response):
        if r.status_code >= 400:
            raise GrokError(f"xAI API error {r.status_code}: {r.text[:300]}", r.status_code)

    # ---- sync (used from threadpool code)
    def chat_cited(self, content, *, system=None, max_tokens=1024, timeout=20, search=False):
        """Returns (text, citations[list of url strings])."""
        r = httpx.post(f"{XAI_BASE}/chat/completions", headers=self._headers, timeout=timeout,
                       json=self._body(content, system, max_tokens, search=search))
        if search and r.status_code in (400, 404, 410, 422):  # live search not available for this model/key
            logger.warning("xAI live search rejected (%s); retrying without it", r.status_code)
            r = httpx.post(f"{XAI_BASE}/chat/completions", headers=self._headers, timeout=timeout,
                           json=self._body(content, system, max_tokens))
        self._check(r)
        data = r.json()
        text = (data["choices"][0]["message"].get("content") or "").strip()
        return text, [c for c in (data.get("citations") or []) if isinstance(c, str)]

    def chat(self, content, *, system=None, max_tokens=1024, timeout=20) -> str:
        return self.chat_cited(content, system=system, max_tokens=max_tokens, timeout=timeout)[0]

    def vision(self, data: bytes, mime: str, prompt: str, *, max_tokens=4000, timeout=60) -> str:
        """Read text from an image, or from a scanned PDF (pages are rendered to images)."""
        images = []
        if mime == "application/pdf":
            try:
                import fitz  # pymupdf
            except ImportError:
                logger.warning("pymupdf not installed; cannot read scanned PDFs")
                return ""
            doc = fitz.open(stream=data, filetype="pdf")
            for page in list(doc)[:MAX_PDF_PAGES_FOR_VISION]:
                png = page.get_pixmap(matrix=fitz.Matrix(1.6, 1.6)).tobytes("png")
                images.append(("image/png", png))
        else:
            images.append((mime, data))
        parts = [{"type": "image_url", "image_url": {
            "url": f"data:{m};base64,{base64.b64encode(b).decode()}", "detail": "high"}} for m, b in images]
        parts.append({"type": "text", "text": prompt})
        return self.chat([{"role": "user", "content": parts}], max_tokens=max_tokens, timeout=timeout)

    # ---- async (used by the AI Tutor)
    async def achat(self, content, *, system=None, max_tokens=900, timeout=20) -> str:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.post(f"{XAI_BASE}/chat/completions", headers=self._headers,
                             json=self._body(content, system, max_tokens))
        self._check(r)
        return (r.json()["choices"][0]["message"].get("content") or "").strip()

    async def astream(self, content, *, system=None, max_tokens=900, timeout=30):
        """Async generator of text deltas."""
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10)) as c:
            async with c.stream("POST", f"{XAI_BASE}/chat/completions", headers=self._headers,
                                json=self._body(content, system, max_tokens, stream=True)) as r:
                if r.status_code >= 400:
                    body = (await r.aread()).decode("utf-8", "ignore")[:300]
                    raise GrokError(f"xAI API error {r.status_code}: {body}", r.status_code)
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        delta = json.loads(payload)["choices"][0]["delta"].get("content")
                    except Exception:
                        continue
                    if delta:
                        yield delta


client = GrokClient(settings.XAI_API_KEY, GROK_MODEL) if settings.XAI_API_KEY else None

# Optional: Gemini embeddings for retrieval (xAI has no embeddings endpoint).
embed_client = None
if settings.GEMINI_API_KEY:
    try:
        from google import genai
        from google.genai import types as _gtypes
        embed_client = genai.Client(
            api_key=settings.GEMINI_API_KEY,
            http_options=_gtypes.HttpOptions(timeout=20000),
        )
    except Exception:
        logger.warning("GEMINI_API_KEY set but google-genai is not installed; retrieval disabled")


def is_configured() -> bool:
    return client is not None


def extract_topics(text: str) -> list[str]:
    """
    Given raw material text, ask the model for a short list of key topics.
    Returns a plain list of strings; empty list if AI isn't configured
    or the model's response can't be parsed.
    """
    if not client or not text.strip():
        return []

    prompt = (
        "Read the following study material and list the 5-8 most important "
        "topics or concepts it covers. Respond with ONLY a JSON array of short "
        "strings, nothing else, e.g. [\"Topic one\", \"Topic two\"].\n\n"
        f"MATERIAL:\n{text[:12000]}"
    )
    try:
        response = client.chat(prompt, max_tokens=1500)
        raw = response.strip()
        if raw.startswith("```"):
            raw = raw.strip("`").replace("json", "", 1).strip()
        topics = json.loads(raw)
        if isinstance(topics, list):
            return [str(t) for t in topics][:8]
    except Exception:
        pass
    return []


def generate_narration_script(text: str, title: str) -> str:
    """
    Produces a spoken-style summary of a material for text-to-speech -
    explains the key ideas in plain language, includes an example where it
    helps understanding, and is written as natural spoken prose rather than
    a word-for-word reading of the source. Returns '' if generation fails.
    """
    if not client or not text.strip():
        return ""

    prompt = (
        f"You're preparing a short audio summary of a study material titled '{title}' "
        "for a university student to listen to. Write a clear, spoken-style summary of "
        "the key ideas - explain concepts in plain language, and include a simple example "
        "wherever it would genuinely help understanding. Do NOT read the material "
        "word-for-word; actually summarize and explain it, the way a tutor would talking "
        "it through out loud. Keep it focused - a few short paragraphs, not exhaustive. "
        "Write it as natural spoken prose with no markdown, no headers, no bullet points, "
        "since this will be converted directly to audio.\n\n"
        f"MATERIAL:\n{text[:12000]}"
    )
    try:
        response = client.chat(prompt, max_tokens=1500)
        return (response or "").strip()
    except Exception:
        return ""


def explain_passage(passage: str, title: str, question: str = "") -> dict | None:
    """
    Explains a passage a student has just listened to, in plain language.
    Breaks down difficult words and long or complex sentences when they matter.
    Returns {"explanation": str, "terms": [{"term","meaning"}], "sentences": [{"original","plain"}]}
    or None if generation fails.
    """
    if not client or not (passage or "").strip():
        return None
    ask = (f"The student also asks: {question.strip()[:400]}\n" if (question or "").strip() else "")
    prompt = (
        f"A university student is listening to '{title}' being read aloud and paused to ask you to explain "
        "what was just read. Explain the passage clearly, the way a patient tutor would: plain words, short "
        "sentences, and a simple everyday example if it helps. "
        f"{ask}"
        "Then, ONLY where it genuinely helps understanding, break down: (a) difficult or technical words "
        "and phrases, giving a simple meaning, and (b) long or complicated sentences, rewriting each in plain "
        "English step by step. Skip anything easy; if nothing is hard, return empty lists. "
        "Stay faithful to the passage; do not invent facts it does not support.\n\n"
        'Reply with JSON only, no markdown fences: {"explanation": "...", '
        '"terms": [{"term": "...", "meaning": "..."}], '
        '"sentences": [{"original": "...", "plain": "..."}]}. '
        "At most 6 terms and 3 sentences.\n\n"
        f"PASSAGE:\n{passage[:3000]}"
    )
    try:
        raw = client.chat(prompt, max_tokens=1500, timeout=40)
    except Exception:
        logger.exception("explain_passage failed")
        return None
    import re
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S).strip()
    data = None
    try:
        data = json.loads(raw)
    except Exception:
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            try:
                data = json.loads(m.group(0))
            except Exception:
                data = None
    if not isinstance(data, dict):
        return {"explanation": raw[:2000], "terms": [], "sentences": []} if raw else None
    terms = [{"term": str(t.get("term", "")).strip()[:80], "meaning": str(t.get("meaning", "")).strip()[:300]}
             for t in (data.get("terms") or []) if isinstance(t, dict) and t.get("term") and t.get("meaning")][:6]
    sents = [{"original": str(t.get("original", "")).strip()[:500], "plain": str(t.get("plain", "")).strip()[:600]}
             for t in (data.get("sentences") or []) if isinstance(t, dict) and t.get("original") and t.get("plain")][:3]
    explanation = str(data.get("explanation", "")).strip()[:2500]
    if not explanation:
        return None
    return {"explanation": explanation, "terms": terms, "sentences": sents}


def generate_quiz_questions(context_text: str, num_questions: int = 5) -> list[dict]:
    """
    Asks the model for multiple-choice questions grounded in the given text.
    Returns a list of dicts: {question, options: [4 strings], correct_index, topic}.
    Returns [] if generation or parsing fails.
    """
    if not client or not context_text.strip():
        return []

    prompt = (
        f"Based on the study material below, write {num_questions} multiple-choice "
        "quiz questions to test understanding. Each question must have exactly 4 "
        "options with exactly one correct answer, and a short 'topic' label (2-4 words) "
        "identifying which specific concept the question tests - this is used to track "
        "which topics the student is strong or weak in, so make topic labels specific "
        "and reusable (e.g. 'Agenda Setting Theory', not just 'Media Theories'). "
        "Respond with ONLY valid JSON in this exact shape, nothing else:\n"
        '[{"question": "...", "options": ["...", "...", "...", "..."], "correct_index": 0, "topic": "..."}]\n\n'
        f"MATERIAL:\n{context_text[:12000]}"
    )
    try:
        response = client.chat(prompt, max_tokens=1500)
        raw = response.strip()
        if raw.startswith("```"):
            raw = raw.strip("`").replace("json", "", 1).strip()
        questions = json.loads(raw)
        cleaned = []
        for q in questions:
            if (
                isinstance(q, dict)
                and "question" in q
                and "options" in q
                and len(q["options"]) == 4
                and "correct_index" in q
                and 0 <= q["correct_index"] <= 3
            ):
                q.setdefault("topic", "General")
                cleaned.append(q)
        return cleaned
    except Exception:
        return []
