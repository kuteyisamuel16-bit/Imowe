"""
app/routers/skillproof.py - SkillProof: demonstrate a skill, get an evidence-based report, and
(if the standard is met) an IMOWE competency certificate anyone can verify.

Important wording rules (from the product plan):
  * An IMOWE competency certificate is NOT a qualification. It says a person showed specified
    competencies in an IMOWE assessment under a stated rubric. It never claims to confirm any
    certificate issued by someone else.
  * Reports show layers and competencies, not one score, plus limitations. AI judges written
    evidence only. A person can ask for human review (appeal) and retake.

POST /skillproof/assessments                  {skill, level, course_id?, cert_claim?}
GET  /skillproof/assessments                  my attempts
GET  /skillproof/assessments/{id}
POST /skillproof/assessments/{id}/submit      {knowledge:[int], reasoning:[str], practical:str}
POST /skillproof/assessments/{id}/appeal      {reason}
POST /skillproof/assessments/{id}/credential  claim the certificate (explicit opt-in)
GET  /skillproof/credentials                  my certificates
POST /skillproof/credentials/{code}/revoke    withdraw my certificate
GET  /skillproof/verify/{code}                PUBLIC, no login
"""
import json
import logging
import re
import secrets
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import entitlements, models, skillproof_ai
from app.database import get_db
from app.deps import get_current_user
from app.ratelimit import proof_create_limit, proof_submit_limit, proof_verify_limit

logger = logging.getLogger("imowe.skillproof")

router = APIRouter(prefix="/skillproof", tags=["skillproof"])

LEVELS = ("beginner", "intermediate", "advanced")
RUBRIC_VERSION = "1.0"
WEIGHTS = {"knowledge": 0.30, "reasoning": 0.30, "practical": 0.40}
MEETS_OVERALL = 70
MEETS_EACH_LAYER = 50
DEVELOPING_OVERALL = 50
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I

OUTCOME_TEXT = {
    "meets": "Meets the standard",
    "developing": "Developing",
    "not_yet": "Not yet at this level",
    "review": "Needs further review",
}
LIMITS = (
    "This assessment judged written answers only. It did not check who completed it, how long it took, "
    "or whether any help was used. It is evidence of demonstrated understanding, not a guarantee of "
    "performance in a job, and it should be used alongside other information."
)


# ------------------------------------------------------------------ helpers

def _json(value, default):
    try:
        return json.loads(value) if value else default
    except Exception:
        return default


def _clean_skill(skill: str) -> str:
    return re.sub(r"\s+", " ", (skill or "").replace("\n", " ")).strip()[:80]


def _get_mine(db: Session, aid: str, user_id: str) -> models.ProofAssessment:
    a = (
        db.query(models.ProofAssessment)
        .filter(models.ProofAssessment.id == aid, models.ProofAssessment.user_id == user_id)
        .first()
    )
    if not a:
        raise HTTPException(status_code=404, detail="Assessment not found.")
    return a


def _credential_for(db: Session, assessment_id: str):
    return db.query(models.ProofCredential).filter(models.ProofCredential.assessment_id == assessment_id).first()


def _cred_out(c: models.ProofCredential) -> dict:
    return {"code": c.code, "holder_name": c.holder_name, "skill": c.skill, "level": c.level,
            "rubric_version": c.rubric_version, "competencies": _json(c.competencies, []),
            "status": c.status, "issued_at": c.issued_at, "revoked_at": c.revoked_at}


def _summary(a: models.ProofAssessment, cred) -> dict:
    return {"id": a.id, "skill": a.skill, "level": a.level, "status": a.status, "overall": a.overall,
            "outcome": a.outcome, "outcome_text": OUTCOME_TEXT.get(a.outcome or "", ""),
            "created_at": a.created_at, "submitted_at": a.submitted_at, "employer": bool(a.org_invite_id),
            "credential_code": cred.code if cred and cred.status == "active" else None,
            "appealed": bool(a.appealed_at)}


