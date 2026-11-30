from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from decimal import Decimal
from typing import Literal
from uuid import UUID
from zipfile import ZipFile
import re

from docx import Document
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from app.core.rate_limit import limiter
from pypdf import PdfReader
from starlette.concurrency import run_in_threadpool
from sqlalchemy import String, and_, cast, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from app.api.dependencies import require_roles
from app.api.employment import endings_for, record_end, remove_end
from app.db.models import AuditEvent, Candidate, CandidateOpportunity, Employer, EmploymentEnding, JobApplication, JobPosting, JobStatus, OpportunityStatus, User, UserRole
from app.db.postgres import get_db
from app.schemas import ApplicationResponse, BrowsedOpportunityResponse, CandidateApplicationResponse, CandidateDashboardResponse, CandidateProfileResponse, CandidateProfileUpdate, EmploymentEnd, EmploymentEndRequest, OpportunityActionRequest, OpportunityResponse
from app.api.matches import _candidate_rule_result, _score_candidate
from app.core.hybrid_matcher import job_similarities
from app.core.rule_filter import RuleFilterResult
from app.core.skill_vocabulary import detect_skills
from app.core.text_preprocessing import anonymize_resume_text

router = APIRouter(prefix="/candidates", tags=["candidates"])
MAX_RESUME_BYTES = 10 * 1024 * 1024


@router.get("/me/applications", response_model=list[CandidateApplicationResponse])
def candidate_applications(offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=100), user: User = Depends(require_roles(UserRole.candidate)), db: Session = Depends(get_db)):
    rows = db.execute(select(JobApplication, JobPosting, Employer.company_name).join(Candidate, JobApplication.candidate_id == Candidate.candidate_id).join(JobPosting, JobPosting.job_id == JobApplication.job_id).join(Employer, Employer.employer_id == JobPosting.employer_id).where(Candidate.user_id == user.user_id).order_by(JobApplication.created_at.desc(), JobApplication.application_id).offset(offset).limit(limit)).all()
    endings = endings_for(db, (application.application_id for application, _, _ in rows if application.status == "hired"))
    return [CandidateApplicationResponse(**ApplicationResponse.model_validate(application).model_dump(), job_title=job.title, company_name=company, job_location=job.location, job_status=job.status.value, employment_end=endings.get(application.application_id)) for application, job, company in rows]


@router.get("/me/employment", response_model=list[CandidateApplicationResponse])
def candidate_employment(user: User = Depends(require_roles(UserRole.candidate)), db: Session = Depends(get_db)):
    """Roles the candidate holds now (hired and not since left), newest first, for the dashboard's employed badge."""
    rows = db.execute(select(JobApplication, JobPosting, Employer.company_name).join(Candidate, JobApplication.candidate_id == Candidate.candidate_id).join(JobPosting, JobPosting.job_id == JobApplication.job_id).join(Employer, Employer.employer_id == JobPosting.employer_id).outerjoin(EmploymentEnding, EmploymentEnding.application_id == JobApplication.application_id).where(Candidate.user_id == user.user_id, JobApplication.status == "hired", EmploymentEnding.application_id.is_(None)).order_by(JobApplication.updated_at.desc(), JobApplication.application_id)).all()
    return [CandidateApplicationResponse(**ApplicationResponse.model_validate(application).model_dump(), job_title=job.title, company_name=company, job_location=job.location, job_status=job.status.value) for application, job, company in rows]


@router.post("/me/applications/{application_id}/withdraw", response_model=ApplicationResponse)
def withdraw_application(application_id: UUID, user: User = Depends(require_roles(UserRole.candidate)), db: Session = Depends(get_db)):
    """Let a candidate opt out of an application that is still in progress; a decided outcome stays as recorded."""
    application = db.scalar(select(JobApplication).join(Candidate, JobApplication.candidate_id == Candidate.candidate_id).where(JobApplication.application_id == application_id, Candidate.user_id == user.user_id).with_for_update(of=JobApplication))
    if application is None:
        raise HTTPException(status_code=404, detail="Application not found")
    if application.status not in {"submitted", "reviewing", "shortlisted", "interviewed"}:
        raise HTTPException(status_code=409, detail="This application can no longer be withdrawn")
    application.status = "withdrawn"
    # Downgrade the job card from applied so the candidate can register interest again later.
    db.execute(update(CandidateOpportunity).where(CandidateOpportunity.candidate_id == application.candidate_id, CandidateOpportunity.job_id == application.job_id, CandidateOpportunity.status == OpportunityStatus.applied).values(status=OpportunityStatus.viewed))
    db.add(AuditEvent(actor_user_id=user.user_id, action="application.withdrawn", resource_type="application", resource_id=application_id))
    db.commit()
    db.refresh(application)
    return application


