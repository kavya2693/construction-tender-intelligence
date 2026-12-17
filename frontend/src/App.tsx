import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { getDemoUser, setDemoUser, useApi } from "./api";
import { ErrorNotice, Loading } from "./components/common";
import { DocumentViewer } from "./components/DocumentViewer";
import { ViewerContext, type ViewerTarget } from "./components/Evidence";
import type { DemoUser, SystemInfo, TenderListItem, TenderOverview } from "./types";
import { Approvals } from "./views/Approvals";
import { Clarifications } from "./views/Clarifications";
import { Comparison } from "./views/Comparison";
import { Costs } from "./views/Costs";
import { Documents } from "./views/Documents";
import { EvaluationResults } from "./views/EvaluationResults";
import { Investigation } from "./views/Investigation";
import { Overview } from "./views/Overview";
import { Scenarios } from "./views/Scenarios";

export const VIEWS = [
  { id: "overview", label: "Overview" },
  { id: "documents", label: "Documents" },
  { id: "comparison", label: "Supplier comparison" },
  { id: "costs", label: "Costs" },
  { id: "investigation", label: "Contract and investigation" },
  { id: "clarifications", label: "Clarifications and amendments" },
  { id: "scenarios", label: "Scenarios" },
  { id: "approvals", label: "Approvals and exports" },
  { id: "evaluation", label: "Evaluation results" },
] as const;
export type ViewId = (typeof VIEWS)[number]["id"];

export interface TenderContextValue {
  tenderId: string;
  tender: TenderOverview;
  user: DemoUser | undefined;
  system: SystemInfo | undefined;
  /** Bumped after any change so every view refetches against the new tender version. */
  tick: number;
  refresh: () => void;
  go: (view: ViewId) => void;
}

export const TenderContext = createContext<TenderContextValue | null>(null);

export function useTender(): TenderContextValue {
  const ctx = useContext(TenderContext);
  if (!ctx) throw new Error("TenderContext missing");
  return ctx;
}

