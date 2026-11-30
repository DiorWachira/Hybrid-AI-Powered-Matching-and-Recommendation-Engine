from decimal import Decimal

from app.core.rule_filter import CandidateRuleData, JobRuleData, RuleBasedMatcher


def job() -> JobRuleData:
    return JobRuleData(
        required_experience_years=5,
        location="Nairobi",
        salary_range_max=Decimal("250000"),
        mandatory_certifications=frozenset({"AWS Certified Cloud Practitioner"}),
    )


def test_hard_filter_passes_eligible_candidate() -> None:
    candidate = CandidateRuleData(
        years_experience=6,
        location="nairobi",
        expected_salary=Decimal("210000"),
        certifications=frozenset({"AWS Certified Cloud Practitioner"}),
    )
    result = RuleBasedMatcher().check_hard_filters(candidate, job())
    assert result.passed is True
    assert result.reasons == ()


def test_hard_filter_returns_all_failed_constraints() -> None:
    candidate = CandidateRuleData(
        years_experience=2,
        location="Mombasa",
        expected_salary=Decimal("300000"),
        certifications=frozenset(),
    )
    result = RuleBasedMatcher().check_hard_filters(candidate, job())
    assert result.passed is False
    assert result.reasons == (
        "minimum experience not met",
        "location incompatible",
        "salary expectation exceeds job ceiling",
        "mandatory certifications missing: AWS Certified Cloud Practitioner",
    )


def test_gaps_say_what_the_role_needs_and_what_the_profile_says() -> None:
    candidate = CandidateRuleData(
        years_experience=5,
        location="Nairobi",
        expected_salary=Decimal("300000"),
        certifications=frozenset(),
    )
    role = JobRuleData(
        required_experience_years=6,
        location="Nyeri",
        salary_range_max=Decimal("250000"),
        mandatory_certifications=frozenset({"Certified Kubernetes Administrator"}),
        requires_work_authorization=True,
    )
    result = RuleBasedMatcher().check_hard_filters(candidate, role)
    assert result.gaps == (
        "Needs confirmed work authorization; your profile does not confirm it.",
        "Needs 6 years of experience; your profile says 5.",
        "Based in Nyeri; your profile says Nairobi.",
        "Pays up to KES 250,000; your expected salary is KES 300,000.",
        "Needs the Certified Kubernetes Administrator certification, which your profile does not list.",
    )
    # The short reasons recruiters see, and that are stored with each match, are unchanged.
    assert len(result.reasons) == len(result.gaps)


def test_gaps_handle_one_year_and_several_certifications() -> None:
    candidate = CandidateRuleData(years_experience=0, location=None, expected_salary=None, certifications=frozenset())
    role = JobRuleData(required_experience_years=1, location="Nairobi", salary_range_max=None, mandatory_certifications=frozenset({"CKA", "AWS SAA"}))
    assert RuleBasedMatcher().check_hard_filters(candidate, role).gaps == (
        "Needs 1 year of experience; your profile says 0.",
        "Needs the AWS SAA and CKA certifications, which your profile does not list.",
    )


def test_eligible_profile_has_no_gaps() -> None:
    candidate = CandidateRuleData(years_experience=6, location="Nairobi", expected_salary=None, certifications=frozenset({"AWS Certified Cloud Practitioner"}))
    assert RuleBasedMatcher().check_hard_filters(candidate, job()).gaps == ()


def test_certifications_match_regardless_of_case_and_spacing() -> None:
    candidate = CandidateRuleData(
        years_experience=6,
        location="Nairobi",
        expected_salary=None,
        certifications=frozenset({"  aws certified   cloud practitioner "}),
    )
    result = RuleBasedMatcher().check_hard_filters(candidate, job())
    assert result.passed is True