def _own_application(db: Session, user: User, application_id: UUID) -> JobApplication | None:
    """The candidate's own application, locked so a departure cannot be recorded twice at once."""
    return db.scalar(select(JobApplication).join(Candidate, JobApplication.candidate_id == Candidate.candidate_id).where(JobApplication.application_id == application_id, Candidate.user_id == user.user_id).with_for_update(of=JobApplication))


@router.post("/me/applications/{application_id}/employment-end", response_model=EmploymentEnd)
def end_my_employment(application_id: UUID, payload: EmploymentEndRequest, user: User = Depends(require_roles(UserRole.candidate)), db: Session = Depends(get_db)):
    """The candidate records that a job has ended, because they resigned or were let go."""
    return record_end(db, _own_application(db, user, application_id), payload, "candidate", user.user_id)


@router.delete("/me/applications/{application_id}/employment-end")
def undo_my_employment_end(application_id: UUID, user: User = Depends(require_roles(UserRole.candidate)), db: Session = Depends(get_db)) -> dict[str, bool]:
    """Take back a departure the candidate recorded by mistake."""
    return remove_end(db, _own_application(db, user, application_id), "candidate", user.user_id)


def _extract_text(filename: str, content: bytes) -> str:
    suffix = Path(filename).suffix.casefold()
    if suffix == ".pdf":
        if b"%PDF-" not in content[:1024]:
            raise HTTPException(status_code=415, detail="This file is not a valid PDF. Export your resume to PDF again, or upload a DOCX.")
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted or len(reader.pages) > 100:
            raise HTTPException(status_code=422, detail="Resume must be unencrypted and at most 100 pages")
        return "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    if suffix == ".docx":
        if not content.startswith(b"PK\x03\x04"):
            raise HTTPException(status_code=415, detail="This file is not a valid DOCX. Save your resume as DOCX again, or upload a PDF.")
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            if len(entries) > 1000 or sum(entry.file_size for entry in entries) > 30 * 1024 * 1024:
                raise HTTPException(status_code=413, detail="Expanded DOCX exceeds processing limits")
            if "word/document.xml" not in archive.namelist() or any(entry.flag_bits & 1 for entry in entries):
                raise HTTPException(status_code=422, detail="Invalid or encrypted DOCX")
        return _docx_text(Document(BytesIO(content))).strip()
    raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="Only PDF and DOCX resumes are supported")


def _docx_text(document) -> str:
    """Body paragraphs plus table cells; many resume templates lay out skills and experience in tables."""
    parts = [paragraph.text for paragraph in document.paragraphs]
    tables, seen_cells = list(document.tables), set()
    while tables:
        for row in tables.pop(0).rows:
            for cell in row.cells:
                # Merged cells appear once per spanned position but share one underlying element.
                if id(cell._tc) not in seen_cells:
                    seen_cells.add(id(cell._tc))
                    parts.extend(paragraph.text for paragraph in cell.paragraphs)
                    tables.extend(cell.tables)
    return "\n".join(parts)


def _merged_skills(existing: list[str] | None, detected: list[str]) -> list[str]:
    """Existing skills first, then newly detected ones, so uploading a resume never removes a typed skill."""
    merged = {skill.casefold(): skill for skill in reversed(existing or [])}
    known = list(reversed(merged.values()))
    # The profile form accepts at most 50 skills, so a longer list could not be saved again.
    return (known + [skill for skill in detected if skill.casefold() not in merged])[:50]


EXPERIENCE_STATEMENT = re.compile(r"(?<![\d.])(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b(?:\s+of)?(?:\s+[a-z/-]+){0,3}?\s+experience")
YEAR_RANGE = re.compile(r"\b((?:19|20)\d{2})\s*(?:-|–|—|to)\s*((?:19|20)\d{2}|present|current|now|date)\b")