def _org_info(db: Session, a: models.ProofAssessment):
    if not a.org_invite_id:
        return None
    inv = db.query(models.OrgInvite).filter(models.OrgInvite.id == a.org_invite_id).first()
    if not inv:
        return None
    job = db.query(models.OrgAssessment).filter(models.OrgAssessment.id == inv.assessment_id).first()
    org = db.query(models.Organisation).filter(models.Organisation.id == job.org_id).first() if job else None
    return {"invite_token": inv.token, "org_name": org.name if org else "the employer",
            "role": job.title if job else "", "shared": bool(inv.shared)}


def _public_plan(plan: dict) -> dict:
    """The assessment as the candidate sees it: no answer keys, no look-for hints."""
    return {
        "competencies": plan["competencies"],
        "knowledge": [{"question": q["question"], "options": q["options"], "competency": q["competency"]}
                      for q in plan["knowledge"]],
        "reasoning": [{"prompt": r["prompt"], "competency": r["competency"]} for r in plan["reasoning"]],
        "practical": {"brief": plan["practical"]["brief"], "deliverable": plan["practical"]["deliverable"],
                      "competency": plan["practical"]["competency"],
                      "rubric": plan["practical"]["rubric"]},  # rubric is shown up front, as the plan requires
    }


# ------------------------------------------------------------------ scoring (pure functions)

def _pct(points: float, max_points: float) -> int:
    return int(round(100 * points / max_points)) if max_points else 0


def score_assessment(plan: dict, knowledge_answers: list, reasoning_scores: list[int], criteria_scores: list[int],
                     confidence: str) -> dict:
    """All the maths lives here so it is easy to test and explain."""
    k_items = plan["knowledge"]
    k_ok = []
    for i, q in enumerate(k_items):
        sel = knowledge_answers[i] if i < len(knowledge_answers) else None
        k_ok.append(sel == q["correct_index"])
    knowledge_pct = _pct(sum(k_ok), len(k_items))
    reasoning_pct = _pct(sum(reasoning_scores), 4 * len(reasoning_scores))
    practical_pct = _pct(sum(criteria_scores), 4 * len(criteria_scores))
    overall = int(round(WEIGHTS["knowledge"] * knowledge_pct + WEIGHTS["reasoning"] * reasoning_pct
                        + WEIGHTS["practical"] * practical_pct))

    if confidence == "low":
        outcome = "review"
    elif overall >= MEETS_OVERALL and min(knowledge_pct, reasoning_pct, practical_pct) >= MEETS_EACH_LAYER:
        outcome = "meets"
    elif overall >= DEVELOPING_OVERALL:
        outcome = "developing"
    else:
        outcome = "not_yet"

    # per competency: average of the 0..1 results of every item that tests it
    buckets: dict[str, list[float]] = {c["name"]: [] for c in plan["competencies"]}
    for q, ok in zip(k_items, k_ok):
        buckets.setdefault(q["competency"], []).append(1.0 if ok else 0.0)
    for r, sc in zip(plan["reasoning"], reasoning_scores):
        buckets.setdefault(r["competency"], []).append(sc / 4)
    if criteria_scores:
        buckets.setdefault(plan["practical"]["competency"], []).append(sum(criteria_scores) / (4 * len(criteria_scores)))
    competencies = []
    for c in plan["competencies"]:
        vals = buckets.get(c["name"], [])
        if not vals:
            continue
        pct = int(round(100 * sum(vals) / len(vals)))
        competencies.append({"name": c["name"], "percent": pct,
                             "rating": "Strong evidence" if pct >= 75 else ("Some evidence" if pct >= 50 else "Needs development")})
    return {"layers": {"knowledge": knowledge_pct, "reasoning": reasoning_pct, "practical": practical_pct},
            "overall": overall, "outcome": outcome, "competencies": competencies, "knowledge_ok": k_ok}


# ------------------------------------------------------------------ create / read

class CreateIn(BaseModel):
    skill: str = Field(min_length=2, max_length=80)
    level: str = "beginner"
    course_id: str | None = None
    cert_claim: str | None = Field(default=None, max_length=200)


