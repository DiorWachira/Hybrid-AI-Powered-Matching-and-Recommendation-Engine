import { clearSession } from "./session";

export type ApiHealth = {
  status: "ok" | "degraded";
  database: { postgres: "ok" | "error"; neo4j: "ok" | "error" };
  matching_model?: "ready" | "loading" | "not_loaded";
};

export type UserRole = "candidate" | "recruiter" | "admin";

export type RegisterInput = {
  email: string;
  password: string;
  role: Exclude<UserRole, "admin">;
  full_name?: string;
  company_name?: string;
  industry?: string;
  location?: string;
};

export type JobInput = {
  title: string;
  description: string;
  location: string;
  requiredExperienceYears: number;
  salaryRangeMax: number | null;
  salaryRangeMin?: number | null;
  requiresWorkAuthorization?: boolean;
  requiredSkills: string[];
  mandatoryCertifications: string[];
};

export type JobPosting = {
  job_id: string; title: string; description: string; location: string | null;
  required_experience_years: number; salary_range_max: number | string | null;
  salary_range_min: number | string | null; requires_work_authorization: boolean;
  required_skills: string[] | null; mandatory_certifications: string[] | null;
  status: "open" | "closed"; posted_at: string | null;
};
export type AdminJob = JobPosting & { employer_id: string; company_name: string; recruiter_email: string; recruiter_active: boolean; applicant_count: number };
export type AdminJobFilters = { search: string; status: "" | "open" | "closed"; employerId?: string | null; attention?: boolean };
export type AdminRecruiter = {
  employer_id: string; user_id: string; company_name: string; contact_name: string | null; email: string;
  is_active: boolean; is_demo: boolean; jobs_total: number; jobs_open: number; applications_total: number;
  hired_total: number; stale_open_jobs: number; last_posted_at: string | null;
};
export type OversightSummary = {
  recruiters_count: number; active_recruiters_count: number; jobs_open: number; jobs_closed: number;
  applications_total: number; hired_total: number; stale_open_jobs: number; suspended_open_jobs: number;
  attention_jobs: number; stale_after_days: number;
};
export type CurrentAccount = { user_id: string; email: string; role: UserRole; display_name: string | null; company_name: string | null; mfa_enabled: boolean; mfa_required: boolean; mfa_recovery_codes_remaining: number };
export type Session = { access_token: string; role: UserRole };
/** A session, or a short-lived token for the second step when the account uses or must set up two-step verification. */
export type LoginResult = { status: "authenticated"; access_token: string; role: UserRole } | { status: "mfa_required" | "mfa_setup_required"; challenge_token: string; role: UserRole };
export type MfaSetup = { secret: string; otpauth_uri: string; qr_svg: string };
export type ApplicationStatus = "submitted" | "reviewing" | "shortlisted" | "interviewed" | "rejected" | "hired" | "withdrawn";
export type RecruiterStatus = "reviewing" | "shortlisted" | "interviewed" | "rejected" | "hired";
export type Application = { application_id: string; candidate_id: string; job_id: string; status: ApplicationStatus; created_at: string; updated_at: string };
export type EmploymentEndReason = "resigned" | "dismissed";
/** Set on a hire that has since ended. Only the side that recorded it can take it back. */
export type EmploymentEnd = { reason: EmploymentEndReason; last_day: string; recorded_by: "candidate" | "recruiter"; created_at: string };
export type Applicant = Application & { candidate_name: string; candidate_location: string | null; years_experience: number; skills: string[]; certifications: string[]; final_score: number | null; hard_rule_passed: boolean | null; rule_reasons: string[]; recommended: boolean | null; employment_end?: EmploymentEnd | null };
export type CandidateApplication = Application & { job_title: string; company_name: string; job_location: string | null; job_status: "open" | "closed"; employment_end?: EmploymentEnd | null };

const jobPayload = (job: JobInput) => ({
  title: job.title, description: job.description, location: job.location || null,
  required_experience_years: job.requiredExperienceYears, salary_range_max: job.salaryRangeMax,
  salary_range_min: job.salaryRangeMin ?? null, requires_work_authorization: job.requiresWorkAuthorization ?? false,
  required_skills: job.requiredSkills, mandatory_certifications: job.mandatoryCertifications,
});

