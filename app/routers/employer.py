"""
app/routers/employer.py - Employer workspace: assess many applicants against the same rubric.

How it works
  * A person creates a workspace (organisation), then a job assessment for a role. The questions and
    rubric are written once, so EVERY applicant gets the same assessment.
  * The employer pastes applicant emails. Each applicant gets their own private invitation link.
  * An applicant signs in, takes the assessment alone, and gets their own report first.
  * The applicant chooses whether to SHARE the report with the employer, and can stop sharing later.
    Until they share, the employer sees only a status (invited, started, completed).
  * The employer reviews shared evidence, compares candidates, and marks shortlist / hold / declined
    with private notes. IMOWE results are evidence to use alongside interviews, portfolios and
    references. They are not a hiring decision.
  * The employer's plan pays for the AI work, not the applicant.

Employer (needs login, owner only)
  GET  /employer/org                      POST /employer/org {name}
  GET  /employer/assessments              POST /employer/assessments {title, skill, level, context}
  GET  /employer/assessments/{id}
  POST /employer/assessments/{id}/status  {status: open|closed}
  POST /employer/assessments/{id}/invites {candidates, send_email}
  GET  /employer/assessments/{id}/candidates/{iid}
  POST /employer/assessments/{id}/candidates/{iid}/decision {decision, notes}
Applicant (needs login)
  GET  /employer/invites/{token}          POST /employer/invites/{token}/start
  POST /employer/invites/{token}/share    {share: bool}
"""
import json
import logging
import re
import secrets
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import email_service, entitlements, models, skillproof_ai
from app.database import get_db
from app.deps import get_current_user
from app.ratelimit import org_create_limit, org_invite_limit, org_candidate_limit
from app.routers import skillproof as sp_router

logger = logging.getLogger("imowe.employer")

router = APIRouter(prefix="/employer", tags=["employer"])

LEVELS = ("beginner", "intermediate", "advanced")
MAX_INVITES_PER_ASSESSMENT = 300
MAX_NEW_INVITES_PER_BATCH = 100
MAX_EMAILS_PER_DAY = 100
DECISIONS = ("shortlisted", "hold", "declined")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-']+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


# ------------------------------------------------------------------ helpers

def _json(value, default):
    try:
        return json.loads(value) if value else default
    except Exception:
        return default


def _my_org(db: Session, user_id: str) -> models.Organisation | None:
    return db.query(models.Organisation).filter(models.Organisation.owner_id == user_id).first()


def _need_org(db: Session, user_id: str) -> models.Organisation:
    org = _my_org(db, user_id)
    if not org:
        raise HTTPException(status_code=400, detail="Create your employer workspace first.")
    return org


def _my_job(db: Session, org: models.Organisation, job_id: str) -> models.OrgAssessment:
    job = (db.query(models.OrgAssessment)
           .filter(models.OrgAssessment.id == job_id, models.OrgAssessment.org_id == org.id).first())
    if not job:
        raise HTTPException(status_code=404, detail="Assessment not found.")
    return job


def parse_candidates(text: str) -> tuple[list[dict], list[str]]:
    """Accepts one applicant per line: `email`, `Name <email>`, `Name, email` or `email, Name`.
    Returns (unique valid candidates, lines that could not be understood)."""
    good, bad, seen = [], [], set()
    for raw in re.split(r"[\n;]+", text or ""):
        line = raw.strip()
        if not line:
            continue
        email, name = None, ""
        m = re.search(r"<([^>]+)>", line)
        if m:
            email, name = m.group(1).strip(), line[:m.start()].strip(" \",")
        else:
            parts = [p.strip(" \"") for p in line.split(",")]
            for p in parts:
                if EMAIL_RE.match(p):
                    email = p
                    break
            if email:
                name = " ".join(p for p in parts if p != email)
            elif EMAIL_RE.match(line):
                email = line
        if not email or not EMAIL_RE.match(email):
            bad.append(line[:80])
            continue
        key = email.lower()
        if key in seen:
            continue
        seen.add(key)
        good.append({"email": key[:255], "name": name[:150]})
    return good, bad