@router.post("/assessments", dependencies=[Depends(proof_create_limit)])
def create_assessment(payload: CreateIn, db: Session = Depends(get_db),
                      current_user: models.User = Depends(get_current_user)):
    skill = _clean_skill(payload.skill)
    level = payload.level if payload.level in LEVELS else "beginner"
    if len(skill) < 2:
        raise HTTPException(status_code=400, detail="Tell us which skill to assess.")
    if not skillproof_ai.is_configured():
        raise HTTPException(status_code=503, detail="Assessments aren't available right now.")

    # one unfinished attempt per skill and level: resume it instead of paying for another
    open_one = (
        db.query(models.ProofAssessment)
        .filter(models.ProofAssessment.user_id == current_user.id, models.ProofAssessment.status == "in_progress",
                models.ProofAssessment.skill.ilike(skill), models.ProofAssessment.level == level,
                models.ProofAssessment.org_invite_id.is_(None))
        .first()
    )
    if open_one:
        return _detail(db, open_one)

    entitlements.ensure_allowed(db, current_user.id)
    outcomes = []
    course_id = None
    if payload.course_id:
        course = db.query(models.SkillCourse).filter(models.SkillCourse.id == payload.course_id).first()
        if course:
            course_id = course.id
            outcomes = _json(course.outcomes, [])
    plan = skillproof_ai.build_plan(skill, level, outcomes)
    if not plan:
        raise HTTPException(status_code=502, detail="Couldn't prepare the assessment this time. Please try again.")
    if plan["risk"] != "low":
        raise HTTPException(status_code=422, detail=(
            "This skill needs hands-on demonstration with a qualified assessor, so a text assessment can't "
            "judge it fairly. Try a digital or knowledge-based skill for now."))
    claim = (payload.cert_claim or "").strip()[:200] or None

    a = models.ProofAssessment(user_id=current_user.id, skill=skill, level=level, course_id=course_id,
                               cert_claim=claim, rubric_version=RUBRIC_VERSION, plan=json.dumps(plan))
    db.add(a)
    db.commit()
    db.refresh(a)
    entitlements.add_usage(db, current_user.id, entitlements.COST["proof_create"])
    return _detail(db, a)


