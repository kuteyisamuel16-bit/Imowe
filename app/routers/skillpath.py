"""
app/routers/skillpath.py - SkillPath: learn a practical skill from an AI-built course.

Courses are shared: one course per (skill, level), researched and written once, then reused by
every learner. Lessons are written the first time someone opens them and cached for everyone.
Each learner has their own enrolment, pace and progress.

GET  /skillpath/categories
GET  /skillpath/courses?q=&category=&level=
POST /skillpath/courses/generate          {skill, level}  -> finds or builds the course
GET  /skillpath/courses/{id}
POST /skillpath/courses/{id}/enroll       {pace_days}
GET  /skillpath/my
GET  /skillpath/lessons/{id}
POST /skillpath/lessons/{id}/complete     {answers: [..]} -> grades the knowledge check
POST /skillpath/lessons/{id}/ask          {question}
"""
import json
import logging
import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import entitlements, models, skillpath_ai
from app.database import get_db
from app.deps import get_current_user
from app.ratelimit import skill_course_limit, skill_ask_limit, enforce

logger = logging.getLogger("imowe.skillpath")

router = APIRouter(prefix="/skillpath", tags=["skillpath"])

CATEGORIES = [
    {"id": "Technology", "blurb": "Coding, data, cybersecurity, IT",
     "examples": ["Python", "SQL", "Web development", "Excel for work"]},
    {"id": "Creative & Digital", "blurb": "Design, video, writing, content",
     "examples": ["Graphic design", "Video editing", "UI design", "Copywriting"]},
    {"id": "Business & Communication", "blurb": "Work, money and speaking skills",
     "examples": ["Social media management", "Public speaking", "Project management", "Bookkeeping basics"]},
    {"id": "Media", "blurb": "Audio, camera, animation, storytelling",
     "examples": ["Camera movement", "Podcast production", "2D animation", "Photography basics"]},
    {"id": "Physical Skills", "blurb": "Needs supervised practice. Coming later.",
     "examples": [], "coming_soon": True},
]
CATEGORY_IDS = [c["id"] for c in CATEGORIES if not c.get("coming_soon")]
LEVELS = ("beginner", "intermediate", "advanced")
PACES = (7, 14, 30, 60, 90)


# ------------------------------------------------------------------ helpers

def _json(value, default):
    try:
        return json.loads(value) if value else default
    except Exception:
        return default


def _norm_skill(skill: str) -> str:
    s = re.sub(r"[^a-z0-9+#.\- ]", " ", (skill or "").lower())
    return re.sub(r"\s+", " ", s).strip()


def _clean_skill(skill: str) -> str:
    return re.sub(r"\s+", " ", (skill or "").replace("\n", " ")).strip()[:80]


def _lessons(db: Session, course_id: str) -> list[models.SkillLesson]:
    return (
        db.query(models.SkillLesson)
        .filter(models.SkillLesson.course_id == course_id)
        .order_by(models.SkillLesson.module_index, models.SkillLesson.lesson_index)
        .all()
    )


def _done_ids(db: Session, user_id: str, course_id: str) -> set[str]:
    rows = (
        db.query(models.SkillProgress.lesson_id)
        .filter(models.SkillProgress.user_id == user_id, models.SkillProgress.course_id == course_id)
        .all()
    )
    return {r[0] for r in rows}


def _enrollment(db: Session, user_id: str, course_id: str):
    return (
        db.query(models.SkillEnrollment)
        .filter(models.SkillEnrollment.user_id == user_id, models.SkillEnrollment.course_id == course_id)
        .first()
    )


def _enroll_out(enr: models.SkillEnrollment | None, total: int) -> dict | None:
    if not enr:
        return None
    target = enr.started_at + timedelta(days=enr.pace_days)
    per_week = round(total / max(1, enr.pace_days) * 7, 1) if total else 0
    return {"pace_days": enr.pace_days, "started_at": enr.started_at, "target_date": target,
            "lessons_per_week": per_week}


def _card(c: models.SkillCourse, lesson_count: int, enrolled: bool) -> dict:
    return {"id": c.id, "title": c.title, "skill": c.skill, "category": c.category, "level": c.level,
            "summary": c.summary or "", "duration_hours": c.duration_hours, "lesson_count": lesson_count,
            "enrolled": enrolled}


