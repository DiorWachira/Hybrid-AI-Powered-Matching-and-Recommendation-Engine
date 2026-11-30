from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import require_roles
from app.api.employment import endings_for
from app.api.matches import latest_scores
from app.core.hybrid_matcher import _artifact
from app.core.overrides import FORWARD_STATUSES, OverrideCheck, audit_details, check_override, missing_reason
from app.db.models import AuditEvent, Candidate, Employer, JobApplication, JobPosting, JobStatus, User, UserRole
from app.db.postgres import get_db
from app.schemas import ApplicantResponse, ApplicationResponse, ApplicationStatusUpdate, JobCreateRequest, JobResponse, JobStatusUpdate, JobUpdateRequest, RecruiterPipelineSummary

router = APIRouter(prefix="/jobs", tags=["jobs"])

APPLICATION_TRANSITIONS: dict[str, set[str]] = {
    "submitted": {"reviewing", "shortlisted", "rejected"},
    "reviewing": {"shortlisted", "rejected"},
    # A hire must follow a confirmed interview.
    "shortlisted": {"interviewed", "rejected"},
    "interviewed": {"hired", "rejected"},
}


@router.get("/mine", response_model=list[JobResponse])
def list_my_jobs(offset: int = Query(default=0, ge=0), limit: int = Query(default=25, ge=1, le=100), user: User = Depends(require_roles(UserRole.recruiter, UserRole.admin)), db: Session = Depends(get_db)):
    return list(db.scalars(select(JobPosting).join(Employer, JobPosting.employer_id == Employer.employer_id).where(Employer.user_id == user.user_id).order_by(JobPosting.posted_at.desc(), JobPosting.job_id).offset(offset).limit(limit)))


@router.get("/mine/pipeline", response_model=RecruiterPipelineSummary)
def my_pipeline(user: User = Depends(require_roles(UserRole.recruiter)), db: Session = Depends(get_db)):
    owned = select(JobPosting.job_id, JobPosting.status).join(Employer, JobPosting.employer_id == Employer.employer_id).where(Employer.user_id == user.user_id).subquery()
    statuses = dict(db.execute(select(owned.c.status, func.count()).group_by(owned.c.status)).all())
    jobs: dict[UUID, dict[str, int]] = {}
    totals: dict[str, int] = {}
    for job_id, application_status, count in db.execute(select(JobApplication.job_id, JobApplication.status, func.count()).join(owned, owned.c.job_id == JobApplication.job_id).group_by(JobApplication.job_id, JobApplication.status)).all():
        jobs.setdefault(job_id, {})[application_status] = count
        totals[application_status] = totals.get(application_status, 0) + count
    return RecruiterPipelineSummary(jobs_open=statuses.get(JobStatus.open, 0), jobs_closed=statuses.get(JobStatus.closed, 0), applications_by_status=totals, jobs=jobs)


@router.post("/create", response_model=JobResponse, status_code=status.HTTP_201_CREATED)
def create_job(
    payload: JobCreateRequest,
    user: User = Depends(require_roles(UserRole.recruiter)),
    db: Session = Depends(get_db),
) -> JobPosting:
    employer = db.scalar(select(Employer).where(Employer.user_id == user.user_id))
    if employer is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Recruiter account has no employer profile")
    job = JobPosting(
        employer_id=employer.employer_id,
        title=payload.title,
        description=payload.description,
        location=payload.location,
        required_experience_years=payload.required_experience_years,
        salary_range_max=payload.salary_range_max,
        salary_range_min=payload.salary_range_min,
        requires_work_authorization=payload.requires_work_authorization,
        required_skills=payload.required_skills or None,
        mandatory_certifications=payload.mandatory_certifications or None,
    )
    db.add(job)
    db.flush()
    db.add(AuditEvent(actor_user_id=user.user_id, action="job.created", resource_type="job", resource_id=job.job_id))
    db.commit()
    db.refresh(job)
    return job


@router.get("/", response_model=list[JobResponse])
def list_open_jobs(offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=100), db: Session = Depends(get_db)) -> list[JobPosting]:
    return list(db.scalars(select(JobPosting).where(JobPosting.status == JobStatus.open).order_by(JobPosting.posted_at.desc(), JobPosting.job_id).offset(offset).limit(limit)))


def override_checks(db: Session, job_id: UUID, applications: list, status: str) -> dict[UUID, OverrideCheck]:
    """For a forward move, how each application stands against the job's latest evaluation."""
    if status not in FORWARD_STATUSES:
        return {}
    _, scores = latest_scores(db, job_id)
    threshold = _artifact()["decision_threshold"]
    return {application.application_id: check_override(scores.get(application.candidate_id), threshold) for application in applications}


