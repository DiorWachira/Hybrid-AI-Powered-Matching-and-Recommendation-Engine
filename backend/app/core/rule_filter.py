from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class CandidateRuleData:
    years_experience: int
    location: str | None
    expected_salary: Decimal | None
    certifications: frozenset[str]
    work_authorized: bool | None = None


@dataclass(frozen=True)
class JobRuleData:
    required_experience_years: int
    location: str | None
    salary_range_max: Decimal | None
    mandatory_certifications: frozenset[str]
    requires_work_authorization: bool = False


@dataclass(frozen=True)
class RuleFilterResult:
    passed: bool
    # Short codes, stored with each match and shown to recruiters.
    reasons: tuple[str, ...]
    # The same failures in plain words for the candidate: what the role needs and what their profile says.
    gaps: tuple[str, ...] = ()


def _same_certification(value: str) -> str:
    """Certifications are typed by hand, so case and spacing must not decide eligibility."""
    return " ".join(value.split()).casefold()


def _listed(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


class RuleBasedMatcher:
    """Tier 1 gate. A rejected profile must not proceed to graph or ML scoring."""

    def check_hard_filters(self, candidate: CandidateRuleData, job: JobRuleData) -> RuleFilterResult:
        failures: list[str] = []
        gaps: list[str] = []
        if job.requires_work_authorization and candidate.work_authorized is not True:
            failures.append("work authorization not confirmed")
            gaps.append("Needs confirmed work authorization; your profile does not confirm it.")
        if candidate.years_experience < job.required_experience_years:
            failures.append("minimum experience not met")
            years = job.required_experience_years
            gaps.append(f"Needs {years} {'year' if years == 1 else 'years'} of experience; your profile says {candidate.years_experience}.")
        if job.location and candidate.location and candidate.location.casefold() != job.location.casefold():
            failures.append("location incompatible")
            gaps.append(f"Based in {job.location}; your profile says {candidate.location}.")
        if job.salary_range_max is not None and candidate.expected_salary is not None:
            if candidate.expected_salary > job.salary_range_max:
                failures.append("salary expectation exceeds job ceiling")
                gaps.append(f"Pays up to KES {job.salary_range_max:,.0f}; your expected salary is KES {candidate.expected_salary:,.0f}.")
        held = {_same_certification(item) for item in candidate.certifications}
        missing = sorted(item for item in job.mandatory_certifications if _same_certification(item) not in held)
        if missing:
            failures.append("mandatory certifications missing: " + ", ".join(missing))
            gaps.append(f"Needs the {_listed(missing)} {'certification' if len(missing) == 1 else 'certifications'}, which your profile does not list.")
        return RuleFilterResult(passed=not failures, reasons=tuple(failures), gaps=tuple(gaps))
