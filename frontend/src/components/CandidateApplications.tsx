import { useEffect, useState } from "react";
import { BadgeCheck, ClipboardList, DoorOpen, RefreshCw, RotateCcw, Undo2 } from "lucide-react";
import { api, type CandidateApplication, type EmploymentEnd } from "../lib/api";
import { EmploymentEndDialog, describeEnd, type EmploymentEndTarget } from "./EmploymentEndDialog";
import { ADMIN_PAGE_SIZE as PAGE_SIZE, ListPagination } from "./ListPagination";
import { PIPELINE_STAGES, STAGE_LABELS } from "./Insights";

// Stages a candidate can still opt out of; hired and rejected outcomes are final.
const withdrawable = new Set(["submitted", "reviewing", "shortlisted", "interviewed"]);

function ApplicationProgress({ application }: { application: CandidateApplication }) {
  const { status } = application;
  const reached = PIPELINE_STAGES.indexOf(status as typeof PIPELINE_STAGES[number]);
  const ended = status === "rejected" || status === "withdrawn";
  // A hire that has since ended keeps every stage done and adds where it went next.
  const left = status === "hired" && !!application.employment_end;
  const current = (index: number) => !ended && !left && index === reached;
  return <ol className={`application-progress ${ended ? "is-ended" : ""}`} aria-label={`Application progress: ${left ? "Left the job" : STAGE_LABELS[status]}`}>
    {PIPELINE_STAGES.map((stage, index) => <li key={stage} className={!ended && (index < reached || (left && index === reached)) ? "is-done" : current(index) ? "is-current" : ""} aria-current={current(index) ? "step" : undefined}><i aria-hidden="true" /><span>{stage === "submitted" ? "Applied" : STAGE_LABELS[stage]}</span></li>)}
    {ended && <li className="is-exit"><i aria-hidden="true" /><span>{STAGE_LABELS[status]}</span></li>}
    {left && <li className="is-left"><i aria-hidden="true" /><span>Left</span></li>}
  </ol>;
}

/** Where a hire stands now: still in the job, with the way to record leaving, or how and when it ended. */
function HireStatus({ application, busy, onLeave, onUndo }: { application: CandidateApplication; busy: boolean; onLeave: () => void; onUndo: () => void }) {
  const end = application.employment_end;
  if (!end) return <div className="employment-state"><strong className="workflow-status-label hired"><BadgeCheck size={16} aria-hidden="true" />Hired</strong><button className="secondary-button" disabled={busy} onClick={onLeave}><DoorOpen size={16} />I've left this job</button></div>;
  return <div className="employment-state is-left">
    <strong className="workflow-status-label left">Left this job</strong>
    <small>{describeEnd(end, "candidate")}{end.recorded_by === "recruiter" ? `. Recorded by ${application.company_name}` : ""}</small>
    {end.recorded_by === "candidate" && <button className="text-button" disabled={busy} onClick={onUndo}><Undo2 size={14} />Undo, I still work here</button>}
  </div>;
}