def _experience_years_from_text(text: str, current_year: int) -> int | None:
    """Years of experience stated in a resume ("6 years of experience"), else the span covered by
    its year ranges ("2019 - 2023", "2021 - present") with overlaps counted once."""
    normalised = text.casefold()
    stated = [int(value) for value in EXPERIENCE_STATEMENT.findall(normalised) if 0 < int(value) <= 60]
    if stated:
        return max(stated)
    years: set[int] = set()
    for start, end in YEAR_RANGE.findall(normalised):
        last = current_year if not end[0].isdigit() else int(end)
        if int(start) <= last <= current_year:
            years.update(range(int(start), last))
    return min(len(years), 60) or None


# Upper bound on open roles scored per dashboard load; rules run first, so only eligible roles reach the encoder.
OPEN_JOB_SCAN_LIMIT = 500


def _opportunity(job: JobPosting, score: float, status_value: OpportunityStatus | None, company_name: str, recommended: bool = False, rule: RuleFilterResult | None = None) -> OpportunityResponse:
    return OpportunityResponse(
        job_id=job.job_id,
        title=job.title,
        company_name=company_name,
        description=job.description,
        location=job.location,
        salary_range_max=job.salary_range_max,
        required_experience_years=job.required_experience_years,
        required_skills=job.required_skills or [],
        mandatory_certifications=job.mandatory_certifications or [],
        match_score=round(score, 4),
        recommended=recommended,
        status=status_value,
        eligible=rule.passed if rule else None,
        eligibility_gaps=list(rule.gaps) if rule else [],
    )


@router.get("/me", response_model=CandidateProfileResponse)
def read_candidate_profile(
    user: User = Depends(require_roles(UserRole.candidate)),
    db: Session = Depends(get_db),
) -> Candidate:
    candidate = db.query(Candidate).filter(Candidate.user_id == user.user_id).first()
    if candidate is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Candidate profile not found")
    return candidate


@router.put("/me", response_model=CandidateProfileResponse)
def update_candidate_profile(
    payload: CandidateProfileUpdate,
    user: User = Depends(require_roles(UserRole.candidate)),
    db: Session = Depends(get_db),
) -> Candidate:
    candidate = db.query(Candidate).filter(Candidate.user_id == user.user_id).first()
    if candidate is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Candidate profile not found")
    for field, value in payload.model_dump().items():
        setattr(candidate, field, value)
    db.add(AuditEvent(actor_user_id=user.user_id, action="profile.updated", resource_type="candidate", resource_id=candidate.candidate_id))
    db.commit()
    db.refresh(candidate)
    return candidate


@router.post("/upload-resume", response_model=CandidateProfileResponse)
@limiter.limit("5/minute")
async def upload_resume(
    request: Request,
    resume: UploadFile = File(...),
    user: User = Depends(require_roles(UserRole.candidate)),
    db: Session = Depends(get_db),
) -> Candidate:
    candidate = db.query(Candidate).filter(Candidate.user_id == user.user_id).first()
    if candidate is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Candidate profile not found")
    filename = resume.filename or "resume"
    if Path(filename).suffix.casefold() not in {".pdf", ".docx"}:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="Only PDF and DOCX resumes are supported")
    content = await resume.read(MAX_RESUME_BYTES + 1)
    if len(content) > MAX_RESUME_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Resume must be 10 MB or smaller")
    try:
        text = await run_in_threadpool(_extract_text, filename, content)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The resume could not be read") from exc
    if not text:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="No readable text found. A scanned resume is an image, so upload a PDF or DOCX with selectable text.")
    candidate.parsed_resume_text = anonymize_resume_text(text, (candidate.full_name,))[:20_000]
    detected_skills = detect_skills(text)
    candidate.skills = _merged_skills(candidate.skills, detected_skills)
    # Fill experience only when the candidate has not entered it, so a typed value is never overwritten.
    detected_years = _experience_years_from_text(text, datetime.now(UTC).year)
    if detected_years and not candidate.years_experience:
        candidate.years_experience = detected_years
    db.add(AuditEvent(actor_user_id=user.user_id, action="resume.parsed", resource_type="candidate", resource_id=candidate.candidate_id, details={"skills_detected": len(detected_skills), "experience_years_detected": detected_years}))
    db.commit()
    db.refresh(candidate)
    return candidate