def _counts(invites: list[models.OrgInvite], proofs: dict[str, models.ProofAssessment]) -> dict:
    c = {"invited": len(invites), "not_started": 0, "in_progress": 0, "completed": 0, "shared": 0,
         "shortlisted": 0, "meets": 0, "developing": 0, "not_yet": 0, "review": 0, "appeals": 0}
    for inv in invites:
        if inv.status == "invited":
            c["not_started"] += 1
        elif inv.status == "started":
            c["in_progress"] += 1
        else:
            c["completed"] += 1
        if inv.decision == "shortlisted":
            c["shortlisted"] += 1
        if inv.shared and inv.status == "submitted":
            c["shared"] += 1
            pa = proofs.get(inv.proof_id or "")
            if pa and pa.outcome in c:
                c[pa.outcome] += 1
        pa = proofs.get(inv.proof_id or "")
        if pa and pa.appealed_at:
            c["appeals"] += 1
    return c


def _proofs_for(db: Session, invites: list[models.OrgInvite]) -> dict[str, models.ProofAssessment]:
    ids = [i.proof_id for i in invites if i.proof_id]
    if not ids:
        return {}
    return {p.id: p for p in db.query(models.ProofAssessment).filter(models.ProofAssessment.id.in_(ids)).all()}


def _invite_link_path(token: str) -> str:
    return f"?invite={token}"


def _job_card(job: models.OrgAssessment, counts: dict) -> dict:
    return {"id": job.id, "title": job.title, "skill": job.skill, "level": job.level, "status": job.status,
            "created_at": job.created_at, "counts": counts}


# ------------------------------------------------------------------ workspace

