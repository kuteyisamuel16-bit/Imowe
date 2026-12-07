import uuid
import enum
from datetime import datetime

from sqlalchemy import (
    Column, String, Integer, Float, Boolean, ForeignKey, DateTime, Date, Enum, Text, UniqueConstraint, LargeBinary
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.database import Base


def gen_uuid():
    return str(uuid.uuid4())


class User(Base):
    __tablename__ = "users"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    full_name = Column(String(150), nullable=False)
    email = Column(String(255), unique=True, index=True, nullable=False)
    hashed_password = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    academic_profile = relationship(
        "AcademicProfile", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    study_spaces = relationship("StudySpace", back_populates="user", cascade="all, delete-orphan")


class AcademicProfile(Base):
    __tablename__ = "academic_profiles"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), unique=True, nullable=False)

    institution = Column(String(200), nullable=True)
    programme = Column(String(200), nullable=True)
    level = Column(Integer, default=1)
    xp = Column(Integer, default=0)
    avatar_url = Column(String(500), nullable=True)

    user = relationship("User", back_populates="academic_profile")


class Course(Base):
    __tablename__ = "courses"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)

    title = Column(String(200), nullable=False)
    subtitle = Column(String(200), nullable=True)
    cover_color = Column(String(20), nullable=True)
    cover_image_url = Column(String(500), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)

    study_spaces = relationship("StudySpace", back_populates="course", cascade="all, delete-orphan")


class StudySpaceStatus(str, enum.Enum):
    current = "current"
    completed = "completed"
    archived = "archived"


class StudySpace(Base):
    __tablename__ = "study_spaces"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)
    course_id = Column(UUID(as_uuid=False), ForeignKey("courses.id"), nullable=False)

    status = Column(Enum(StudySpaceStatus), default=StudySpaceStatus.current)
    progress_percent = Column(Float, default=0.0)
    next_up = Column(String(200), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", back_populates="study_spaces")
    course = relationship("Course", back_populates="study_spaces")
    materials = relationship("Material", back_populates="study_space", cascade="all, delete-orphan")


class MaterialStatus(str, enum.Enum):
    uploaded = "uploaded"
    processing = "processing"
    processed = "processed"
    failed = "failed"


class MaterialType(str, enum.Enum):
    document = "document"
    recording = "recording"


class Material(Base):
    __tablename__ = "materials"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=False)
    linked_material_id = Column(UUID(as_uuid=False), ForeignKey("materials.id"), nullable=True)

    filename = Column(String(300), nullable=False)
    file_path = Column(String(500), nullable=True)
    content_type = Column(String(100), nullable=True)
    material_type = Column(Enum(MaterialType), default=MaterialType.document)
    status = Column(Enum(MaterialStatus), default=MaterialStatus.uploaded)
    extracted_topics = Column(Text, nullable=True)
    extracted_text = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)

    study_space = relationship("StudySpace", back_populates="materials")
    linked_material = relationship("Material", remote_side=[id])


class ChatThread(Base):
    __tablename__ = "chat_threads"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=True)
    material_id = Column(UUID(as_uuid=False), ForeignKey("materials.id"), nullable=True)

    title = Column(String(200), nullable=False, default="New chat")

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AIInteraction(Base):
    __tablename__ = "ai_interactions"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)
    thread_id = Column(UUID(as_uuid=False), ForeignKey("chat_threads.id"), nullable=True)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=True)
    material_id = Column(UUID(as_uuid=False), ForeignKey("materials.id"), nullable=True)

    role = Column(String(20), nullable=False)
    content = Column(Text, nullable=False)

    created_at = Column(DateTime, default=datetime.utcnow)


class QuizQuestion(Base):
    __tablename__ = "quiz_questions"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=False)

    question_text = Column(Text, nullable=False)
    options = Column(Text, nullable=False)
    correct_index = Column(Integer, nullable=False)
    topic = Column(String(150), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)


class QuizAttempt(Base):
    __tablename__ = "quiz_attempts"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=False)

    score = Column(Integer, nullable=False)
    total = Column(Integer, nullable=False)

    created_at = Column(DateTime, default=datetime.utcnow)