@router.get("/dashboard", response_model=CandidateDashboardResponse)
def candidate_dashboard(
    user: User = Depends(require_roles(UserRole.candidate)),
    db: Session = Depends(get_db),
) -> CandidateDashboardResponse:
    candidate = db.scalar(select(Candidate).where(Candidate.user_id == user.user_id))
    if candidate is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Candidate profile not found")
    jobs = list(db.scalars(select(JobPosting).where(JobPosting.status == JobStatus.open).order_by(JobPosting.posted_at.desc()).limit(OPEN_JOB_SCAN_LIMIT)))
    employer_names = {employer.employer_id: employer.company_name for employer in db.scalars(select(Employer))}
    activity = {item.job_id: item for item in db.scalars(select(CandidateOpportunity).options(selectinload(CandidateOpportunity.job)).where(CandidateOpportunity.candidate_id == candidate.candidate_id))}
    rules = {job.job_id: _candidate_rule_result(candidate, job) for job in jobs}
    eligible_jobs = [job for job in jobs if rules[job.job_id].passed]
    similarities = dict(zip((job.job_id for job in eligible_jobs), job_similarities(candidate.parsed_resume_text or "", [job.description for job in eligible_jobs])))
    scored = []
    recommended = []
    for job in jobs:
        result = _score_candidate(candidate, job, similarities.get(job.job_id))
        scored.append(_opportunity(job, result.final_score, activity.get(job.job_id).status if job.job_id in activity else None, employer_names.get(job.employer_id, "Workforce employer"), bool(result.recommended), rules[job.job_id]))
        if result.recommended:
            recommended.append(scored[-1])
    scores_by_job = {entry.job_id: entry.match_score for entry in scored}
    history = []
    for item in sorted(activity.values(), key=lambda value: value.updated_at, reverse=True):
        if item.job.status == JobStatus.closed or item.status in {OpportunityStatus.saved, OpportunityStatus.applied}:
            history.append(_opportunity(item.job, scores_by_job.get(item.job_id, 0.0), item.status, employer_names.get(item.job.employer_id, "Workforce employer"), rule=rules.get(item.job_id)))
    return CandidateDashboardResponse(
        available_opportunities=scored[:20],
        open_role_count=len(jobs),
        # Only roles the candidate is eligible for and the model scores at or above its decision threshold.
        for_you=sorted(recommended, key=lambda value: value.match_score, reverse=True)[:5],
        history=history[:20],
    )


@router.get("/opportunities", response_model=list[BrowsedOpportunityResponse])
def browse_opportunities(
    query: str = Query(default="", max_length=200),
    location: str = Query(default="", max_length=120),
    minimum_salary: Decimal | None = Query(default=None, ge=0, le=Decimal("9999999999.99")),
    maximum_experience: int | None = Query(default=None, ge=0, le=60),
    activity: Literal["all", "saved", "applied", "viewed"] | None = None,
    sort: Literal["latest", "salary", "title"] = "latest",
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=6, ge=1, le=100),
    user: User = Depends(require_roles(UserRole.candidate)),
    db: Session = Depends(get_db),
):
    candidate = db.scalar(select(Candidate).where(Candidate.user_id == user.user_id))
    if candidate is None:
        raise HTTPException(status_code=404, detail="Candidate profile not found")
    statement = select(JobPosting, Employer.company_name, CandidateOpportunity.status).join(Employer, Employer.employer_id == JobPosting.employer_id).outerjoin(CandidateOpportunity, and_(CandidateOpportunity.job_id == JobPosting.job_id, CandidateOpportunity.candidate_id == candidate.candidate_id))
    if activity is None:
        statement = statement.where(JobPosting.status == JobStatus.open)
    elif activity == "all":
        statement = statement.where(CandidateOpportunity.status.is_not(None))
    else:
        statement = statement.where(CandidateOpportunity.status == OpportunityStatus(activity))
    if query.strip():
        statement = statement.where(or_(JobPosting.title.icontains(query.strip(), autoescape=True), Employer.company_name.icontains(query.strip(), autoescape=True), cast(JobPosting.required_skills, String).icontains(query.strip(), autoescape=True)))
    if location.strip():
        statement = statement.where(JobPosting.location.icontains(location.strip(), autoescape=True))
    if minimum_salary is not None:
        statement = statement.where(JobPosting.salary_range_max >= minimum_salary)
    if maximum_experience is not None:
        statement = statement.where(JobPosting.required_experience_years <= maximum_experience)
    ordering = JobPosting.title.asc() if sort == "title" else JobPosting.salary_range_max.desc().nulls_last() if sort == "salary" else CandidateOpportunity.updated_at.desc() if activity else JobPosting.posted_at.desc()
    rows = db.execute(statement.order_by(ordering, JobPosting.job_id).offset(offset).limit(limit)).all()
    # The rules are cheap, unlike scoring, so every card can say up front whether the candidate can apply.
    rules = {job.job_id: _candidate_rule_result(candidate, job) for job, _, _ in rows}
    return [BrowsedOpportunityResponse(job_id=job.job_id, title=job.title, company_name=company, description=job.description, location=job.location, salary_range_max=job.salary_range_max, required_experience_years=job.required_experience_years, required_skills=job.required_skills or [], mandatory_certifications=job.mandatory_certifications or [], status=activity_status, job_status=job.status, eligible=rules[job.job_id].passed, eligibility_gaps=list(rules[job.job_id].gaps)) for job, company, activity_status in rows]