export function CandidateApplications({ onEmploymentChange }: { onEmploymentChange?: () => void }) {
  const [applications, setApplications] = useState<CandidateApplication[]>([]);
  const [leaving, setLeaving] = useState<EmploymentEndTarget | null>(null);
  const [offset, setOffset] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    setLoading(true); setError(null);
    void api.myApplications(localStorage.getItem("jobbridge_token") ?? "", offset, PAGE_SIZE + 1)
      .then((data) => { if (active) setApplications(data); })
      .catch((reason: Error) => { if (active) { setError(reason.message); setApplications([]); } })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [offset, refresh]);
  const withdraw = async (application: CandidateApplication) => {
    if (busy || !window.confirm(`Withdraw your application for ${application.job_title} at ${application.company_name}? You can register interest again later while the posting is open.`)) return;
    setBusy(application.application_id); setError(null); setNotice(null);
    try {
      const updated = await api.withdrawApplication(application.application_id, localStorage.getItem("jobbridge_token") ?? "");
      setApplications((items) => items.map((item) => item.application_id === updated.application_id ? { ...item, ...updated } : item));
      setNotice(`Application for ${application.job_title} withdrawn.`);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not withdraw the application."); }
    finally { setBusy(null); }
  };
  const setEnd = (applicationId: string, end: EmploymentEnd | null) => setApplications((items) => items.map((item) => item.application_id === applicationId ? { ...item, employment_end: end } : item));
  const leave = (application: CandidateApplication) => setLeaving({
    side: "candidate", jobTitle: application.job_title, company: application.company_name, person: "", hiredAt: application.updated_at,
    save: async (reason, lastDay) => {
      const end = await api.endMyEmployment(application.application_id, reason, lastDay, localStorage.getItem("jobbridge_token") ?? "");
      setEnd(application.application_id, end); setError(null);
      setNotice(`Your dashboard now shows that you left ${application.job_title} at ${application.company_name}.`);
      onEmploymentChange?.();
    },
  });
  const undoLeave = async (application: CandidateApplication) => {
    if (busy) return;
    setBusy(application.application_id); setError(null); setNotice(null);
    try {
      await api.undoMyEmploymentEnd(application.application_id, localStorage.getItem("jobbridge_token") ?? "");
      setEnd(application.application_id, null);
      setNotice(`You are shown as employed at ${application.company_name} again.`);
      onEmploymentChange?.();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not undo this."); }
    finally { setBusy(null); }
  };
  // Registering interest again resubmits a withdrawn application while the posting is open.
  const reapply = async (application: CandidateApplication) => {
    if (busy) return;
    setBusy(application.application_id); setError(null); setNotice(null);
    try {
      await api.updateOpportunityStatus(application.job_id, "applied", localStorage.getItem("jobbridge_token") ?? "");
      setNotice(`Application for ${application.job_title} submitted again.`);
      setRefresh((value) => value + 1);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not apply again."); }
    finally { setBusy(null); }
  };
  return <section className="data-section" aria-label="My applications">
    <div className="page-heading"><h2 className="section-heading"><ClipboardList size={19} />My applications</h2><button className="secondary-button" disabled={loading || busy !== null} onClick={() => setRefresh((value) => value + 1)}><RefreshCw size={16} />Refresh applications</button></div>
    {error && <p className="notice error" role="alert">{error}</p>}{notice && <p className="notice" role="status">{notice}</p>}
    {loading ? <p role="status">Loading applications...</p> : <div className="workflow-list">{applications.slice(0, PAGE_SIZE).map((application) => <article className="workflow-row" key={application.application_id} aria-label={application.job_title}>
      <div className="workflow-identity"><h3>{application.job_title}</h3><p>{application.company_name} / {application.job_location || "Location not specified"}</p><p>Applied {new Date(application.created_at).toLocaleDateString()} / Updated {new Date(application.updated_at).toLocaleString()}</p><p>Job posting: {application.job_status}</p><ApplicationProgress application={application} /></div>{application.status === "hired" ? <HireStatus application={application} busy={busy !== null} onLeave={() => leave(application)} onUndo={() => void undoLeave(application)} /> : <strong className={`workflow-status-label ${application.status}`}>{application.status === "interviewed" ? "Interview completed" : application.status}</strong>}{withdrawable.has(application.status) && <button className="secondary-button" disabled={busy !== null} onClick={() => void withdraw(application)}><Undo2 size={16} />Withdraw application</button>}{application.status === "withdrawn" && application.job_status === "open" && <button className="secondary-button" disabled={busy !== null} onClick={() => void reapply(application)}><RotateCcw size={16} />Apply again</button>}
    </article>)}{!applications.length && <p role="status">{error ? "Applications unavailable" : "No applications yet"}</p>}</div>}
    <ListPagination label="applications" offset={offset} hasNext={applications.length > PAGE_SIZE} disabled={loading || busy !== null} onChange={setOffset} />
    <EmploymentEndDialog target={leaving} onClose={() => setLeaving(null)} />
  </section>;
}