class QuizAttemptAnswer(Base):
    """One graded question within a QuizAttempt - what makes a real,
    per-topic Strengths/Needs Improvement breakdown possible, instead of
    just an aggregate score per attempt."""
    __tablename__ = "quiz_attempt_answers"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    attempt_id = Column(UUID(as_uuid=False), ForeignKey("quiz_attempts.id"), nullable=False)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=False)

    topic = Column(String(150), nullable=True)
    is_correct = Column(Boolean, nullable=False)

    created_at = Column(DateTime, default=datetime.utcnow)


class StudyEvent(Base):
    """
    Lightweight activity log - one row per meaningful interaction (quiz
    attempt, material opened, tutor message sent, narration played, lecture
    recorded). This is what Weeks Active, study streaks, and approximate
    study time are computed from - see app/routers/analytics.py.
    """
    __tablename__ = "study_events"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=True)
    event_type = Column(String(50), nullable=False)

    created_at = Column(DateTime, default=datetime.utcnow)


class MasteryRecord(Base):
    """
    One row per (user, study space, topic). Updated after every quiz submit
    by app/mastery.py. mastery_percent is a weighted blend of past and
    latest performance, so it moves as the student improves or slips.
    """
    __tablename__ = "mastery_records"
    __table_args__ = (
        UniqueConstraint("user_id", "study_space_id", "topic", name="uq_mastery_user_space_topic"),
    )

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=False)
    topic = Column(String(150), nullable=False)

    attempts = Column(Integer, default=0)
    questions_seen = Column(Integer, default=0)
    questions_correct = Column(Integer, default=0)
    mastery_percent = Column(Float, default=0.0)
    last_seen = Column(DateTime, default=datetime.utcnow)


class MaterialChunk(Base):
    """
    A slice of a material's text plus its embedding vector (stored as JSON
    text so no pgvector extension is needed). Powers Course Memory: the AI
    Tutor retrieves only the chunks relevant to a question - see app/rag.py.
    """
    __tablename__ = "material_chunks"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    material_id = Column(UUID(as_uuid=False), ForeignKey("materials.id"), nullable=False, index=True)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=False, index=True)

    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    embedding = Column(Text, nullable=False)  # JSON list of floats

    created_at = Column(DateTime, default=datetime.utcnow)


class MessageFeedback(Base):
    """Like / dislike on a tutor reply. One row per (user, message)."""
    __tablename__ = "message_feedback"
    __table_args__ = (
        UniqueConstraint("user_id", "message_id", name="uq_feedback_user_message"),
    )

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)
    message_id = Column(UUID(as_uuid=False), ForeignKey("ai_interactions.id"), nullable=False, index=True)

    rating = Column(String(10), nullable=False)  # "like" | "dislike"
    reason = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)


class PasswordResetToken(Base):
    """
    One-time password-reset link. Only a SHA-256 hash of the token is stored,
    so a database leak can't be used to reset anyone's password.
    """
    __tablename__ = "password_reset_tokens"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False, index=True)
    token_hash = Column(String(64), unique=True, index=True, nullable=False)

    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class CourseSummary(Base):
    """AI study summary for a whole course, saved so it isn't regenerated on every visit."""
    __tablename__ = "course_summaries"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), unique=True, nullable=False, index=True)

    content = Column(Text, nullable=False)       # JSON: overview, key_points, sections, key_terms
    source_hash = Column(String(64), nullable=False)  # fingerprint of the materials it was built from

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Flashcard(Base):
    __tablename__ = "flashcards"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=False, index=True)

    front = Column(Text, nullable=False)
    back = Column(Text, nullable=False)
    topic = Column(String(150), nullable=True)

    times_known = Column(Integer, default=0)
    times_missed = Column(Integer, default=0)
    last_known = Column(Boolean, nullable=True)
    last_reviewed = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)


class Note(Base):
    """A student's own note for a course - typed by hand or saved from a tutor answer."""
    __tablename__ = "notes"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False)
    study_space_id = Column(UUID(as_uuid=False), ForeignKey("study_spaces.id"), nullable=False, index=True)

    title = Column(String(200), nullable=False)
    content = Column(Text, nullable=False)
    source = Column(String(20), default="manual")        # "manual" | "tutor"
    source_message_id = Column(String(36), nullable=True)  # plain id, deliberately not a foreign key

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class VideoLesson(Base):
    """A 'slides + voice' lesson made from one tutor answer. Saved so reopening it costs nothing.
    message_id is a plain string (no foreign key) so deleting chats or courses never gets blocked by it."""
    __tablename__ = "video_lessons"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False, index=True)
    message_id = Column(String(36), nullable=True, index=True)
    title = Column(String(200), nullable=False)
    content = Column(Text, nullable=False)  # JSON list of scenes
    created_at = Column(DateTime, default=datetime.utcnow)