function parseHash(): { tenderId?: string; view: ViewId } {
  const [, tenderId, view] = window.location.hash.replace(/^#/, "").split("/");
  const v = VIEWS.find((x) => x.id === view)?.id ?? "overview";
  return { tenderId: tenderId || undefined, view: v };
}

export default function App() {
  const [route, setRoute] = useState(parseHash);
  const [user, setUser] = useState(getDemoUser());
  const [tick, setTick] = useState(0);
  const [viewer, setViewer] = useState<ViewerTarget | null>(null);
  const tenders = useApi<TenderListItem[]>("/tenders", [tick]);
  const system = useApi<SystemInfo>("/system", [tick]);

  useEffect(() => {
    const onHash = () => setRoute(parseHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const tenderId = route.tenderId ?? tenders.data?.[0]?.id;
  const overview = useApi<TenderOverview>(tenderId ? `/tenders/${tenderId}` : null, [tick]);
  const refresh = useCallback(() => setTick((t) => t + 1), []);
  const closeViewer = useCallback(() => setViewer(null), []);
  const go = useCallback((view: ViewId) => tenderId && (window.location.hash = `/${tenderId}/${view}`), [tenderId]);
  const demoUser = system.data?.demo_users.find((u) => u.username === user);

  const ctx = useMemo<TenderContextValue | null>(
    () => (tenderId && overview.data ? { tenderId, tender: overview.data, user: demoUser, system: system.data, tick, refresh, go } : null),
    [tenderId, overview.data, demoUser, system.data, tick, refresh, go],
  );

  const mode = system.data?.settings.app_mode ?? "offline";
  const latest = overview.data?.latest_run;

  return (
    <ViewerContext.Provider value={setViewer}>
      <a href="#main" className="skip-link" onClick={(e) => { e.preventDefault(); document.getElementById("main")?.focus(); }}>
        Skip to content
      </a>
      <div className="shell">
        <header className="topbar">
          <div className="brand">
            Tender Intelligence <span>· procurement decision support</span>
          </div>
          {tenders.data && tenders.data.length > 0 && (
            <label>
              Tender
              <select value={tenderId} onChange={(e) => (window.location.hash = `/${e.target.value}/${route.view}`)}>
                {tenders.data.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.ref ?? t.id.slice(0, 8)} · {t.title}
                  </option>
                ))}
              </select>
            </label>
          )}
          <span className="spacer" />
          {overview.data?.synthetic && <span className="tag synthetic">Synthetic data</span>}
          <span className={`tag mode-${mode}`} title="Model mode for investigations">
            Mode: {mode}
          </span>
          <label>
            Demo role
            <select
              value={user}
              onChange={(e) => {
                setDemoUser(e.target.value);
                setUser(e.target.value);
                refresh();
              }}
              aria-describedby="role-note"
            >
              {(system.data?.demo_users ?? []).map((u) => (
                <option key={u.username} value={u.username}>
                  {u.display}
                </option>
              ))}
            </select>
          </label>
          <span id="role-note" className="sr-only">
            Demo roles are for demonstration and are not authentication.
          </span>
        </header>
        {overview.data && (
          <div className="provenance" aria-label="Data provenance">
            <span>
              Tender <b>{overview.data.ref}</b> version <b>{overview.data.version}</b>
            </span>
            <span>
              Documents <b>{overview.data.documents.active}</b> active, {overview.data.documents.superseded} superseded
            </span>
            {latest && (
              <span>
                Latest run <b>{latest.status.replace(/_/g, " ")}</b>
                {latest.stale ? " (stale)" : ""} on version {latest.tender_version}
                {latest.recommendation_hash ? <> · hash <code>{latest.recommendation_hash.slice(0, 12)}</code></> : null}
              </span>
            )}
            <span>Retrieval {system.data?.retrieval ?? "-"}</span>
            <span>Demo roles are not authentication</span>
          </div>
        )}
        <nav className="sidebar" aria-label="Sections">
          <ol>
            {VIEWS.map((v) => (
              <li key={v.id}>
                <a href={tenderId ? `#/${tenderId}/${v.id}` : "#"} aria-current={route.view === v.id ? "page" : undefined}>
                  {v.label}
                </a>
              </li>
            ))}
          </ol>
        </nav>
        <main id="main" tabIndex={-1}>
          {(tenders.loading || overview.loading) && !ctx && <Loading lines={5} label="Loading tender" />}
          {tenders.error && <ErrorNotice error={tenders.error} retry={tenders.reload} />}
          {overview.error && <ErrorNotice error={overview.error} retry={overview.reload} />}
          {tenders.data && tenders.data.length === 0 && (
            <div className="empty">
              No tenders yet. Seed the synthetic elevator tender with <code>tender-intel seed</code>, or create a tender through the API and upload its documents.
            </div>
          )}
          {ctx && (
            <TenderContext.Provider value={ctx}>
              {route.view === "overview" && <Overview />}
              {route.view === "documents" && <Documents />}
              {route.view === "comparison" && <Comparison />}
              {route.view === "costs" && <Costs />}
              {route.view === "investigation" && <Investigation />}
              {route.view === "clarifications" && <Clarifications />}
              {route.view === "scenarios" && <Scenarios />}
              {route.view === "approvals" && <Approvals />}
              {route.view === "evaluation" && <EvaluationResults />}
              {viewer && (
                <DocumentViewer
                  key={viewer.documentId + (viewer.evidence ? JSON.stringify(viewer.evidence) : "")}
                  tenderId={ctx.tenderId}
                  documentId={viewer.documentId}
                  evidence={viewer.evidence}
                  onClose={closeViewer}
                  onNavigate={(id) => setViewer({ documentId: id })}
                />
              )}
            </TenderContext.Provider>
          )}
        </main>
      </div>
    </ViewerContext.Provider>
  );
}