export type CandidateProfileInput = {
  full_name: string;
  location?: string | null;
  years_experience: number;
  expected_salary?: number | string | null;
  work_authorized?: boolean | null;
  parsed_resume_text?: string | null;
  skills: string[];
  certifications: string[];
};

export type MatchCandidate = {
  match_id?: string | null;
  matched_skills?: string[] | null;
  missing_skills?: string[] | null;
  /** Required skills credited through a related listed skill (feature contract v2). */
  related_skills?: Array<{ required: string; via: string; credit: number }> | null;
  model_version?: string | null;
  candidate_id: string;
  full_name: string;
  hard_rule_passed: boolean;
  rule_reasons: string[];
  skill_overlap: number;
  semantic_score: number;
  growth_score: number;
  final_score: number;
  /** Eligible and at or above the model's decision threshold; null when scored by another model version. */
  recommended?: boolean | null;
};

export type ScoringModel = {
  version: string; threshold: number; intercept: number;
  inputs: Array<{ key: "semantic_score" | "skill_overlap" | "growth_score"; weight: number; mean: number; scale: number }>;
};
/** One hard rule as the posting set it when the evaluation ran. */
export type EligibilityRequirement = { rule: "work_authorization" | "experience" | "location" | "salary" | "certifications"; applied: boolean; requirement: string | null };

export type MatchEvaluation = {
  job_id: string;
  evaluated_at: string | null;
  candidates: MatchCandidate[];
  model?: ScoringModel | null;
  /** Missing for evaluations saved before requirements were recorded. */
  requirements?: EligibilityRequirement[] | null;
};

export type HiringApplicant = {
  application_id: string; candidate_id: string; candidate_name: string; candidate_location: string | null; years_experience: number;
  status: ApplicationStatus; final_score: number | null; hard_rule_passed: boolean | null; recommended: boolean | null; updated_at: string; rule_reasons: string[]; employment_end?: EmploymentEnd | null;
};
export type HiringFlow = { job_id: string; job_status: "open" | "closed"; evaluated_at: string | null; applicants: HiringApplicant[]; simulation: { ran_at: string; hired_name: string | null } | null };
export type HiringSimulationStep = { stage: "selected" | "shortlisted" | "interviewed" | "hired" | "closed"; title: string; detail: string; candidates: string[] };
export type HiringSimulation = { steps: HiringSimulationStep[]; real_applicants_left: number; flow: HiringFlow };
export type FilledRole = {
  job_id: string; title: string; location: string | null; job_status: "open" | "closed"; posted_at: string | null; applicants_total: number;
  hires: Array<{ application_id: string; candidate_name: string; final_score: number | null; hired_at: string; days_to_fill: number | null; simulated: boolean; employment_end?: EmploymentEnd | null }>;
};

export type MatchGraph = {
  nodes: Array<{ id: string; label: string; kind: "candidate" | "job" | "skill" }>;
  edges: Array<{ id: string; source: string; target: string; label: string; weight?: number | null; status?: string | null }>;
  state: "current_projection" | "awaiting_projection";
  truncated: boolean;
};

export type AdminUser = {
  user_id: string;
  email: string;
  role: UserRole;
  display_name: string;
  company_name?: string | null;
  is_active: boolean;
  is_demo: boolean;
  created_at: string;
  mfa_enabled: boolean;
};

export type OntologySkill = { name: string; category: string | null; source: string | null };
export type OntologyRelation = { source_skill: string; target_skill: string; weight: number; source: string | null };
export type OntologyData = { skills: OntologySkill[]; relationships: OntologyRelation[] };

export type AuditEvent = { event_id: string; actor_user_id: string | null; actor_email?: string | null; action: string; resource_type: string; resource_id: string | null; details: Record<string, unknown> | null; created_at: string };
export type AuditCategory = "account" | "application" | "job" | "matches" | "ontology" | "opportunity" | "profile" | "resume";
export type DailyActivity = { day: string; events: number; signups: number; applications: number; hires: number };
export type AdminUserFilters = { search: string; role?: UserRole | ""; status?: "active" | "suspended" | "" };
/** Application counts per stage across a recruiter's postings, and per posting id. */
export type RecruiterPipeline = { jobs_open: number; jobs_closed: number; applications_by_status: Partial<Record<ApplicationStatus, number>>; jobs: Record<string, Partial<Record<ApplicationStatus, number>>> };

