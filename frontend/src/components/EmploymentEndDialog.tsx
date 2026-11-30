import { useEffect, useRef, useState } from "react";
import { DoorOpen, X } from "lucide-react";
import type { EmploymentEnd, EmploymentEndReason } from "../lib/api";

type Side = EmploymentEnd["recorded_by"];

export type EmploymentEndTarget = {
  side: Side;
  jobTitle: string;
  /** Shown to the candidate: who will see the change. */
  company: string;
  /** Shown to the recruiter: who held the job. */
  person: string;
  hiredAt: string;
  save: (reason: EmploymentEndReason, lastDay: string) => Promise<void>;
};

/** A calendar date in the viewer's own time zone, as YYYY-MM-DD. */
export function localDate(value: Date | string = new Date()) {
  const date = new Date(value);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

/** "You resigned, last day 28 Nov 2026" for the candidate; "Let go, last day 28 Nov 2026" for the employer. */
export function describeEnd(end: EmploymentEnd, viewer: Side) {
  const day = new Date(`${end.last_day}T00:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  const how = viewer === "candidate" ? (end.reason === "resigned" ? "You resigned" : "You were let go") : end.reason === "resigned" ? "Resigned" : "Let go";
  return `${how}, last day ${day}`;
}

const CHOICES: Record<Side, (person: string) => Array<{ value: EmploymentEndReason; title: string; detail: string }>> = {
  candidate: () => [
    { value: "resigned", title: "I resigned", detail: "You chose to leave." },
    { value: "dismissed", title: "I was let go", detail: "The employer ended your job." },
  ],
  recruiter: (person) => [
    { value: "resigned", title: "They resigned", detail: `${person} chose to leave.` },
    { value: "dismissed", title: "We let them go", detail: "You ended their employment." },
  ],
};

/** Records that a hire has ended. Either side can record it; only the side that did can undo it. */
export function EmploymentEndDialog({ target, onClose }: { target: EmploymentEndTarget | null; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [reason, setReason] = useState<EmploymentEndReason | null>(null);
  const [lastDay, setLastDay] = useState(localDate());
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (target) { setReason(null); setLastDay(localDate()); setError(null); dialog.current?.showModal(); } else dialog.current?.close();
  }, [target]);
  const close = () => { if (!saving) onClose(); };
  const submit = async (event: React.SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!target || !reason || !lastDay || saving) return;
    setSaving(true); setError(null);
    try { await target.save(reason, lastDay); onClose(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "Could not save this. Try again."); }
    finally { setSaving(false); }
  };
  const candidate = target?.side === "candidate";
  return <dialog className="admin-dialog employment-end-dialog" ref={dialog} onCancel={(event) => { event.preventDefault(); close(); }} aria-labelledby="employment-end-title">
    {target && <form onSubmit={(event) => void submit(event)}>
      <div className="page-heading"><h2 id="employment-end-title"><DoorOpen size={19} />{candidate ? `Left ${target.jobTitle}?` : `End ${target.person}'s employment`}</h2><button type="button" className="icon-button" aria-label="Cancel" title="Cancel" disabled={saving} onClick={close}><X size={18} /></button></div>
      <p className="override-lead">{candidate ? `${target.company} will see this on their filled roles, and your dashboard will stop showing you as employed there.` : `${target.person} will see this on their dashboard. The role stays in your filled roles, marked with the day they left.`}</p>
      <fieldset className="end-choices">
        <legend>How did it end?</legend>
        <div className="end-choice-grid">{CHOICES[target.side](target.person).map((choice) => <label key={choice.value} className="end-choice">
          <input type="radio" name="employment-end-reason" value={choice.value} checked={reason === choice.value} onChange={() => setReason(choice.value)} required />
          <span><strong>{choice.title}</strong><small>{choice.detail}</small></span>
        </label>)}</div>
      </fieldset>
      <label className="studio-field">Last working day<input type="date" value={lastDay} min={localDate(target.hiredAt)} max={localDate()} onChange={(event) => setLastDay(event.target.value)} required /></label>
      {error && <p className="notice error" role="alert">{error}</p>}
      <p className="override-note">Recorded by mistake? You can undo it {candidate ? "from My applications" : "from this page"}. If {candidate ? "the employer" : target.person} records it first, only they can change it.</p>
      <div className="workflow-actions"><button type="submit" className="primary-button" disabled={!reason || !lastDay || saving}>{saving ? "Saving..." : candidate ? "Update my dashboard" : "End employment"}</button><button type="button" className="secondary-button" disabled={saving} onClick={close}>Cancel</button></div>
    </form>}
  </dialog>;
}