def require_override_reason(db: Session, checks: dict[UUID, OverrideCheck], reason: str | None, applications: list) -> None:
    """Moving forward someone who failed an eligibility rule needs a written reason. The server checks it so the API cannot skip it."""
    missing = set(missing_reason(checks, reason))
    if not missing:
        return
    names = [db.get(Candidate, application.candidate_id) for application in applications if application.application_id in missing]
    listed = ", ".join(candidate.full_name for candidate in names if candidate is not None) or "this applicant"
    raise HTTPException(status_code=422, detail=f"Give a reason of at least 10 characters to move forward {listed}, who did not meet this role's eligibility rules.")


def _owned_job(db: Session, user: User, job_id: UUID) -> JobPosting:
    job = db.get(JobPosting, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job posting not found")
    employer = db.get(Employer, job.employer_id)
    if user.role != UserRole.admin and (employer is None or employer.user_id != user.user_id):
        raise HTTPException(status_code=403, detail="You can only manage your own job postings")
    return job


@router.put("/{job_id}", response_model=JobResponse)
def update_job(job_id: UUID, payload: JobUpdateRequest, user: User = Depends(require_roles(UserRole.recruiter, UserRole.admin)), db: Session = Depends(get_db)) -> JobPosting:
    job = _owned_job(db, user, job_id)
    for field, value in payload.model_dump().items():
        setattr(job, field, value)
    db.add(AuditEvent(actor_user_id=user.user_id, action="job.updated", resource_type="job", resource_id=job_id, details={"status": job.status.value}))
    db.commit()
    db.refresh(job)
    return job


@router.patch("/{job_id}/status", response_model=JobResponse)
def change_job_status(job_id: UUID, payload: JobStatusUpdate, user: User = Depends(require_roles(UserRole.recruiter, UserRole.admin)), db: Session = Depends(get_db)):
    job = _owned_job(db, user, job_id)
    if job.status != payload.status:
        job.status = payload.status
        db.add(AuditEvent(actor_user_id=user.user_id, action=f"job.{payload.status.value}", resource_type="job", resource_id=job_id))
        db.commit()
        db.refresh(job)
    return job


@router.get("/{job_id}/applications", response_model=list[ApplicantResponse])
def list_applications(job_id: UUID, offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=100), user: User = Depends(require_roles(UserRole.recruiter, UserRole.admin)), db: Session = Depends(get_db)):
    _owned_job(db, user, job_id)
    rows = db.execute(select(JobApplication, Candidate).join(Candidate, Candidate.candidate_id == JobApplication.candidate_id).where(JobApplication.job_id == job_id).order_by(JobApplication.created_at.desc(), JobApplication.application_id).offset(offset).limit(limit)).all()
    _, scores = latest_scores(db, job_id)
    threshold = _artifact()["decision_threshold"]
    endings = endings_for(db, (application.application_id for application, _ in rows if application.status == "hired"))
    applicants = []
    for application, candidate in rows:
        match = scores.get(candidate.candidate_id)
        score = match.final_weighted_score if match else None
        applicants.append(ApplicantResponse(
            **ApplicationResponse.model_validate(application).model_dump(), candidate_name=candidate.full_name, candidate_location=candidate.location,
            years_experience=candidate.years_experience, skills=candidate.skills or [], certifications=candidate.certifications or [],
            final_score=score, hard_rule_passed=match.hard_rule_passed if match else None,
            rule_reasons=list((match.skill_gap_breakdown or {}).get("rule_reasons") or []) if match else [],
            recommended=bool(match.hard_rule_passed and (score or 0) >= threshold) if match else None,
            employment_end=endings.get(application.application_id),
        ))
    return applicants


@router.patch("/{job_id}/applications/{application_id}", response_model=ApplicationResponse)
def update_application(job_id: UUID, application_id: UUID, payload: ApplicationStatusUpdate, user: User = Depends(require_roles(UserRole.recruiter, UserRole.admin)), db: Session = Depends(get_db)):
    _owned_job(db, user, job_id)
    application = db.scalar(select(JobApplication).where(JobApplication.application_id == application_id, JobApplication.job_id == job_id).with_for_update())
    if application is None:
        raise HTTPException(status_code=404, detail="Application not found")
    if payload.status != application.status and payload.status not in APPLICATION_TRANSITIONS.get(application.status, set()):
        raise HTTPException(status_code=409, detail="Application status transition not allowed")
    changed = payload.status != application.status
    checks = override_checks(db, job_id, [application], payload.status) if changed else {}
    require_override_reason(db, checks, payload.override_reason, [application])
    if changed:
        application.updated_at = datetime.now(UTC)
    application.status = payload.status
    db.add(AuditEvent(actor_user_id=user.user_id, action="application.status_changed", resource_type="application", resource_id=application_id, details=audit_details(payload.status, checks.get(application.application_id), payload.override_reason)))
    db.commit()
    db.refresh(application)
    return application
