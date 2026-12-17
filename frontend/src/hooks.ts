import { useApi } from "./api";
import { useTender } from "./App";
import type { Evaluation } from "./types";

export interface EvaluationResponse {
  version: number;
  hash: string;
  evaluation: Evaluation;
}

export function useEvaluation() {
  const { tenderId, tick } = useTender();
  return useApi<EvaluationResponse>(`/tenders/${tenderId}/evaluation`, [tick]);
}