export type AdminOverview = {
  users_count: number;
  candidates_count: number;
  employers_count: number;
  jobs_count: number;
  match_results_count: number;
  applications_count: number;
  pending_graph_events: number;
  suspended_users_count: number;
  recent_users: AdminUser[];
  recent_activity: AuditEvent[];
  mfa_enabled_count: number;
  application_status_counts: Partial<Record<ApplicationStatus, number>>;
  daily_activity: DailyActivity[];
  overrides_count?: number;
  hard_rule_overrides_count?: number;
  recent_jobs: Array<{ job_id: string; title: string; status: string; location?: string; required_experience_years: number; salary_range_max?: number; required_skills?: string[]; mandatory_certifications?: string[]; description: string }>;
};

export type Opportunity = {
  job_id: string;
  title: string;
  company_name: string;
  description: string;
  location?: string;
  salary_range_max?: number;
  required_experience_years: number;
  required_skills: string[];
  mandatory_certifications: string[];
  match_score: number;
  recommended?: boolean;
  status?: "saved" | "applied" | "viewed";
  /** Whether the profile meets the role's requirements; null when not checked. */
  eligible?: boolean | null;
  /** What is missing, in plain words, when the profile does not meet them. */
  eligibility_gaps?: string[];
};

export type CandidateDashboard = {
  available_opportunities: Opportunity[];
  /** Every open role on JobBridge; available_opportunities holds only the top-scored 20. */
  open_role_count: number;
  for_you: Opportunity[];
  history: Opportunity[];
};

export type BrowsedOpportunity = Omit<Opportunity, "match_score" | "location" | "salary_range_max"> & {
  match_score: null;
  location: string | null;
  salary_range_max: number | string | null;
  job_status: "open" | "closed";
};

const API_PREFIX = "/api";

export type SimulationEvent = { sequence: number; kind: string; message: string; candidate_id: string | null; job_id: string | null };
export type SimulationRun = {
  run_id: string; sandbox: boolean; model_version: string; encoder_revision: string; decision_threshold: number;
  candidates: Array<{ candidate_id: string; full_name: string; years_experience: number; location: string; expected_salary: number; work_authorized: boolean; skills: string[]; certifications: string[]; resume_text: string }>;
  jobs: Array<{ job_id: string; title: string; description: string; location: string; required_experience_years: number; salary_range_max: number; required_skills: string[] }>;
  matches: Array<MatchCandidate & { job_id: string; above_threshold: boolean }>;
  events: SimulationEvent[];
};

const FIELD_LABELS: Record<string, string> = { email: "Email address", password: "Password", new_password: "New password", full_name: "Full name", company_name: "Company name", code: "Code" };

/** Turn a FastAPI validation item into a sentence a person can act on; raw text only as a fallback. */
function validationMessage(item: { msg: string; loc: string[]; type?: string; ctx?: { min_length?: number; max_length?: number } }): string {
  const field = String(item.loc[item.loc.length - 1] ?? "");
  const label = FIELD_LABELS[field] ?? (field ? field.replace(/_/g, " ").replace(/^./, (first) => first.toUpperCase()) : "This field");
  if (field === "email" || field.endsWith("_email")) return "Enter a valid email address.";
  if (item.type === "string_too_short" && item.ctx?.min_length) return `${label} must be at least ${item.ctx.min_length} characters.`;
  if (item.type === "string_too_long" && item.ctx?.max_length) return `${label} must be at most ${item.ctx.max_length} characters.`;
  if (item.type === "missing") return `${label} is required.`;
  return `${label}: ${item.msg.replace(/^Value error, /, "")}.`;
}

// The API's answers for a session it no longer accepts. Other 401s, such as a mistyped password when
// confirming an action, are ordinary errors and must not sign the person out.
const ENDED_SESSION_MESSAGES = new Set(["Invalid or expired access token", "Session expired; sign in again", "User account not found"]);