class VideoClip(Base):
    """One AI-generated video clip (Grok Imagine) for one scene of a VideoLesson.
    The mp4 bytes are stored here because xAI's download links are temporary."""
    __tablename__ = "video_clips"
    __table_args__ = (UniqueConstraint("lesson_id", "scene_index", name="uq_video_clip_scene"),)

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    lesson_id = Column(UUID(as_uuid=False), ForeignKey("video_lessons.id", ondelete="CASCADE"), nullable=False, index=True)
    scene_index = Column(Integer, nullable=False)
    status = Column(String(12), nullable=False, default="pending")  # pending | ready | failed
    request_id = Column(String(64), nullable=True)
    error = Column(String(300), nullable=True)
    data = Column(LargeBinary, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Meeting(Base):
    """A live audio study meeting. Joined with a short code; capped at max_participants."""
    __tablename__ = "meetings"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    code = Column(String(8), unique=True, nullable=False, index=True)
    host_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False, index=True)
    title = Column(String(120), nullable=False)
    study_space_id = Column(String(36), nullable=True)  # plain string: never blocks deleting a course
    max_participants = Column(Integer, nullable=False, default=8)
    status = Column(String(12), nullable=False, default="active")  # active | ended
    created_at = Column(DateTime, default=datetime.utcnow)
    ended_at = Column(DateTime, nullable=True)


class MeetingParticipant(Base):
    __tablename__ = "meeting_participants"
    __table_args__ = (UniqueConstraint("meeting_id", "user_id", name="uq_meeting_user"),)

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    meeting_id = Column(UUID(as_uuid=False), ForeignKey("meetings.id"), nullable=False, index=True)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False, index=True)
    joined_at = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)   # refreshed by the app every ~20 seconds
    left_at = Column(DateTime, nullable=True)


class Deadline(Base):
    """An assignment, test or exam with a due date. study_space_id is a plain string (no foreign key),
    so deleting a course keeps the deadline and just unlinks it."""
    __tablename__ = "deadlines"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=False, index=True)
    study_space_id = Column(String(36), nullable=True, index=True)
    title = Column(String(200), nullable=False)
    kind = Column(String(20), nullable=False, default="assignment")  # assignment | test | exam | other
    due_date = Column(Date, nullable=False, index=True)
    due_time = Column(String(5), nullable=True)                     # "HH:MM", local time, optional
    notes = Column(Text, nullable=True)
    done = Column(Boolean, nullable=False, default=False)
    done_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class MaterialChapterSummary(Base):
    """Chapter-by-chapter summary of one long material. Plain-string ids (no foreign keys)
    so deleting a material or course is never blocked by it."""
    __tablename__ = "material_chapter_summaries"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    material_id = Column(String(36), unique=True, nullable=False, index=True)
    study_space_id = Column(String(36), nullable=False, index=True)
    content = Column(Text, nullable=False)     # JSON list of {title, summary, key_points}
    source_len = Column(Integer, nullable=False)  # length of the text it was made from, to spot changes
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class UserPrefs(Base):
    """Per-user settings kept in their own table (plain-string user id, no foreign key)
    so it is created automatically and never blocks deleting an account."""
    __tablename__ = "user_prefs"

    user_id = Column(String(36), primary_key=True)
    email_reminders = Column(Boolean, nullable=False, default=True)
    terms_version = Column(String(20), nullable=True)
    terms_accepted_at = Column(DateTime, nullable=True)
    last_reminder_on = Column(Date, nullable=True)


class Subscription(Base):
    """One row per student: which plan they are on and when it ends."""
    __tablename__ = "subscriptions"

    user_id = Column(String(36), primary_key=True)
    plan = Column(String(20), nullable=False, default="trial")   # trial | basic | standard | full
    starts_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)


class Payment(Base):
    __tablename__ = "payments"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(String(36), nullable=False, index=True)
    plan = Column(String(20), nullable=False)
    amount = Column(Integer, nullable=False)                     # whole US dollars
    currency = Column(String(8), nullable=False, default="USD")
    kind = Column(String(12), nullable=False, default="semester")   # semester | course | credits
    ref = Column(String(40), nullable=True)                         # course id, or credit pack id
    tx_ref = Column(String(80), unique=True, nullable=False, index=True)
    provider_txn_id = Column(String(40), nullable=True)
    status = Column(String(12), nullable=False, default="pending")  # pending | paid | failed
    created_at = Column(DateTime, default=datetime.utcnow)
    paid_at = Column(DateTime, nullable=True)


