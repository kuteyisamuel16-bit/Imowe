from datetime import datetime, date
from typing import Optional, Literal
from pydantic import BaseModel, EmailStr, ConfigDict


class SignUpRequest(BaseModel):
    full_name: str
    email: EmailStr
    password: str
    accept_terms: bool = False


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class GoogleLoginRequest(BaseModel):
    credential: str
    accept_terms: bool = False


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


class MessageResponse(BaseModel):
    message: str


class AcademicProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    institution: Optional[str] = None
    programme: Optional[str] = None
    level: int
    xp: int
    avatar_url: Optional[str] = None


class AcademicProfileUpdate(BaseModel):
    institution: Optional[str] = None
    programme: Optional[str] = None
    avatar_url: Optional[str] = None


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    full_name: str
    email: EmailStr
    created_at: datetime
    academic_profile: Optional[AcademicProfileOut] = None


class CourseCreate(BaseModel):
    title: str
    subtitle: Optional[str] = None
    cover_color: Optional[str] = None
    cover_image_url: Optional[str] = None


class CourseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    subtitle: Optional[str] = None
    cover_image_url: Optional[str] = None


class StudySpaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    status: str
    progress_percent: float
    next_up: Optional[str] = None
    course: CourseOut


class StudySpaceProgressUpdate(BaseModel):
    progress_percent: float
    next_up: Optional[str] = None


class StudySpaceStatusUpdate(BaseModel):
    status: Literal["current", "completed", "archived"]


class MaterialOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    content_type: Optional[str] = None
    material_type: str
    status: str
    extracted_topics: Optional[str] = None  # JSON-encoded list of strings
    extracted_text: Optional[str] = None
    linked_material_id: Optional[str] = None
    created_at: datetime


class RecordingCreate(BaseModel):
    """A lecture recording, transcribed client-side (Web Speech API) and
    sent up as plain text - no audio file involved."""
    filename: str
    transcript: str
    linked_material_id: Optional[str] = None


# ---------- AI Tutor ----------

class ChatThreadOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    created_at: datetime
    updated_at: datetime


class ChatMessageIn(BaseModel):
    message: str
    study_space_id: Optional[str] = None
    material_id: Optional[str] = None
    thread_id: Optional[str] = None


class ChatMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    thread_id: Optional[str] = None
    role: str
    content: str
    created_at: datetime
    feedback: Optional[str] = None  # "like" | "dislike" | None


class FeedbackIn(BaseModel):
    rating: Literal["like", "dislike", "none"]  # "none" clears an existing rating
    reason: Optional[str] = None


class FeedbackOut(BaseModel):
    message_id: str
    rating: Optional[str] = None

# ---------- Quiz ----------

class QuizGenerateRequest(BaseModel):
    num_questions: int = 5


class QuizQuestionOut(BaseModel):
    """Sent before submission - correct_index is deliberately left out."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    question_text: str
    options: list[str]


class QuizAnswerIn(BaseModel):
    question_id: str
    selected_index: int


class QuizSubmitRequest(BaseModel):
    answers: list[QuizAnswerIn]


class QuizReviewItem(BaseModel):
    question_id: str
    question_text: str
    options: list[str]
    correct_index: int
    selected_index: Optional[int] = None
    is_correct: bool


class QuizSubmitResult(BaseModel):
    score: int
    total: int
    review: list[QuizReviewItem]


# ---------- Study tools: summary, flashcards, notes ----------

class SummaryOut(BaseModel):
    summary: Optional[dict] = None   # {overview, key_points, sections, key_terms}
    updated_at: Optional[datetime] = None
    stale: bool = False              # materials changed since this summary was made


class FlashcardGenerateRequest(BaseModel):
    count: int = 12


class FlashcardReviewIn(BaseModel):
    known: bool


class FlashcardOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    front: str
    back: str
    topic: Optional[str] = None
    times_known: int = 0
    times_missed: int = 0
    last_known: Optional[bool] = None


class NoteIn(BaseModel):
    title: Optional[str] = None
    content: str
    source: Literal["manual", "tutor"] = "manual"
    source_message_id: Optional[str] = None


class NoteUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None


class NoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    content: str
    source: str
    source_message_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime


# ---------- Video lessons ----------

class VideoGenerateIn(BaseModel):
    message_id: Optional[str] = None   # the tutor answer to teach (preferred)
    text: Optional[str] = None         # used only when the answer has no saved id
    question: Optional[str] = None


class VideoSceneOut(BaseModel):
    heading: str
    bullets: list[str]
    narration: str


class VideoClipOut(BaseModel):
    scene_index: int
    status: str  # pending | ready | failed


class VideoLessonOut(BaseModel):
    id: str
    title: str
    scenes: list[VideoSceneOut]
    clips: list[VideoClipOut] = []
    created_at: Optional[datetime] = None
    cached: bool = False


# ---------- Study meetings ----------

class MeetingCreateIn(BaseModel):
    title: Optional[str] = None


class MeetingJoinIn(BaseModel):
    code: str


class MeetingPerson(BaseModel):
    user_id: str
    name: str
    is_host: bool = False


class MeetingOut(BaseModel):
    id: str
    code: str
    title: str
    host_name: str
    is_host: bool
    max_participants: int
    status: str


class MeetingJoinOut(BaseModel):
    meeting: MeetingOut
    token: str
    url: str
    identity: str
    participants: list[MeetingPerson]


class MeetingPingOut(BaseModel):
    status: str
    participants: list[MeetingPerson]


# ---------- Deadlines ----------

class DeadlineIn(BaseModel):
    title: str
    kind: str = "assignment"
    due_date: date
    due_time: Optional[str] = None
    notes: Optional[str] = None
    study_space_id: Optional[str] = None


class DeadlineUpdate(BaseModel):
    title: Optional[str] = None
    kind: Optional[str] = None
    due_date: Optional[date] = None
    due_time: Optional[str] = None     # "" clears it
    notes: Optional[str] = None
    study_space_id: Optional[str] = None  # "" unlinks the course
    done: Optional[bool] = None


class DeadlineOut(BaseModel):
    id: str
    title: str
    kind: str
    due_date: date
    due_time: Optional[str] = None
    notes: Optional[str] = None
    study_space_id: Optional[str] = None
    course_title: Optional[str] = None
    done: bool = False


# ---------- Profile ----------

class ProfileUpdateIn(BaseModel):
    full_name: Optional[str] = None
    institution: Optional[str] = None
    programme: Optional[str] = None


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str


# ---------- Chapter summaries ----------

class ChapterOut(BaseModel):
    title: str
    summary: str
    key_points: list[str] = []


class ChaptersOut(BaseModel):
    chapters: list[ChapterOut] = []
    stale: bool = False
    updated_at: Optional[datetime] = None