function endSession(headers: Headers) {
  const token = localStorage.getItem("jobbridge_token");
  if (!token || headers.get("Authorization") !== `Bearer ${token}`) return;
  clearSession();
  window.location.assign("/auth?session=expired");
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (!(init?.body instanceof FormData)) headers.set("Content-Type", "application/json");
  let response: Response;
  try {
    response = await fetch(`${API_PREFIX}${path}`, { ...init, headers });
  } catch {
    throw new Error("Cannot reach JobBridge. Check your connection and try again.");
  }

  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: string | Array<{ msg: string; loc: string[]; type?: string; ctx?: { min_length?: number; max_length?: number } }> } | null;
    if (response.status === 401 && typeof body?.detail === "string" && ENDED_SESSION_MESSAGES.has(body.detail)) endSession(headers);
    const detail = typeof body?.detail === "string" ? body.detail : Array.isArray(body?.detail) ? [...new Set(body.detail.map(validationMessage))].join(" ") : null;
    throw new Error(detail ?? (response.status >= 500 ? "The service is currently unavailable. Please try again shortly." : `Request failed (${response.status}). Please try again.`));
  }

  return response.json() as Promise<T>;
}

export const api = {
  simulate: (token: string, signal?: AbortSignal) => request<SimulationRun>("/admin/simulation", { method: "POST", headers: { Authorization: `Bearer ${token}` }, signal }),
  ontology: (token: string, search: string) => request<OntologyData>(`/admin/ontology?${new URLSearchParams({search})}`, {headers:{Authorization:`Bearer ${token}`}}),
  saveSkill: (token: string, skill: OntologySkill) => request<OntologySkill>("/admin/ontology/skills", {method:"PUT",headers:{Authorization:`Bearer ${token}`},body:JSON.stringify(skill)}),
  saveRelation: (token: string, relation: OntologyRelation, remove: boolean) => request<{status:string}>(`/admin/ontology/relationships?remove=${remove}`, {method:"PUT",headers:{Authorization:`Bearer ${token}`},body:JSON.stringify(relation)}),
    resetPassword: (token: string, newPassword: string) => request<{ message: string }>("/auth/reset-password", {
      method: "POST", body: JSON.stringify({ token, new_password: newPassword }),
    }),
    issuePasswordReset: (token: string, userId: string, password: string) => request<{ token: string; expires_at: string }>(`/admin/users/${userId}/password-reset`, {
      method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ password }),
    }),
    resetAccountMfa: (token: string, userId: string, password: string) => request<{ status: string }>(`/admin/users/${userId}/mfa-reset`, {
      method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ password }),
    }),
  health: () => request<ApiHealth>("/health"),
  register: (payload: RegisterInput) =>
    request<{ access_token: string; role: UserRole }>("/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  login: (email: string, password: string) =>
    request<LoginResult>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  googleSignInOptions: () => request<{ client_id: string | null }>("/auth/google"),
  googleLogin: (credential: string) => request<LoginResult>("/auth/google", { method: "POST", body: JSON.stringify({ credential }) }),
  verifyMfa: (challengeToken: string, code: string) => request<Session>("/auth/mfa/verify", { method: "POST", body: JSON.stringify({ challenge_token: challengeToken, code }) }),
  // `token` is a session, or the enrolment token from a login that must set up two-step verification first.
  startMfaSetup: (token: string, password?: string) => request<MfaSetup>("/auth/mfa/setup", { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(password ? { password } : {}) }),
  enableMfa: (token: string, code: string) => request<Session & { recovery_codes: string[] }>("/auth/mfa/enable", { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ code }) }),
  disableMfa: (token: string, password: string, code: string) => request<Session>("/auth/mfa/disable", { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ password, code }) }),
  regenerateRecoveryCodes: (token: string, password: string, code: string) => request<{ recovery_codes: string[] }>("/auth/mfa/recovery-codes", { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ password, code }) }),
  createJob: (job: JobInput, token: string) =>
    request<JobPosting>("/jobs/create", {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(jobPayload(job)),
    }),
  myJobs: (token: string, offset = 0, limit = 6) => request<JobPosting[]>(`/jobs/mine?${new URLSearchParams({ offset: String(offset), limit: String(limit) })}`, { headers: { Authorization: `Bearer ${token}` } }),
  updateJob: (jobId: string, job: JobInput, status: "open" | "closed", token: string) => request<JobPosting>(`/jobs/${jobId}`, { method: "PUT", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ ...jobPayload(job), status }) }),
  changeOwnJobStatus: (jobId: string, status: "open" | "closed", token: string) => request<JobPosting>(`/jobs/${jobId}/status`, { method: "PATCH", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ status }) }),
  jobApplications: (jobId: string, token: string, offset = 0, limit = 6) => request<Applicant[]>(`/jobs/${jobId}/applications?${new URLSearchParams({ offset: String(offset), limit: String(limit) })}`, { headers: { Authorization: `Bearer ${token}` } }),
  changeApplicationStatus: (jobId: string, applicationId: string, status: RecruiterStatus, token: string, overrideReason?: string) => request<Application>(`/jobs/${jobId}/applications/${applicationId}`, { method: "PATCH", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ status, override_reason: overrideReason || null }) }),
  withdrawApplication: (applicationId: string, token: string) => request<Application>(`/candidates/me/applications/${applicationId}/withdraw`, { method: "POST", headers: { Authorization: `Bearer ${token}` } }),
  myEmployment: (token: string) => request<CandidateApplication[]>("/candidates/me/employment", { headers: { Authorization: `Bearer ${token}` } }),
  myApplications: (token: string, offset = 0, limit = 6) => request<CandidateApplication[]>(`/candidates/me/applications?${new URLSearchParams({ offset: String(offset), limit: String(limit) })}`, { headers: { Authorization: `Bearer ${token}` } }),
  getCandidateProfile: (token: string) =>
    request<CandidateProfileInput>("/candidates/me", {
      headers: { Authorization: `Bearer ${token}` },
    }),
  updateCandidateProfile: (profile: CandidateProfileInput, token: string) =>
    request<CandidateProfileInput>("/candidates/me", {
      method: "PUT",
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(profile),
    }),
  uploadResume: (file: File, token: string) => {
    const body = new FormData();
    body.append("resume", file);
    return request<CandidateProfileInput>("/candidates/upload-resume", {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body,
    });
  },
  browseOpportunities: (token: string, filters: Record<string, string>) => request<BrowsedOpportunity[]>(`/candidates/opportunities?${new URLSearchParams(filters)}`, { headers: { Authorization: `Bearer ${token}` } }),
  removeSavedOpportunity: (jobId: string, token: string) => request<{ removed: boolean }>(`/candidates/opportunities/${jobId}`, { method: "DELETE", headers: { Authorization: `Bearer ${token}` } }),
  candidateDashboard: (token: string) =>
    request<CandidateDashboard>("/candidates/dashboard", {
      headers: { Authorization: `Bearer ${token}` },
    }),
  updateOpportunityStatus: (jobId: string, status: "saved" | "applied" | "viewed", token: string) =>
    request<Opportunity>(`/candidates/opportunities/${jobId}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ status }),
    }),
  evaluateMatches: (jobId: string, token: string) =>
    request<MatchEvaluation>(`/matches/evaluate/${jobId}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    }),
  savedMatches: (jobId: string, token: string) =>
    request<MatchEvaluation>(`/matches/jobs/${jobId}`, { headers: { Authorization: `Bearer ${token}` } }),
  matchGraph: (matchId: string, token: string) =>
    request<MatchGraph>(`/matches/${matchId}/graph`, { headers: { Authorization: `Bearer ${token}` } }),
  adminOverview: (token: string) =>
    request<AdminOverview>("/admin/overview", {
      headers: { Authorization: `Bearer ${token}` },
    }),
  adminJobs: (token: string, filters: AdminJobFilters, offset: number, limit = 11) => {
    const params = new URLSearchParams({ search: filters.search, offset: String(offset), limit: String(limit) });
    if (filters.status) params.set("status", filters.status);
    if (filters.employerId) params.set("employer_id", filters.employerId);
    if (filters.attention) params.set("attention", "true");
    return request<AdminJob[]>(`/admin/jobs?${params}`, { headers: { Authorization: `Bearer ${token}` } });
  },
  adminRecruiters: (token: string, search: string, offset: number, limit = 6) =>
    request<AdminRecruiter[]>(`/admin/recruiters?${new URLSearchParams({ search, offset: String(offset), limit: String(limit) })}`, { headers: { Authorization: `Bearer ${token}` } }),
  oversightSummary: (token: string) =>
    request<OversightSummary>("/admin/recruiters/summary", { headers: { Authorization: `Bearer ${token}` } }),
  currentAccount: (token: string) =>
    request<CurrentAccount>("/auth/me", { headers: { Authorization: `Bearer ${token}` } }),
  adminUsers: (token: string, filters: AdminUserFilters, offset: number) => {
    const params = new URLSearchParams({ search: filters.search, offset: String(offset) });
    if (filters.role) params.set("role", filters.role);
    if (filters.status) params.set("status", filters.status);
    return request<AdminUser[]>(`/admin/users?${params}`, { headers: { Authorization: `Bearer ${token}` } });
  },
  auditLog: (token: string, category: AuditCategory | "" | "overrides", offset: number, limit: number) => {
    const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
    if (category === "overrides") params.set("overrides", "true");
    else if (category) params.set("category", category);
    return request<AuditEvent[]>(`/admin/activity?${params}`, { headers: { Authorization: `Bearer ${token}` } });
  },
  recruiterPipeline: (token: string) => request<RecruiterPipeline>("/jobs/mine/pipeline", { headers: { Authorization: `Bearer ${token}` } }),
  hiringFlow: (jobId: string, token: string) => request<HiringFlow>(`/jobs/${jobId}/hiring`, { headers: { Authorization: `Bearer ${token}` } }),
  advanceApplications: (jobId: string, applicationIds: string[], status: RecruiterStatus, token: string, overrideReason?: string) =>
    request<HiringFlow>(`/jobs/${jobId}/hiring/advance`, { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ application_ids: applicationIds, status, override_reason: overrideReason || null }) }),
  completeHiring: (jobId: string, closePosting: boolean, token: string) =>
    request<HiringFlow>(`/jobs/${jobId}/hiring/complete`, { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ close_posting: closePosting }) }),
  simulateHiring: (jobId: string, topN: number, interviewCount: number, token: string) =>
    request<HiringSimulation>(`/jobs/${jobId}/hiring/simulate`, { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ top_n: topN, interview_count: interviewCount }) }),
  undoHiringSimulation: (jobId: string, token: string) =>
    request<HiringFlow>(`/jobs/${jobId}/hiring/simulate/undo`, { method: "POST", headers: { Authorization: `Bearer ${token}` } }),
  filledRoles: (token: string) => request<FilledRole[]>("/jobs/mine/filled", { headers: { Authorization: `Bearer ${token}` } }),
  endEmployment: (jobId: string, applicationId: string, reason: EmploymentEndReason, lastDay: string, token: string) =>
    request<EmploymentEnd>(`/jobs/${jobId}/applications/${applicationId}/employment-end`, { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ reason, last_day: lastDay }) }),
  undoEmploymentEnd: (jobId: string, applicationId: string, token: string) =>
    request<{ removed: boolean }>(`/jobs/${jobId}/applications/${applicationId}/employment-end`, { method: "DELETE", headers: { Authorization: `Bearer ${token}` } }),
  endMyEmployment: (applicationId: string, reason: EmploymentEndReason, lastDay: string, token: string) =>
    request<EmploymentEnd>(`/candidates/me/applications/${applicationId}/employment-end`, { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ reason, last_day: lastDay }) }),
  undoMyEmploymentEnd: (applicationId: string, token: string) =>
    request<{ removed: boolean }>(`/candidates/me/applications/${applicationId}/employment-end`, { method: "DELETE", headers: { Authorization: `Bearer ${token}` } }),
  setAccountActive: (token: string, userId: string, isActive: boolean) =>
    request<AdminUser>(`/admin/users/${userId}`, {
      method: "PATCH", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ is_active: isActive }),
    }),
  setJobStatus: (token: string, jobId: string, status: "open" | "closed") =>
    request<AdminOverview["recent_jobs"][number]>(`/admin/jobs/${jobId}`, {
      method: "PATCH", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ status }),
    }),
};