@router.get("/assessments")
def list_assessments(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    rows = (
        db.query(models.ProofAssessment).filter(models.ProofAssessment.user_id == current_user.id)
        .order_by(models.ProofAssessment.created_at.desc()).limit(50).all()
    )
    creds = {c.assessment_id: c for c in db.query(models.ProofCredential)
             .filter(models.ProofCredential.user_id == current_user.id).all()}
    return [_summary(a, creds.get(a.id)) for a in rows]


def _detail(db: Session, a: models.ProofAssessment) -> dict:
    plan = _json(a.plan, {})
    cred = _credential_for(db, a.id)
    out = {**_summary(a, cred), "rubric_version": a.rubric_version, "cert_claim": a.cert_claim,
           "plan": _public_plan(plan) if plan else None, "report": None, "credential": None,
           "org": _org_info(db, a)}
    if a.status == "evaluated":
        out["report"] = _json(a.report, None)
        out["appeal_note"] = a.appeal_note
        out["credential"] = _cred_out(cred) if cred else None
        out["plan"] = None  # no need to resend the questions
    return out


@router.get("/assessments/{aid}")
def get_assessment(aid: str, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return _detail(db, _get_mine(db, aid, current_user.id))


# ------------------------------------------------------------------ submit

class SubmitIn(BaseModel):
    knowledge: list[int] = []
    reasoning: list[str] = []
    practical: str = ""


@router.post("/assessments/{aid}/submit", dependencies=[Depends(proof_submit_limit)])
def submit_assessment(aid: str, payload: SubmitIn, db: Session = Depends(get_db),
                      current_user: models.User = Depends(get_current_user)):
    a = _get_mine(db, aid, current_user.id)
    if a.status != "in_progress":
        raise HTTPException(status_code=409, detail="This assessment was already submitted.")
    plan = _json(a.plan, {})
    if not plan:
        raise HTTPException(status_code=500, detail="This assessment is damaged. Please start a new one.")

    n_r = len(plan["reasoning"])
    reasoning = [(payload.reasoning[i] if i < len(payload.reasoning) else "").strip()[:1500] for i in range(n_r)]
    practical = (payload.practical or "").strip()[:6000]
    knowledge = [x if isinstance(x, int) and 0 <= x <= 3 else -1 for x in payload.knowledge][:len(plan["knowledge"])]

    if not any(x >= 0 for x in knowledge) and not any(reasoning) and not practical:
        raise HTTPException(status_code=400, detail="Answer at least one part before submitting.")
    if not skillproof_ai.is_configured():
        raise HTTPException(status_code=503, detail="Assessments aren't available right now.")
    payer_id = current_user.id  # employer assessments are paid for by the employer, not the applicant
    invite = None
    if a.org_invite_id:
        invite = db.query(models.OrgInvite).filter(models.OrgInvite.id == a.org_invite_id).first()
        job = db.query(models.OrgAssessment).filter(models.OrgAssessment.id == invite.assessment_id).first() if invite else None
        org = db.query(models.Organisation).filter(models.Organisation.id == job.org_id).first() if job else None
        if org:
            payer_id = org.owner_id
    try:
        entitlements.ensure_allowed(db, payer_id)
    except HTTPException:
        if payer_id == current_user.id:
            raise
        raise HTTPException(status_code=503, detail="This employer assessment can't be marked right now. Your answers are saved on this device. Please try again later or contact the employer.")

    # Empty or one-word written answers score zero without asking the model.
    substantive_r = [len(t) >= 20 for t in reasoning]
    substantive_p = len(practical) >= 60
    ai = None
    if any(substantive_r) or substantive_p:
        ai = skillproof_ai.evaluate(
            a.skill, a.level, plan["reasoning"],
            [t if t else "(no answer)" for t in reasoning], plan["practical"],
            practical if practical else "(no answer)")
        if not ai:
            raise HTTPException(status_code=502, detail="Couldn't review your answers this time. Nothing was lost. Please try again.")

    n_c = len(plan["practical"]["rubric"])
    r_scores = [(ai["reasoning"][i]["score"] if ai and substantive_r[i] else 0) for i in range(n_r)]
    c_scores = [(ai["practical"][i]["score"] if ai and substantive_p else 0) for i in range(n_c)]
    confidence = ai["confidence"] if ai else "high"
    res = score_assessment(plan, knowledge, r_scores, c_scores, confidence)

    # build the evidence the candidate (and later a reviewer) can inspect
    k_review = [{"question": q["question"], "options": q["options"], "selected_index": (knowledge[i] if i < len(knowledge) and knowledge[i] >= 0 else None),
                 "correct_index": q["correct_index"], "correct": res["knowledge_ok"][i], "why": q.get("why", ""),
                 "competency": q["competency"]} for i, q in enumerate(plan["knowledge"])]
    r_review = [{"prompt": r["prompt"], "answer": reasoning[i], "score": r_scores[i], "max": 4,
                 "evidence": (ai["reasoning"][i]["evidence"] if ai and substantive_r[i] else ""),
                 "feedback": (ai["reasoning"][i]["feedback"] if ai and substantive_r[i] else "No answer was given for this prompt."),
                 "competency": r["competency"]} for i, r in enumerate(plan["reasoning"])]
    c_review = [{"criterion": c["criterion"], "description": c["description"], "score": c_scores[i], "max": 4,
                 "evidence": (ai["practical"][i]["evidence"] if ai and substantive_p else ""),
                 "feedback": (ai["practical"][i]["feedback"] if ai and substantive_p else "No practical work was submitted.")}
                for i, c in enumerate(plan["practical"]["rubric"])]

    limitations = LIMITS + ((" " + ai["limitations"]) if ai and ai["limitations"] else "")
    if confidence == "low":
        limitations += " The answers were too short or unclear to judge reliably, so this result needs human review."
    report = {
        "layers": res["layers"], "weights": WEIGHTS, "competencies": res["competencies"],
        "knowledge": k_review, "reasoning": r_review,
        "practical": {"brief": plan["practical"]["brief"], "answer": practical, "criteria": c_review},
        "strengths": ai["strengths"] if ai else [], "development": ai["development"] if ai else [],
        "confidence": confidence, "limitations": limitations,
        "standard": {"overall": MEETS_OVERALL, "each_layer": MEETS_EACH_LAYER},
        "conditions": "Untimed written assessment completed in the IMOWE app. Identity not verified. AI-assisted scoring of written answers.",
        "cert_claim": a.cert_claim,
        "cert_claim_note": "You mentioned an existing certificate. IMOWE has not verified it. This report only reflects what you showed here." if a.cert_claim else None,
    }
    a.answers = json.dumps({"knowledge": knowledge, "reasoning": reasoning, "practical": practical})
    a.report = json.dumps(report)
    a.overall, a.outcome = res["overall"], res["outcome"]
    a.status, a.submitted_at = "evaluated", datetime.utcnow()
    db.commit()
    if invite:
        invite.status, invite.submitted_at = "submitted", a.submitted_at
        db.commit()
    if ai:
        entitlements.add_usage(db, payer_id, entitlements.COST["proof_submit"])
    return _detail(db, a)


class AppealIn(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


@router.post("/assessments/{aid}/appeal")
def appeal(aid: str, payload: AppealIn, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    a = _get_mine(db, aid, current_user.id)
    if a.status != "evaluated":
        raise HTTPException(status_code=400, detail="Finish the assessment first.")
    if a.appealed_at:
        raise HTTPException(status_code=409, detail="You've already asked for a review of this result.")
    a.appeal_note = payload.reason.strip()
    a.appealed_at = datetime.utcnow()
    db.commit()
    return _detail(db, a)


# ------------------------------------------------------------------ credentials

def _new_code(db: Session) -> str:
    for _ in range(8):
        code = f"IMW-{datetime.utcnow().year}-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        if not db.query(models.ProofCredential.id).filter(models.ProofCredential.code == code).first():
            return code
    raise HTTPException(status_code=500, detail="Couldn't create a certificate ID. Please try again.")


@router.post("/assessments/{aid}/credential")
def claim_credential(aid: str, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    a = _get_mine(db, aid, current_user.id)
    if a.org_invite_id:
        raise HTTPException(status_code=400, detail="IMOWE certificates are issued for IMOWE skill assessments, not employer assessments.")
    if a.status != "evaluated" or a.outcome != "meets":
        raise HTTPException(status_code=400, detail="A certificate is only issued when the standard is met.")
    existing = _credential_for(db, a.id)
    if existing:
        return _detail(db, a)
    report = _json(a.report, {})
    shown = [c["name"] for c in report.get("competencies", []) if c.get("percent", 0) >= 50]
    cred = models.ProofCredential(
        code=_new_code(db), assessment_id=a.id, user_id=current_user.id,
        holder_name=(current_user.full_name or "IMOWE learner")[:150], skill=a.skill, level=a.level,
        rubric_version=a.rubric_version, competencies=json.dumps(shown))
    db.add(cred)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return _detail(db, a)


@router.get("/credentials")
def my_credentials(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    rows = (db.query(models.ProofCredential).filter(models.ProofCredential.user_id == current_user.id)
            .order_by(models.ProofCredential.issued_at.desc()).all())
    return [_cred_out(c) | {"assessment_id": c.assessment_id} for c in rows]


@router.post("/credentials/{code}/revoke")
def revoke_credential(code: str, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    c = (db.query(models.ProofCredential)
         .filter(models.ProofCredential.code == code.strip().upper(), models.ProofCredential.user_id == current_user.id).first())
    if not c:
        raise HTTPException(status_code=404, detail="Certificate not found.")
    if c.status != "revoked":
        c.status, c.revoked_at = "revoked", datetime.utcnow()
        db.commit()
    return _cred_out(c)


@router.get("/verify/{code}", dependencies=[Depends(proof_verify_limit)])
def verify(code: str, db: Session = Depends(get_db)):
    """Public. Shows only what is needed to check the certificate. No score, no answers."""
    code = (code or "").strip().upper()[:24]
    c = db.query(models.ProofCredential).filter(models.ProofCredential.code == code).first() if code else None
    if not c:
        return {"found": False, "message": "No IMOWE certificate with this ID was found. Check the ID and try again."}
    return {
        "found": True, "code": c.code, "status": c.status, "holder_name": c.holder_name, "skill": c.skill,
        "level": c.level, "issued_at": c.issued_at, "revoked_at": c.revoked_at,
        "rubric_version": c.rubric_version, "competencies": _json(c.competencies, []), "issuer": "IMOWE",
        "statement": (f"{c.holder_name} demonstrated the listed {c.skill} competencies at {c.level} level in an IMOWE "
                      f"assessment (rubric v{c.rubric_version}). This is an IMOWE competency certificate. It is not an "
                      "academic or professional qualification, and it does not verify any certificate issued by another body."),
    }
