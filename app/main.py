from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.database import Base, engine
from app.config import settings
from app.routers import auth, users, courses, study_spaces, materials, ai_tutor, quiz, narration, analytics, study_tools, video_lessons, meetings, deadlines, account, chapters, prefs, reminders, billing, meeting_notes, admin, skillpath, skillproof, employer
from app import migrations_lite

Base.metadata.create_all(bind=engine)
migrations_lite.run(engine)

app = FastAPI(
    title="IMOWE API",
    description="A smarter way to learn. Foundation stage: auth, academic profile, Study Spaces, materials.",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(users.router)
app.include_router(courses.router)
app.include_router(study_spaces.router)
app.include_router(materials.router)
app.include_router(ai_tutor.router)
app.include_router(quiz.router)
app.include_router(narration.router)
app.include_router(analytics.router)
app.include_router(study_tools.router)
app.include_router(video_lessons.router)
app.include_router(meetings.router)
app.include_router(deadlines.router)
app.include_router(account.router)
app.include_router(chapters.router)
app.include_router(prefs.router)
app.include_router(reminders.router)
app.include_router(billing.router)
app.include_router(meeting_notes.router)
app.include_router(admin.router)
app.include_router(skillpath.router)
app.include_router(skillproof.router)
app.include_router(employer.router)


@app.get("/health")
def health_check():
    return {"status": "ok", "service": "imowe-api"}


@app.get("/")
def root():
    return {
        "message": "IMOWE API is running.",
        "docs": "/docs",
        "health": "/health",
    }