def _course_or_404(db: Session, course_id: str) -> models.SkillCourse:
    c = db.query(models.SkillCourse).filter(models.SkillCourse.id == course_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Course not found.")
    return c


def _course_detail(db: Session, c: models.SkillCourse, user_id: str) -> dict:
    lessons = _lessons(db, c.id)
    done = _done_ids(db, user_id, c.id)
    mods = _json(c.modules, [])
    out_mods = []
    for mi, m in enumerate(mods):
        ls = [l for l in lessons if l.module_index == mi]
        out_mods.append({
            "index": mi, "title": m.get("title", f"Module {mi + 1}"), "summary": m.get("summary", ""),
            "lessons": [{"id": l.id, "title": l.title, "objective": l.objective or "",
                         "done": l.id in done} for l in ls],
        })
    total = len(lessons)
    nxt = next((l for l in lessons if l.id not in done), None)
    enr = _enrollment(db, user_id, c.id)
    return {
        "id": c.id, "title": c.title, "skill": c.skill, "category": c.category, "level": c.level,
        "summary": c.summary or "", "outcomes": _json(c.outcomes, []),
        "prerequisites": _json(c.prerequisites, []), "duration_hours": c.duration_hours,
        "sources": _json(c.sources, []), "researched": bool(c.researched),
        "modules": out_mods, "lesson_count": total,
        "progress": {"done": len(done & {l.id for l in lessons}), "total": total,
                     "percent": round(100 * len(done & {l.id for l in lessons}) / total) if total else 0},
        "next_lesson_id": nxt.id if nxt else None,
        "enrollment": _enroll_out(enr, total),
        "price": entitlements.COURSE_PRICES.get(c.level),
        "owned": bool(enr) or entitlements.has_course(db, user_id, c.id),
        "buy_required": entitlements.enforced(),
    }


# ------------------------------------------------------------------ catalogue

@router.get("/categories")
def categories(current_user: models.User = Depends(get_current_user)):
    return CATEGORIES


@router.get("/courses")
def list_courses(
    q: str = "", category: str = "", level: str = "",
    db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user),
):
    query = db.query(models.SkillCourse)
    q = q.strip()[:80]
    if q:
        like = f"%{q}%"
        query = query.filter(models.SkillCourse.title.ilike(like) | models.SkillCourse.skill.ilike(like))
    if category in CATEGORY_IDS:
        query = query.filter(models.SkillCourse.category == category)
    if level in LEVELS:
        query = query.filter(models.SkillCourse.level == level)
    courses = query.order_by(models.SkillCourse.created_at.desc()).limit(40).all()
    if not courses:
        return []
    ids = [c.id for c in courses]
    counts = dict(
        db.query(models.SkillLesson.course_id, func.count(models.SkillLesson.id))
        .filter(models.SkillLesson.course_id.in_(ids)).group_by(models.SkillLesson.course_id).all()
    )
    enrolled = {
        r[0] for r in db.query(models.SkillEnrollment.course_id)
        .filter(models.SkillEnrollment.user_id == current_user.id, models.SkillEnrollment.course_id.in_(ids)).all()
    }
    return [_card(c, counts.get(c.id, 0), c.id in enrolled) for c in courses]


class GenerateIn(BaseModel):
    skill: str = Field(min_length=2, max_length=80)
    level: str = "beginner"


@router.post("/courses/generate", dependencies=[Depends(skill_course_limit)])
def generate_course(
    payload: GenerateIn,
    db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user),
):
    skill = _clean_skill(payload.skill)
    level = payload.level if payload.level in LEVELS else "beginner"
    norm = _norm_skill(skill)
    if len(norm) < 2:
        raise HTTPException(status_code=400, detail="Tell us which skill you'd like to learn.")
    key = f"{norm}|{level}"

    existing = db.query(models.SkillCourse).filter(models.SkillCourse.key == key).first()
    if existing:  # shared core course: reuse it, no AI cost
        return {"course": _course_detail(db, existing, current_user.id), "reused": True}

    if not skillpath_ai.is_configured():
        raise HTTPException(status_code=503, detail="SkillPath isn't available right now.")
    entitlements.ensure_allowed(db, current_user.id)

    notes, sources, researched = skillpath_ai.research_skill(skill, level)
    if not notes:
        raise HTTPException(status_code=502, detail="Couldn't research that skill this time. Please try again.")
    cur = skillpath_ai.build_curriculum(skill, level, notes)
    if not cur:
        raise HTTPException(status_code=502, detail="Couldn't build the course this time. Please try again.")
    if cur["risk"] != "low":
        raise HTTPException(status_code=422, detail=(
            "This skill needs hands-on practice with a qualified person, so SkillPath can't teach it "
            "safely yet. Try a digital or knowledge-based skill for now."))

    course = models.SkillCourse(
        key=key, skill=skill, category=cur["category"], level=level, title=cur["title"],
        summary=cur["summary"], outcomes=json.dumps(cur["outcomes"]), prerequisites=json.dumps(cur["prerequisites"]),
        modules=json.dumps([{"title": m["title"], "summary": m["summary"]} for m in cur["modules"]]),
        sources=json.dumps(sources), researched=researched, duration_hours=cur["duration_hours"],
        created_by=current_user.id,
    )
    db.add(course)
    try:
        db.flush()
    except IntegrityError:  # someone built the same course a moment ago
        db.rollback()
        existing = db.query(models.SkillCourse).filter(models.SkillCourse.key == key).first()
        if existing:
            return {"course": _course_detail(db, existing, current_user.id), "reused": True}
        raise HTTPException(status_code=500, detail="Couldn't save the course. Please try again.")
    for mi, m in enumerate(cur["modules"]):
        for li, l in enumerate(m["lessons"]):
            db.add(models.SkillLesson(course_id=course.id, module_index=mi, lesson_index=li,
                                      title=l["title"], objective=l["objective"]))
    db.commit()
    db.refresh(course)
    entitlements.add_usage(db, current_user.id, entitlements.COST["skill_course"])
    return {"course": _course_detail(db, course, current_user.id), "reused": False}