@router.delete("/opportunities/{job_id}")
def remove_saved_opportunity(job_id: UUID, user: User = Depends(require_roles(UserRole.candidate)), db: Session = Depends(get_db)) -> dict[str, bool]:
    candidate = db.scalar(select(Candidate).where(Candidate.user_id == user.user_id))
    if candidate is None:
        raise HTTPException(status_code=404, detail="Candidate profile not found")
    removed_id = db.execute(delete(CandidateOpportunity).where(CandidateOpportunity.candidate_id == candidate.candidate_id, CandidateOpportunity.job_id == job_id, CandidateOpportunity.status == OpportunityStatus.saved).returning(CandidateOpportunity.activity_id)).scalar_one_or_none()
    if removed_id is not None:
        db.add(AuditEvent(actor_user_id=user.user_id, action="opportunity.unsaved", resource_type="job", resource_id=job_id))
    db.commit()
    return {"removed": removed_id is not None}


@router.post("/opportunities/{job_id}", response_model=OpportunityResponse)
def update_opportunity_status(
    job_id: UUID,
    payload: OpportunityActionRequest,
    user: User = Depends(require_roles(UserRole.candidate)),
    db: Session = Depends(get_db),
) -> OpportunityResponse:
    candidate = db.scalar(select(Candidate).where(Candidate.user_id == user.user_id))
    job = db.get(JobPosting, job_id)
    if candidate is None or job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Candidate or job not found")
    if payload.status == OpportunityStatus.applied and job.status != JobStatus.open:
        raise HTTPException(status_code=409, detail="This job is closed")
    rule = _candidate_rule_result(candidate, job)
    if payload.status == OpportunityStatus.applied and not rule.passed:
        # Name every unmet requirement, so the candidate knows what to change rather than meeting a bare refusal.
        raise HTTPException(status_code=409, detail=" ".join(("You can't apply to this role yet.", *rule.gaps)))
    result = _score_candidate(candidate, job)
    if payload.status == OpportunityStatus.applied:
        # A withdrawn application is resubmitted from scratch; any other existing application is left untouched.
        statement = insert(JobApplication).values(candidate_id=candidate.candidate_id, job_id=job.job_id)
        application_id = db.scalar(statement.on_conflict_do_update(constraint="uq_application_candidate_job", set_={"status": "submitted", "created_at": func.now()}, where=JobApplication.status == "withdrawn").returning(JobApplication.application_id))
        if application_id:
            db.add(AuditEvent(actor_user_id=user.user_id, action="application.submitted", resource_type="application", resource_id=application_id))
    db.execute(insert(CandidateOpportunity).values(candidate_id=candidate.candidate_id, job_id=job.job_id, status=payload.status).on_conflict_do_update(constraint="uq_candidate_opportunity", set_={"status": payload.status}))
    db.commit()
    employer = db.get(Employer, job.employer_id)
    return _opportunity(job, result.final_score, payload.status, employer.company_name if employer else "Workforce employer", rule=rule)