class UsageEvent(Base):
    """Seconds of 'use' charged to a student (see entitlements.COST)."""
    __tablename__ = "usage_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(36), nullable=False, index=True)
    seconds = Column(Integer, nullable=False)
    paid = Column(Boolean, nullable=False, default=False)   # True = taken from purchased top-up credits
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class CreditGrant(Base):
    """Top-up credits bought by a learner (1 credit = 60 seconds of use). They do not expire."""
    __tablename__ = "credit_grants"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(36), nullable=False, index=True)
    credits = Column(Integer, nullable=False)
    payment_id = Column(String(36), unique=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class MeetingMessage(Base):
    """A chat message sent during a study meeting. Plain-string ids (no foreign keys)."""
    __tablename__ = "meeting_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    meeting_id = Column(String(36), nullable=False, index=True)
    user_id = Column(String(36), nullable=False)
    name = Column(String(150), nullable=False)
    text = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class ExpiryNotice(Base):
    """Remembers that we already emailed this student about this plan ending, so it is sent once."""
    __tablename__ = "expiry_notices"

    user_id = Column(String(36), primary_key=True)
    expires_at = Column(DateTime, primary_key=True)
    sent_at = Column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------------------
# SkillPath. New tables only (plain-string ids, no foreign keys), so create_all
# builds them on startup and deleting a user or course is never blocked.
# ---------------------------------------------------------------------------

class SkillCourse(Base):
    """A shared SkillPath course. One course per (skill, level), reused by every learner."""
    __tablename__ = "sp_courses"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    key = Column(String(220), unique=True, nullable=False, index=True)  # normalised "skill|level"
    skill = Column(String(120), nullable=False)
    category = Column(String(40), nullable=False, default="Technology")
    level = Column(String(20), nullable=False, default="beginner")
    title = Column(String(200), nullable=False)
    summary = Column(Text, nullable=True)
    outcomes = Column(Text, nullable=True)        # JSON list[str]
    prerequisites = Column(Text, nullable=True)   # JSON list[str]
    modules = Column(Text, nullable=True)         # JSON list[{title, summary}]
    sources = Column(Text, nullable=True)         # JSON list[{title, url}]
    researched = Column(Boolean, nullable=False, default=False)  # True if web sources were found
    duration_hours = Column(Integer, nullable=False, default=8)
    version = Column(Integer, nullable=False, default=1)
    created_by = Column(String(36), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class SkillLesson(Base):
    __tablename__ = "sp_lessons"
    __table_args__ = (UniqueConstraint("course_id", "module_index", "lesson_index", name="uq_sp_lesson_pos"),)

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    course_id = Column(String(36), nullable=False, index=True)
    module_index = Column(Integer, nullable=False)
    lesson_index = Column(Integer, nullable=False)
    title = Column(String(200), nullable=False)
    objective = Column(Text, nullable=True)
    content = Column(Text, nullable=True)         # JSON {scenes, practice, check, takeaway}; null until first opened
    generated_at = Column(DateTime, nullable=True)


class SkillEnrollment(Base):
    __tablename__ = "sp_enrollments"
    __table_args__ = (UniqueConstraint("user_id", "course_id", name="uq_sp_enroll"),)

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(String(36), nullable=False, index=True)
    course_id = Column(String(36), nullable=False, index=True)
    pace_days = Column(Integer, nullable=False, default=30)
    started_at = Column(DateTime, default=datetime.utcnow)
    last_lesson_id = Column(String(36), nullable=True)


class SkillProgress(Base):
    __tablename__ = "sp_progress"
    __table_args__ = (UniqueConstraint("user_id", "lesson_id", name="uq_sp_progress"),)

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(String(36), nullable=False, index=True)
    course_id = Column(String(36), nullable=False, index=True)
    lesson_id = Column(String(36), nullable=False)
    check_score = Column(Integer, nullable=True)   # correct answers on the knowledge check
    check_total = Column(Integer, nullable=True)
    completed_at = Column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------------------
# SkillProof. New tables only (plain-string ids, no foreign keys).
# ---------------------------------------------------------------------------

class ProofAssessment(Base):
    """One individual skill assessment attempt (a retake is a new row)."""
    __tablename__ = "sp_assessments"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    user_id = Column(String(36), nullable=False, index=True)
    skill = Column(String(120), nullable=False)
    level = Column(String(20), nullable=False, default="beginner")
    course_id = Column(String(36), nullable=True)          # optional SkillPath course it follows
    cert_claim = Column(String(200), nullable=True)        # certificate the person says they hold (not verified)
    status = Column(String(20), nullable=False, default="in_progress")  # in_progress | evaluated
    rubric_version = Column(String(20), nullable=False, default="1.0")
    plan = Column(Text, nullable=True)                     # JSON: competencies + items (with answer keys)
    answers = Column(Text, nullable=True)                  # JSON of what the person submitted
    report = Column(Text, nullable=True)                   # JSON report
    overall = Column(Integer, nullable=True)               # 0-100
    outcome = Column(String(20), nullable=True)            # meets | developing | not_yet | review
    appeal_note = Column(Text, nullable=True)
    appealed_at = Column(DateTime, nullable=True)
    org_invite_id = Column(String(36), nullable=True, index=True)   # set when taken for an employer
    created_at = Column(DateTime, default=datetime.utcnow)
    submitted_at = Column(DateTime, nullable=True)


class ProofCredential(Base):
    """An IMOWE competency certificate. Separate from any original qualification."""
    __tablename__ = "sp_credentials"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    code = Column(String(24), unique=True, nullable=False, index=True)   # public credential ID
    assessment_id = Column(String(36), unique=True, nullable=False)
    user_id = Column(String(36), nullable=False, index=True)
    holder_name = Column(String(150), nullable=False)
    skill = Column(String(120), nullable=False)
    level = Column(String(20), nullable=False)
    rubric_version = Column(String(20), nullable=False)
    competencies = Column(Text, nullable=True)             # JSON list[str] demonstrated
    status = Column(String(12), nullable=False, default="active")  # active | revoked
    issued_at = Column(DateTime, default=datetime.utcnow)
    revoked_at = Column(DateTime, nullable=True)


# ---------------------------------------------------------------------------
# Employer workspace. New tables only (plain-string ids, no foreign keys).
# ---------------------------------------------------------------------------

class Organisation(Base):
    __tablename__ = "orgs"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    owner_id = Column(String(36), unique=True, nullable=False, index=True)   # one workspace per person for now
    name = Column(String(150), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class OrgAssessment(Base):
    """A job-related assessment. Every applicant gets the SAME questions and rubric."""
    __tablename__ = "org_assessments"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    org_id = Column(String(36), nullable=False, index=True)
    title = Column(String(150), nullable=False)             # the role, e.g. "Graphic Designer"
    skill = Column(String(120), nullable=False)
    level = Column(String(20), nullable=False, default="beginner")
    context = Column(Text, nullable=True)                   # job description / criteria the employer gave
    plan = Column(Text, nullable=False)                     # JSON, same shape as ProofAssessment.plan
    status = Column(String(10), nullable=False, default="open")   # open | closed
    rubric_version = Column(String(20), nullable=False, default="1.0")
    created_at = Column(DateTime, default=datetime.utcnow)


class OrgInvite(Base):
    __tablename__ = "org_invites"
    __table_args__ = (UniqueConstraint("assessment_id", "email", name="uq_org_invite_email"),)

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    assessment_id = Column(String(36), nullable=False, index=True)
    token = Column(String(40), unique=True, nullable=False, index=True)
    email = Column(String(255), nullable=True)
    name = Column(String(150), nullable=True)               # name the employer typed
    user_id = Column(String(36), nullable=True, index=True) # set when the applicant starts
    proof_id = Column(String(36), nullable=True)            # the applicant's ProofAssessment
    status = Column(String(12), nullable=False, default="invited")   # invited | started | submitted
    shared = Column(Boolean, nullable=False, default=False)         # applicant agreed to share the report
    shared_at = Column(DateTime, nullable=True)
    decision = Column(String(12), nullable=True)            # shortlisted | hold | declined (employer's own marker)
    notes = Column(Text, nullable=True)                     # reviewer notes, never shown to the applicant
    emailed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    started_at = Column(DateTime, nullable=True)
    submitted_at = Column(DateTime, nullable=True)