@router.get("/courses/{course_id}")
def course_detail(course_id: str, db: Session = Depends(get_db),
                  current_user: models.User = Depends(get_current_user)):
    return _course_detail(db, _course_or_404(db, course_id), current_user.id)


class EnrollIn(BaseModel):
    pace_days: int = 30


@router.post("/courses/{course_id}/enroll")
def enroll(course_id: str, payload: EnrollIn, db: Session = Depends(get_db),
           current_user: models.User = Depends(get_current_user)):
    course = _course_or_404(db, course_id)
    pace = payload.pace_days if payload.pace_days in PACES else 30
    enr = _enrollment(db, current_user.id, course.id)
    # Courses are bought per level. People already enrolled before this change keep access.
    if entitlements.enforced() and not enr and not entitlements.has_course(db, current_user.id, course.id):
        raise HTTPException(status_code=402, detail={
            "code": "course_purchase_required",
            "msg": f"Buy this course (${entitlements.COURSE_PRICES.get(course.level, 0)}) to start learning."})
    if enr:
        enr.pace_days = pace  # re-enrolling just changes the pace
    else:
        db.add(models.SkillEnrollment(user_id=current_user.id, course_id=course.id, pace_days=pace))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return _course_detail(db, course, current_user.id)


@router.get("/my")
def my_learning(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    enrs = (
        db.query(models.SkillEnrollment)
        .filter(models.SkillEnrollment.user_id == current_user.id)
        .order_by(models.SkillEnrollment.started_at.desc()).all()
    )
    out = []
    for enr in enrs:
        c = db.query(models.SkillCourse).filter(models.SkillCourse.id == enr.course_id).first()
        if not c:
            continue
        d = _course_detail(db, c, current_user.id)
        nxt_title = None
        if d["next_lesson_id"]:
            for m in d["modules"]:
                for l in m["lessons"]:
                    if l["id"] == d["next_lesson_id"]:
                        nxt_title = l["title"]
        out.append({**_card(c, d["lesson_count"], True), "progress": d["progress"],
                    "next_lesson_id": d["next_lesson_id"], "next_lesson_title": nxt_title,
                    "enrollment": d["enrollment"]})
    return out


# ------------------------------------------------------------------ lessons

def _lesson_or_404(db: Session, lesson_id: str):
    l = db.query(models.SkillLesson).filter(models.SkillLesson.id == lesson_id).first()
    if not l:
        raise HTTPException(status_code=404, detail="Lesson not found.")
    c = _course_or_404(db, l.course_id)
    return l, c


def _require_enrolled(db: Session, user_id: str, course_id: str):
    if not _enrollment(db, user_id, course_id):
        raise HTTPException(status_code=403, detail="Enrol in this course to start learning.")


@router.get("/lessons/{lesson_id}")
def open_lesson(lesson_id: str, db: Session = Depends(get_db),
                current_user: models.User = Depends(get_current_user)):
    lesson, course = _lesson_or_404(db, lesson_id)
    _require_enrolled(db, current_user.id, course.id)

    if not lesson.content:  # first learner to open it writes it for everyone
        if not skillpath_ai.is_configured():
            raise HTTPException(status_code=503, detail="SkillPath isn't available right now.")
        enforce(str(current_user.id), "skill_lesson", [(8, 600), (60, 24 * 3600)], "opening new lessons")
        entitlements.ensure_allowed(db, current_user.id)
        mods = _json(course.modules, [])
        module_title = mods[lesson.module_index]["title"] if lesson.module_index < len(mods) else ""
        data = skillpath_ai.build_lesson(course.title, course.level, module_title, lesson.title,
                                         lesson.objective or "", _json(course.outcomes, []))
        if not data:
            raise HTTPException(status_code=502, detail="Couldn't write this lesson. Please try again.")
        db.refresh(lesson)
        if not lesson.content:
            lesson.content = json.dumps(data)
            lesson.generated_at = datetime.utcnow()
            db.commit()
            entitlements.add_usage(db, current_user.id, entitlements.COST["skill_lesson"])

    content = _json(lesson.content, {})
    siblings = _lessons(db, course.id)
    idx = next((i for i, l in enumerate(siblings) if l.id == lesson.id), 0)
    mods = _json(course.modules, [])
    enr = _enrollment(db, current_user.id, course.id)
    if enr:
        enr.last_lesson_id = lesson.id
        db.commit()
    return {
        "id": lesson.id, "course_id": course.id, "course_title": course.title, "title": lesson.title,
        "objective": lesson.objective or "",
        "module_title": mods[lesson.module_index]["title"] if lesson.module_index < len(mods) else "",
        "scenes": content.get("scenes", []),
        "practice": content.get("practice", {"task": "", "rubric": []}),
        "check": [{"question": q["question"], "options": q["options"]} for q in content.get("check", [])],
        "takeaway": content.get("takeaway", ""),
        "done": lesson.id in _done_ids(db, current_user.id, course.id),
        "prev_id": siblings[idx - 1].id if idx > 0 else None,
        "next_id": siblings[idx + 1].id if idx + 1 < len(siblings) else None,
        "position": {"number": idx + 1, "total": len(siblings)},
    }


class CompleteIn(BaseModel):
    answers: list[int] = []


@router.post("/lessons/{lesson_id}/complete")
def complete_lesson(lesson_id: str, payload: CompleteIn, db: Session = Depends(get_db),
                    current_user: models.User = Depends(get_current_user)):
    lesson, course = _lesson_or_404(db, lesson_id)
    _require_enrolled(db, current_user.id, course.id)
    if not lesson.content:
        raise HTTPException(status_code=400, detail="Open the lesson first.")
    check = _json(lesson.content, {}).get("check", [])

    review, score = [], 0
    for i, q in enumerate(check):
        sel = payload.answers[i] if i < len(payload.answers) else None
        ok = sel == q["correct_index"]
        score += 1 if ok else 0
        review.append({"question": q["question"], "options": q["options"], "selected_index": sel,
                       "correct_index": q["correct_index"], "why": q.get("why", ""), "correct": ok})

    row = (
        db.query(models.SkillProgress)
        .filter(models.SkillProgress.user_id == current_user.id, models.SkillProgress.lesson_id == lesson.id)
        .first()
    )
    if row:  # keep the best result
        if check and (row.check_score is None or score > row.check_score):
            row.check_score, row.check_total = score, len(check)
    else:
        db.add(models.SkillProgress(user_id=current_user.id, course_id=course.id, lesson_id=lesson.id,
                                    check_score=score if check else None, check_total=len(check) or None))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    detail = _course_detail(db, course, current_user.id)
    return {"score": score, "total": len(check), "review": review, "progress": detail["progress"],
            "next_lesson_id": detail["next_lesson_id"]}


class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=800)


@router.post("/lessons/{lesson_id}/ask", dependencies=[Depends(skill_ask_limit), Depends(entitlements.gate("skill_ask"))])
def ask_instructor(lesson_id: str, payload: AskIn, db: Session = Depends(get_db),
                   current_user: models.User = Depends(get_current_user)):
    lesson, course = _lesson_or_404(db, lesson_id)
    _require_enrolled(db, current_user.id, course.id)
    if not skillpath_ai.is_configured():
        raise HTTPException(status_code=503, detail="Your instructor isn't available right now.")
    content = _json(lesson.content, {})
    text = " ".join(
        f"{s['heading']}. {s['narration']}" for s in content.get("scenes", [])
    ) or (lesson.objective or lesson.title)
    answer = skillpath_ai.answer_question(course.title, lesson.title, text, payload.question)
    if not answer:
        raise HTTPException(status_code=502, detail="Couldn't answer that this time. Please try again.")
    return {"answer": answer}
