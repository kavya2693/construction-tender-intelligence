import type { ReactNode } from "react";
import { ApiError } from "../api";
import { humanise } from "../format";

const ICON: Record<string, string> = {
  pass: "M3 8.5l3 3 7-7",
  fail: "M4 4l8 8M12 4l-8 8",
  unknown: "M6 6a2 2 0 1 1 3 1.7c-.6.4-1 .8-1 1.6M8 12v.01",
  conflicting: "M8 3v6M8 12v.01M2.5 13.5L8 2.5l5.5 11z",
};

const GROUP: Record<string, keyof typeof ICON> = {
  pass: "pass", eligible: "pass", approved: "pass", ok: "pass", complete: "pass",
  fail: "fail", ineligible: "fail", rejected: "fail", failed: "fail", error: "fail", critical: "fail",
  unknown: "unknown", conditional: "unknown", warning: "unknown", paused: "unknown", pending: "unknown", awaiting_approval: "unknown",
  conflicting: "conflicting", stale: "conflicting", escalate: "conflicting", clarification_requested: "conflicting",
};

export function StateIcon({ state }: { state: string }) {
  const g = GROUP[state];
  if (!g) return null;
  return (
    <svg width="12" height="12" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d={ICON[g]} />
    </svg>
  );
}

export function State({ value, label }: { value: string; label?: string }) {
  return (
    <span className={`state ${GROUP[value] ? value : "neutral"} ${value}`}>
      <StateIcon state={value} />
      {label ?? humanise(value)}
    </span>
  );
}

export function Loading({ lines = 3, label = "Loading" }: { lines?: number; label?: string }) {
  return (
    <div role="status" aria-live="polite">
      <span className="sr-only">{label}</span>
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} className="skeleton" style={{ width: `${90 - i * 12}%` }} />
      ))}
    </div>
  );
}

export function ErrorNotice({ error, retry }: { error: Error; retry?: () => void }) {
  const status = error instanceof ApiError ? error.status : undefined;
  const hint =
    status === undefined || status >= 500
      ? "The backend did not respond as expected. Check that the API is running on port 8101."
      : status === 403
        ? "Your demo role cannot perform this action. Switch role in the top bar."
        : status === 404
          ? "This item does not exist in the selected tender."
          : undefined;
  return (
    <div className="notice error" role="alert">
      <strong>{error.message}</strong>
      {hint && <div className="small">{hint}</div>}
      {retry && (
        <div style={{ marginTop: "0.4rem" }}>
          <button onClick={retry}>Try again</button>
        </div>
      )}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function PageHead({ title, intro, actions }: { title: string; intro?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {intro && <p>{intro}</p>}
      </div>
      {actions && <div className="row">{actions}</div>}
    </div>
  );
}