@router.get("/org")
def get_org(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    org = _my_org(db, current_user.id)
    return {"org": {"id": org.id, "name": org.name} if org else None}


class OrgIn(BaseModel):
    name: str = Field(min_length=2, max_length=150)


@router.post("/org")
def create_org(payload: OrgIn, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if _my_org(db, current_user.id):
        raise HTTPException(status_code=409, detail="You already have an employer workspace.")
    name = re.sub(r"\s+", " ", payload.name).strip()[:150]
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Enter your organisation's name.")
    org = models.Organisation(owner_id=current_user.id, name=name)
    db.add(org)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="You already have an employer workspace.")
    return {"org": {"id": org.id, "name": org.name}}


@router.get("/assessments")
def list_jobs(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    org = _my_org(db, current_user.id)
    if not org:
        return []
    jobs = (db.query(models.OrgAssessment).filter(models.OrgAssessment.org_id == org.id)
            .order_by(models.OrgAssessment.created_at.desc()).all())
    out = []
    for job in jobs:
        invites = db.query(models.OrgInvite).filter(models.OrgInvite.assessment_id == job.id).all()
        out.append(_job_card(job, _counts(invites, _proofs_for(db, invites))))
    return out


class JobIn(BaseModel):
    title: str = Field(min_length=2, max_length=150)
    skill: str = Field(min_length=2, max_length=80)
    level: str = "beginner"
    context: str = Field(default="", max_length=1500)


@router.post("/assessments", dependencies=[Depends(org_create_limit)])
def create_job(payload: JobIn, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    org = _need_org(db, current_user.id)
    level = payload.level if payload.level in LEVELS else "beginner"
    title = re.sub(r"\s+", " ", payload.title).strip()[:150]
    skill = re.sub(r"\s+", " ", payload.skill).strip()[:80]
    if not skillproof_ai.is_configured():
        raise HTTPException(status_code=503, detail="Assessments aren't available right now.")
    entitlements.ensure_allowed(db, current_user.id)
    plan = skillproof_ai.build_plan(skill, level, [], job=title, job_context=(payload.context or "").strip())
    if not plan:
        raise HTTPException(status_code=502, detail="Couldn't prepare the assessment this time. Please try again.")
    if plan["risk"] != "low":
        raise HTTPException(status_code=422, detail=(
            "This role needs hands-on demonstration with a qualified assessor, so a written assessment "
            "can't judge it fairly. Try a digital or knowledge-based skill for now."))
    job = models.OrgAssessment(org_id=org.id, title=title, skill=skill, level=level,
                               context=(payload.context or "").strip() or None, plan=json.dumps(plan),
                               rubric_version=sp_router.RUBRIC_VERSION)
    db.add(job)
    db.commit()
    db.refresh(job)
    entitlements.add_usage(db, current_user.id, entitlements.COST["org_assessment"])
    return _job_detail(db, job)


# ------------------------------------------------------------------ dashboard

def _candidate_row(inv: models.OrgInvite, pa: models.ProofAssessment | None, base_url: str = "") -> dict:
    visible = bool(inv.shared and pa and pa.status == "evaluated")
    layers = None
    if visible:
        layers = _json(pa.report, {}).get("layers")
    return {
        "id": inv.id, "email": inv.email, "name": inv.name or "", "status": inv.status,
        "token": inv.token, "link_path": _invite_link_path(inv.token),
        "shared": bool(inv.shared), "decision": inv.decision, "has_notes": bool(inv.notes),
        "submitted_at": inv.submitted_at, "emailed": bool(inv.emailed_at),
        # Only after the applicant agrees to share:
        "overall": pa.overall if visible else None, "outcome": pa.outcome if visible else None,
        "layers": layers, "appealed": bool(pa and pa.appealed_at),
    }


def _job_detail(db: Session, job: models.OrgAssessment) -> dict:
    invites = (db.query(models.OrgInvite).filter(models.OrgInvite.assessment_id == job.id)
               .order_by(models.OrgInvite.created_at).all())
    proofs = _proofs_for(db, invites)
    plan = _json(job.plan, {})
    return {
        **_job_card(job, _counts(invites, proofs)),
        "context": job.context or "", "rubric_version": job.rubric_version,
        "competencies": [c["name"] for c in plan.get("competencies", [])],
        "practical_brief": plan.get("practical", {}).get("brief", ""),
        "rubric": plan.get("practical", {}).get("rubric", []),
        "candidates": [_candidate_row(i, proofs.get(i.proof_id or "")) for i in invites],
    }


@router.get("/assessments/{job_id}")
def job_detail(job_id: str, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    org = _need_org(db, current_user.id)
    return _job_detail(db, _my_job(db, org, job_id))


class StatusIn(BaseModel):
    status: str


@router.post("/assessments/{job_id}/status")
def set_status(job_id: str, payload: StatusIn, db: Session = Depends(get_db),
               current_user: models.User = Depends(get_current_user)):
    org = _need_org(db, current_user.id)
    job = _my_job(db, org, job_id)
    if payload.status not in ("open", "closed"):
        raise HTTPException(status_code=400, detail="Status must be open or closed.")
    job.status = payload.status
    db.commit()
    return _job_detail(db, job)


# ------------------------------------------------------------------ invitations

class InviteIn(BaseModel):
    candidates: str = Field(max_length=30000)
    send_email: bool = False


def _send_invites(items: list[dict], org_name: str, role: str, base_link: str) -> None:
    """Runs in the background so a long list never makes the employer wait."""
    from app.database import SessionLocal  # local import: fresh session for the background task
    db = SessionLocal()
    try:
        for it in items:
            link = f"{base_link}{_invite_link_path(it['token'])}"
            who = it["name"] or "there"
            subject = f"{org_name} invited you to a skills assessment"
            org_h, role_h, who_h = _esc(org_name), _esc(role), _esc(who)
            text = (f"Hi {who},\n\n{org_name} has invited you to complete a short written skills assessment for the "
                    f"role: {role}.\n\nStart here: {link}\n\nYou will sign in to IMOWE, take the assessment on your own, "
                    "and see your report first. You choose whether to share it with the employer.\n\n"
                    "If you weren't expecting this, you can ignore this email.")
            html = (f"<p>Hi {who_h},</p><p><b>{org_h}</b> has invited you to complete a short written skills assessment "
                    f"for the role: <b>{role_h}</b>.</p><p><a href=\"{_esc(link)}\">Start the assessment</a></p>"
                    "<p>You will sign in to IMOWE, take the assessment on your own, and see your report first. "
                    "You choose whether to share it with the employer.</p>"
                    "<p style=\"color:#667085\">If you weren't expecting this, you can ignore this email.</p>")
            ok = email_service.send_email(it["email"], subject, html, text)
            if ok:
                inv = db.query(models.OrgInvite).filter(models.OrgInvite.id == it["id"]).first()
                if inv:
                    inv.emailed_at = datetime.utcnow()
                    db.commit()
    except Exception:
        logger.exception("Sending employer invitations failed")
    finally:
        db.close()


def _esc(t: str) -> str:
    return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


@router.post("/assessments/{job_id}/invites", dependencies=[Depends(org_invite_limit)])
def add_invites(job_id: str, payload: InviteIn, background: BackgroundTasks, base_link: str = "",
                db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    org = _need_org(db, current_user.id)
    job = _my_job(db, org, job_id)
    if job.status != "open":
        raise HTTPException(status_code=400, detail="This assessment is closed. Reopen it to invite more applicants.")
    wanted, bad = parse_candidates(payload.candidates)
    if not wanted:
        raise HTTPException(status_code=400, detail="No valid email addresses found. Put one applicant on each line.")
    if len(wanted) > MAX_NEW_INVITES_PER_BATCH:
        raise HTTPException(status_code=400, detail=f"Add up to {MAX_NEW_INVITES_PER_BATCH} applicants at a time.")

    existing = {e[0].lower() for e in db.query(models.OrgInvite.email)
                .filter(models.OrgInvite.assessment_id == job.id, models.OrgInvite.email.isnot(None)).all()}
    total = db.query(func.count(models.OrgInvite.id)).filter(models.OrgInvite.assessment_id == job.id).scalar() or 0
    fresh = [c for c in wanted if c["email"] not in existing]
    if total + len(fresh) > MAX_INVITES_PER_ASSESSMENT:
        raise HTTPException(status_code=400, detail=f"One assessment can have up to {MAX_INVITES_PER_ASSESSMENT} applicants for now.")

    created = []
    for c in fresh:
        inv = models.OrgInvite(assessment_id=job.id, token=secrets.token_urlsafe(16), email=c["email"], name=c["name"] or None)
        db.add(inv)
        created.append(inv)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Some of these applicants were just added. Refresh and try again.")

    emailing = False
    if payload.send_email and created:
        sent_today = (db.query(func.count(models.OrgInvite.id))
                      .join(models.OrgAssessment, models.OrgAssessment.id == models.OrgInvite.assessment_id)
                      .filter(models.OrgAssessment.org_id == org.id,
                              models.OrgInvite.emailed_at >= datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0))
                      .scalar() or 0)
        room = max(0, MAX_EMAILS_PER_DAY - sent_today)
        batch = created[:room]
        if batch:
            emailing = True
            base = (base_link or "").strip()
            if not re.match(r"^https?://[^\s]+$", base):
                raise HTTPException(status_code=400, detail="Couldn't work out the app address for the email links. The applicants were added. Copy their links instead.")
            background.add_task(_send_invites,
                                [{"id": i.id, "token": i.token, "email": i.email, "name": i.name or ""} for i in batch],
                                org.name, job.title, base)
    return {"added": len(created), "already_invited": len(wanted) - len(fresh), "skipped_lines": bad[:10],
            "emailing": emailing, "email_limit_reached": bool(payload.send_email and created and not emailing),
            "assessment": _job_detail(db, job)}


# ------------------------------------------------------------------ reviewing

def _my_invite(db: Session, job: models.OrgAssessment, iid: str) -> models.OrgInvite:
    inv = (db.query(models.OrgInvite)
           .filter(models.OrgInvite.id == iid, models.OrgInvite.assessment_id == job.id).first())
    if not inv:
        raise HTTPException(status_code=404, detail="Applicant not found.")
    return inv


@router.get("/assessments/{job_id}/candidates/{iid}")
def candidate_detail(job_id: str, iid: str, db: Session = Depends(get_db),
                     current_user: models.User = Depends(get_current_user)):
    org = _need_org(db, current_user.id)
    job = _my_job(db, org, job_id)
    inv = _my_invite(db, job, iid)
    pa = db.query(models.ProofAssessment).filter(models.ProofAssessment.id == inv.proof_id).first() if inv.proof_id else None
    row = _candidate_row(inv, pa)
    row["notes"] = inv.notes or ""
    row["role"] = job.title
    row["report"] = None
    row["message"] = None
    if inv.status != "submitted":
        row["message"] = "This applicant hasn't finished the assessment yet."
    elif not inv.shared:
        row["message"] = "This applicant has completed the assessment but hasn't chosen to share their report with you."
    elif pa and pa.status == "evaluated":
        row["report"] = _json(pa.report, None)
        row["rubric_version"] = pa.rubric_version
        row["appeal_note"] = pa.appeal_note
        row["use_note"] = ("Use this alongside interviews, portfolios and references. It is evidence from a short "
                           "written assessment, not a hiring decision.")
    return row


class DecisionIn(BaseModel):
    decision: str | None = None
    notes: str = Field(default="", max_length=2000)


@router.post("/assessments/{job_id}/candidates/{iid}/decision", dependencies=[Depends(org_candidate_limit)])
def set_decision(job_id: str, iid: str, payload: DecisionIn, db: Session = Depends(get_db),
                 current_user: models.User = Depends(get_current_user)):
    org = _need_org(db, current_user.id)
    job = _my_job(db, org, job_id)
    inv = _my_invite(db, job, iid)
    if payload.decision not in (None, "") and payload.decision not in DECISIONS:
        raise HTTPException(status_code=400, detail="Choose shortlisted, hold or declined.")
    inv.decision = payload.decision or None
    inv.notes = payload.notes.strip() or None
    db.commit()
    return {"id": inv.id, "decision": inv.decision, "notes": inv.notes or ""}


# ------------------------------------------------------------------ applicant side

def _invite_or_404(db: Session, token: str) -> tuple[models.OrgInvite, models.OrgAssessment, models.Organisation]:
    inv = db.query(models.OrgInvite).filter(models.OrgInvite.token == (token or "").strip()[:40]).first()
    job = db.query(models.OrgAssessment).filter(models.OrgAssessment.id == inv.assessment_id).first() if inv else None
    org = db.query(models.Organisation).filter(models.Organisation.id == job.org_id).first() if job else None
    if not (inv and job and org):
        raise HTTPException(status_code=404, detail="This invitation link isn't valid.")
    return inv, job, org


def _check_applicant(inv: models.OrgInvite, user: models.User) -> None:
    if inv.user_id and inv.user_id != user.id:
        raise HTTPException(status_code=403, detail="This invitation has already been used by another account.")
    if inv.email and (user.email or "").strip().lower() != inv.email.strip().lower() and not inv.user_id:
        raise HTTPException(status_code=403, detail=f"This invitation was sent to a different email address. Sign in with the email it was sent to.")


def _applicant_view(inv, job, org, pa) -> dict:
    return {
        "org_name": org.name, "role": job.title, "skill": job.skill, "level": job.level,
        "status": inv.status, "job_status": job.status, "shared": bool(inv.shared),
        "assessment_id": pa.id if pa else None,
        "competencies": [c["name"] for c in _json(job.plan, {}).get("competencies", [])],
        "privacy": (f"{org.name} will only see your name, answers and report if you choose to share them after you finish. "
                    "You can stop sharing at any time. Your results are not a hiring decision."),
    }


@router.get("/invites/{token}", dependencies=[Depends(org_candidate_limit)])
def invite_info(token: str, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    inv, job, org = _invite_or_404(db, token)
    _check_applicant(inv, current_user)
    pa = db.query(models.ProofAssessment).filter(models.ProofAssessment.id == inv.proof_id).first() if inv.proof_id else None
    return _applicant_view(inv, job, org, pa)


@router.post("/invites/{token}/start", dependencies=[Depends(org_candidate_limit)])
def invite_start(token: str, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    inv, job, org = _invite_or_404(db, token)
    _check_applicant(inv, current_user)
    if inv.proof_id:
        pa = db.query(models.ProofAssessment).filter(models.ProofAssessment.id == inv.proof_id).first()
        if pa:
            return sp_router._detail(db, pa)
    if job.status != "open":
        raise HTTPException(status_code=400, detail="This assessment is no longer open.")
    pa = models.ProofAssessment(user_id=current_user.id, skill=job.skill, level=job.level, rubric_version=job.rubric_version,
                                plan=job.plan, org_invite_id=inv.id)
    db.add(pa)
    db.flush()
    inv.user_id, inv.proof_id, inv.status, inv.started_at = current_user.id, pa.id, "started", datetime.utcnow()
    if not inv.name:
        inv.name = (current_user.full_name or "")[:150] or None
    db.commit()
    db.refresh(pa)
    return sp_router._detail(db, pa)


class ShareIn(BaseModel):
    share: bool


@router.post("/invites/{token}/share", dependencies=[Depends(org_candidate_limit)])
def invite_share(token: str, payload: ShareIn, db: Session = Depends(get_db),
                 current_user: models.User = Depends(get_current_user)):
    inv, job, org = _invite_or_404(db, token)
    if inv.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="This isn't your invitation.")
    if payload.share and inv.status != "submitted":
        raise HTTPException(status_code=400, detail="Finish the assessment before sharing your report.")
    inv.shared = bool(payload.share)
    inv.shared_at = datetime.utcnow() if payload.share else None
    db.commit()
    pa = db.query(models.ProofAssessment).filter(models.ProofAssessment.id == inv.proof_id).first() if inv.proof_id else None
    return _applicant_view(inv, job, org, pa)
