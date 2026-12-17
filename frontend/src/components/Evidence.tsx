import { createContext, useContext } from "react";
import { evidenceLabel } from "../format";
import type { EvidenceRef } from "../types";

export interface ViewerTarget {
  documentId: string;
  evidence?: EvidenceRef;
}

export const ViewerContext = createContext<(t: ViewerTarget) => void>(() => undefined);

export function useOpenDocument() {
  return useContext(ViewerContext);
}

export function Cite({ evidence }: { evidence: EvidenceRef }) {
  const open = useOpenDocument();
  if (evidence.kind === "derived" || !evidence.document_id) return <span className="tag">derived</span>;
  const label = evidenceLabel(evidence);
  return (
    <button
      type="button"
      className="cite"
      title={evidence.excerpt ? `${label}\n"${evidence.excerpt}"` : label}
      aria-label={`Open source: ${label}`}
      onClick={() => open({ documentId: evidence.document_id, evidence })}
    >
      {label}
    </button>
  );
}

export function Cites({ evidence, max = 3 }: { evidence: EvidenceRef[]; max?: number }) {
  if (!evidence?.length) return <span className="muted small">no source</span>;
  const seen = new Set<string>();
  const unique = evidence.filter((e) => {
    const k = evidenceLabel(e);
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
  return (
    <span className="cites">
      {unique.slice(0, max).map((e, i) => (
        <Cite key={i} evidence={e} />
      ))}
      {unique.length > max && <span className="muted small">+{unique.length - max}</span>}
    </span>
  );
}
