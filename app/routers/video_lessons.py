"""
app/routers/video_lessons.py - video lessons with real AI-generated clips.

POST /video-lessons/generate turns one tutor answer into scenes (heading, bullets, narration, visual).
It returns right away; a Grok Imagine video clip is then generated in the background for every scene.
The app plays the narration (from /narration/speak) over each scene's clip, showing slide text on top,
and picks clips up as they finish (GET /video-lessons/{id}, GET /video-lessons/{id}/clips/{n}).
A lesson is saved per answer, so tapping "Make video lesson" again returns it instantly.
"""
import asyncio
import json
import logging
from datetime import datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.database import get_db, SessionLocal
from app.deps import get_current_user
from app import models, schemas, study_ai, grok_video
from app.ratelimit import video_generate_limit

logger = logging.getLogger("imowe.video")

from app import entitlements

router = APIRouter(prefix="/video-lessons", tags=["video-lessons"])


MAX_CLIP_SCENES = 6
PENDING_STALE_AFTER = timedelta(minutes=20)  # a server restart can orphan a job; don't wait forever


def _out(lesson: models.VideoLesson, cached: bool, db: Session) -> schemas.VideoLessonOut:
    try:
        scenes = json.loads(lesson.content)
    except Exception:
        scenes = []
    rows = (
        db.query(models.VideoClip.scene_index, models.VideoClip.status, models.VideoClip.created_at)
        .filter(models.VideoClip.lesson_id == lesson.id)
        .order_by(models.VideoClip.scene_index)
        .all()
    )
    now = datetime.utcnow()
    clips = [
        schemas.VideoClipOut(
            scene_index=i,
            status="failed" if (st == "pending" and created and now - created > PENDING_STALE_AFTER) else st,
        )
        for i, st, created in rows
    ]
    return schemas.VideoLessonOut(
        id=lesson.id, title=lesson.title, scenes=scenes, clips=clips,
        created_at=lesson.created_at, cached=cached,
    )


async def _make_scene_clip(lesson_id: str, index: int, scene: dict):
    status, request_id, error, data = "failed", None, None, None
    try:
        request_id, data = await grok_video.make_clip(grok_video.build_prompt(scene))
        status = "ready"
    except Exception as e:
        error = str(e)[:290]
        logger.warning("Clip %s of lesson %s failed: %s", index, lesson_id, error)
    db = SessionLocal()
    try:
        clip = db.query(models.VideoClip).filter(
            models.VideoClip.lesson_id == lesson_id, models.VideoClip.scene_index == index
        ).first()
        if clip:
            clip.status, clip.request_id, clip.error, clip.data = status, request_id, error, data
            db.commit()
    finally:
        db.close()


async def generate_clips(lesson_id: str):
    """Background job: one Grok video clip per scene, all in parallel."""
    db = SessionLocal()
    try:
        lesson = db.query(models.VideoLesson).filter(models.VideoLesson.id == lesson_id).first()
        scenes = json.loads(lesson.content) if lesson else []
    finally:
        db.close()
    await asyncio.gather(*[_make_scene_clip(lesson_id, i, sc) for i, sc in enumerate(scenes[:MAX_CLIP_SCENES])])


def _start_clips(lesson: models.VideoLesson, db: Session, background: BackgroundTasks):
    if not grok_video.is_enabled():
        return
    scenes = json.loads(lesson.content)[:MAX_CLIP_SCENES]
    for i in range(len(scenes)):
        db.add(models.VideoClip(lesson_id=lesson.id, scene_index=i, status="pending"))
    db.commit()
    background.add_task(generate_clips, lesson.id)


@router.post("/generate", response_model=schemas.VideoLessonOut, dependencies=[Depends(video_generate_limit), Depends(entitlements.gate("video"))])
def generate_lesson(
    payload: schemas.VideoGenerateIn,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    answer_text = (payload.text or "").strip()
    question = (payload.question or "").strip()
    course_title = None
    message_id = None

    if payload.message_id:
        message = (
            db.query(models.AIInteraction)
            .filter(
                models.AIInteraction.id == payload.message_id,
                models.AIInteraction.user_id == current_user.id,
                models.AIInteraction.role == "assistant",
            )
            .first()
        )
        if not message:
            raise HTTPException(status_code=404, detail="That answer was not found.")
        message_id = message.id

        existing = (
            db.query(models.VideoLesson)
            .filter(models.VideoLesson.user_id == current_user.id, models.VideoLesson.message_id == message_id)
            .order_by(models.VideoLesson.created_at.desc())
            .first()
        )
        if existing:
            return _out(existing, cached=True, db=db)

        answer_text = message.content or ""  # use what is stored, not what the browser sent
        if message.thread_id and not question:
            q = (
                db.query(models.AIInteraction.content)
                .filter(
                    models.AIInteraction.thread_id == message.thread_id,
                    models.AIInteraction.role == "user",
                    models.AIInteraction.created_at <= message.created_at,
                )
                .order_by(models.AIInteraction.created_at.desc())
                .first()
            )
            question = q[0] if q else ""
        if message.study_space_id:
            space = db.query(models.StudySpace).filter(models.StudySpace.id == message.study_space_id).first()
            course_title = space.course.title if space and space.course else None

    if len(answer_text) < 40:
        raise HTTPException(status_code=400, detail="This answer is too short to turn into a lesson.")
    if not study_ai.is_configured():
        raise HTTPException(status_code=503, detail="Video lessons are not available right now.")

    script = study_ai.generate_video_script(answer_text, question, course_title)
    if not script:
        raise HTTPException(status_code=502, detail="Couldn't write the lesson this time. Please try again.")

    lesson = models.VideoLesson(
        user_id=current_user.id,
        message_id=message_id,
        title=script["title"],
        content=json.dumps(script["scenes"]),
    )
    db.add(lesson)
    db.commit()
    db.refresh(lesson)
    _start_clips(lesson, db, background)
    return _out(lesson, cached=False, db=db)


def _own_lesson(lesson_id: str, db: Session, user: models.User) -> models.VideoLesson:
    lesson = db.query(models.VideoLesson).filter(
        models.VideoLesson.id == lesson_id, models.VideoLesson.user_id == user.id
    ).first()
    if not lesson:
        raise HTTPException(status_code=404, detail="Lesson not found.")
    return lesson


@router.get("/{lesson_id}", response_model=schemas.VideoLessonOut)
def get_lesson(
    lesson_id: str,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Lesson plus the state of each scene's video clip (the app polls this while clips render)."""
    return _out(_own_lesson(lesson_id, db, current_user), cached=True, db=db)


@router.get("/{lesson_id}/clips/{scene_index}")
def get_clip(
    lesson_id: str,
    scene_index: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _own_lesson(lesson_id, db, current_user)
    clip = db.query(models.VideoClip).filter(
        models.VideoClip.lesson_id == lesson_id, models.VideoClip.scene_index == scene_index
    ).first()
    if not clip or clip.status != "ready" or not clip.data:
        raise HTTPException(status_code=404, detail="That clip isn't ready.")
    return Response(content=bytes(clip.data), media_type="video/mp4", headers={"Cache-Control": "private, max-age=86400"})
