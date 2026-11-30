import { useEffect, useState } from "react";
import { BadgeCheck, CircleAlert, DoorOpen, RefreshCw, RotateCcw, Target, Undo2 } from "lucide-react";
import { Link } from "react-router-dom";
import { EmploymentEndDialog, describeEnd, type EmploymentEndTarget } from "../components/EmploymentEndDialog";
import { api, type FilledRole } from "../lib/api";

type Hire = FilledRole["hires"][number];

const percent = (score: number | null) => score === null ? "No score" : `${Math.round(Math.max(0, Math.min(1, score)) * 100)}% match`;

function median(values: number[]): number | null {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : Math.round((sorted[middle - 1] + sorted[middle]) / 2);
}

export function FilledRolesPage() {
  const [roles, setRoles] = useState<FilledRole[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [ending, setEnding] = useState<EmploymentEndTarget | null>(null);
  const [refresh, setRefresh] = useState(0);
  const token = () => localStorage.getItem("jobbridge_token") ?? "";
  useEffect(() => {
    let active = true;
    setError(null);
    void api.filledRoles(token()).then((items) => { if (active) setRoles(items); }).catch((reason: Error) => { if (active) { setError(reason.message); setRoles([]); } });
    return () => { active = false; };
  }, [refresh]);
  const undo = async (role: FilledRole) => {
    if (busy || !window.confirm(`Undo the simulated hire for ${role.title}? Applicants go back to where they were and the posting reopens.`)) return;
    setBusy(role.job_id); setError(null);
    try { await api.undoHiringSimulation(role.job_id, token()); setRefresh((value) => value + 1); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not undo the simulation."); }
    finally { setBusy(null); }
  };
  const endHire = (role: FilledRole, hire: Hire) => setEnding({
    side: "recruiter", jobTitle: role.title, company: "", person: hire.candidate_name, hiredAt: hire.hired_at,
    save: async (reason, lastDay) => {
      await api.endEmployment(role.job_id, hire.application_id, reason, lastDay, token());
      setError(null); setNotice(`${hire.candidate_name} is now shown as having left ${role.title}.`);
      setRefresh((value) => value + 1);
    },
  });
  const act = async (key: string, run: () => Promise<unknown>, done: string, failed: string) => {
    if (busy) return;
    setBusy(key); setError(null); setNotice(null);
    try { await run(); setNotice(done); setRefresh((value) => value + 1); }
    catch (reason) { setError(reason instanceof Error ? reason.message : failed); }
    finally { setBusy(null); }
  };
  const undoEnd = (role: FilledRole, hire: Hire) => act(hire.application_id, () => api.undoEmploymentEnd(role.job_id, hire.application_id, token()), `${hire.candidate_name} is shown in ${role.title} again.`, "Could not undo this.");
  const reopen = (role: FilledRole) => act(role.job_id, () => api.changeOwnJobStatus(role.job_id, "open", token()), `${role.title} is open for applications again.`, "Could not reopen the posting.");
  const hires = (roles ?? []).flatMap((role) => role.hires);
  const left = hires.filter((hire) => hire.employment_end).length;
  const real = hires.filter((hire) => !hire.simulated);
  const days = median(real.flatMap((hire) => hire.days_to_fill === null ? [] : [hire.days_to_fill]));
  const tiles: Array<[string, number | string, string]> = [
    ["Roles filled", roles?.length ?? "—", `${hires.length} ${hires.length === 1 ? "person" : "people"} hired${left ? `, ${left} since left` : ""}`],
    ["Real hires", real.length, "through your own decisions"],
    ["Simulated hires", hires.length - real.length, "demo runs, can be undone"],
    ["Median days to fill", days ?? "—", "real hires only"],
  ];
  return <main className="studio-page">
    <div className="page-heading"><div><p className="eyebrow">Filled roles</p><h1>Every seat that found someone.</h1><p>Roles with a hire, who got the job and how long it took.</p></div><div className="workflow-actions"><button className="secondary-button" disabled={roles === null} onClick={() => setRefresh((value) => value + 1)}><RefreshCw size={16} />Refresh</button></div></div>
    {error && <p className="notice error" role="alert"><CircleAlert size={18} />{error}</p>}{notice && <p className="notice" role="status">{notice}</p>}
    <div className="kpi-grid recruiter-kpis" aria-label="Filled role summary">{tiles.map(([label, value, detail]) => <article className="kpi-tile" key={label}><span>{label}</span><strong>{value}</strong><small>{detail}</small></article>)}</div>
    {roles === null ? <div className="empty-state" role="status"><RefreshCw size={26} className="animate-spin" /><h2>Loading filled roles</h2></div>
      : !roles.length ? <div className="empty-state"><BadgeCheck size={30} /><h2>No roles filled yet.</h2><p>Evaluate a role, take it through the hiring flow or run a simulation, and it appears here.</p><Link to="/matches" className="primary-button"><Target size={16} />Open match analysis</Link></div>
      : <section className="filled-list" aria-label="Filled roles">{roles.map((role) => <article className="filled-row" key={role.job_id} aria-label={role.title}>
        <div className="filled-role"><h2>{role.title}</h2><p>{role.location || "Remote"} / {role.applicants_total} {role.applicants_total === 1 ? "applicant" : "applicants"} / <span className={`admin-job-status ${role.job_status}`}>{role.job_status}</span></p></div>
        <ul className="filled-hires">{role.hires.map((hire) => <li key={hire.application_id} className={hire.employment_end ? "has-left" : ""}>
          <span className={`hired-stamp ${hire.simulated ? "is-simulated" : hire.employment_end ? "is-left" : ""}`}>{hire.simulated ? "Simulated" : hire.employment_end ? "Left" : "Hired"}</span>
          <div><strong>{hire.candidate_name}</strong><small>{percent(hire.final_score)} / hired {new Date(hire.hired_at).toLocaleDateString()}{hire.days_to_fill === null || hire.simulated ? "" : ` / ${hire.days_to_fill} ${hire.days_to_fill === 1 ? "day" : "days"} to fill`}</small>
            {hire.employment_end && <small className="employment-end-line">{describeEnd(hire.employment_end, "recruiter")}{hire.employment_end.recorded_by === "candidate" ? ", as reported by the candidate" : ""}</small>}</div>
          {!hire.simulated && !hire.employment_end && <button className="text-button" disabled={busy !== null} onClick={() => endHire(role, hire)}><DoorOpen size={14} />End employment</button>}
          {hire.employment_end?.recorded_by === "recruiter" && <button className="text-button" disabled={busy !== null} onClick={() => void undoEnd(role, hire)}><Undo2 size={14} />Undo</button>}
        </li>)}</ul>
        <div className="workflow-actions"><Link className="secondary-button" to={`/matches?job=${role.job_id}`}><Target size={16} />Match analysis</Link>{role.hires.some((hire) => hire.simulated) && <button className="secondary-button" disabled={busy !== null} onClick={() => void undo(role)}><RotateCcw size={16} />Undo simulation</button>}{role.job_status === "closed" && role.hires.every((hire) => hire.employment_end) && <button className="secondary-button" disabled={busy !== null} onClick={() => void reopen(role)}><RefreshCw size={16} />Reopen posting</button>}</div>
      </article>)}</section>}
    <EmploymentEndDialog target={ending} onClose={() => setEnding(null)} />
  </main>;
}
