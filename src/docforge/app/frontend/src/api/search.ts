// ====== Code Summary ======
// TypeScript mirror of the collection search REST contract + its typed client. Shapes copied
// verbatim from the backend's SearchRequest/SearchResponse Pydantic models — nothing invented.

import { apiFetch, HttpError, jsonInit } from "./http";
import { formatResumeAt } from "./jobs";

const BASE = "/api/v1/collections";

export interface SearchTargetModel {
  field: string;
  semantic: boolean;
  lexical: boolean;
}

export interface SearchRequest {
  query: string;
  limit?: number | null;
  filters?: Record<string, unknown> | null;
  search_in?: SearchTargetModel[] | null;
}

/** One source block's location on the page — page + NORMALISED [0,1] bbox — enough to draw a box. */
export interface BlockLocationModel {
  /** Null for a page-less document (no page render) — caught missing by `_contractParity.ts`, 2026-09. */
  page: number | null;
  /** 1-based page number for display (`page` stays 0-based). */
  page_number?: number | null;
  /** Bounding box [x0, y0, x1, y1] normalised to [0, 1]. */
  bbox: number[];
}

export interface SearchHitModel {
  chunk_id: string;
  document_id: string;
  filename?: string | null;
  document_title?: string | null;
  heading_path?: string[];
  metadata?: Record<string, unknown>;
  score: number;
  text: string;
  chunk_index: number;
  token_count: number;
  /** IR block ids the chunk was assembled from (assembly order). */
  block_ids?: string[];
  /** Page of the chunk's primary (leading) block — where to draw the box. Null when unlocated. */
  page?: number | null;
  /** 1-based page number for display (`page` stays 0-based). */
  page_number?: number | null;
  /** The primary block's NORMALISED [0, 1] bounding box. Null when unlocated. */
  bbox?: number[] | null;
  /** Every source block's page + NORMALISED bbox — draw one box per block. */
  block_locations?: BlockLocationModel[];
  /** Retrieval fusion score — present only when the request set `debug: true`. */
  fusion_score?: number | null;
  /** Cross-encoder rerank score — present only with `debug: true` on a reranked hit. */
  rerank_score?: number | null;
}

/** The run's priced search-time LLM spend (query rewrite / HyDE) — mirrors `SearchCostModel`. */
export interface SearchCostModel {
  prompt_tokens: number;
  completion_tokens: number;
  /** Null when a paid call's model has no known rate (tokens still shown, cost reads "—"). */
  cost_usd: number | null;
  call_count: number;
}

/** Actionable note about one filter — a value no document stores, with the closest stored values. */
export interface SearchHint {
  field: string;
  value: unknown;
  message: string;
  suggestions?: string[];
}

export interface SearchResponse {
  query: string;
  hits: SearchHitModel[];
  /** Filter hints; empty/absent when every filter value matched something. */
  hints?: SearchHint[];
  /** What every hit's `score` represents — 'rrf_fusion' (default), 'dbsf_fusion', 'cross_encoder_rerank', 'raw_dense' or 'raw_sparse'. */
  score_kind?: string;
  /** The run's priced paid-LLM spend, or absent/null when the run made no paid call. */
  cost?: SearchCostModel | null;
  debug_info: Record<string, unknown> | null;
}

export function search(collectionId: string, request: SearchRequest): Promise<SearchResponse> {
  return apiFetch(`${BASE}/${collectionId}/search`, jsonInit("POST", request));
}

/** Fleet-wide search operational health, cumulative since the API process started (never
 *  per-collection — mirrors `GET /search/health`). Nulls/zeros before the first search runs. */
export interface SearchHealthSummary {
  total_runs: number;
  error_rate: number;
  p95_latency_ms: number | null;
  zero_result_rate: number;
  avg_hits: number | null;
}

/** Fleet-wide search health — the Overview cockpit's "Search health" tile data. Not scoped under
 *  `/collections` (unlike `search()` above): it aggregates across every collection's search runs. */
export function getSearchHealth(): Promise<SearchHealthSummary> {
  return apiFetch("/api/v1/search/health");
}

// ====== Honest search-failure classification ======
// The search router now distinguishes a PERMANENT config/auth fault from a genuinely TRANSIENT
// overload/timeout (see backend/routers/search/failure_responses.py, SearchFailureResponses) instead of a
// blanket "the embedder is busy, retry shortly". Classify the caught error the same way here so the
// UI never tells a caller to retry a dead endpoint.

export type SearchErrorKind = "config" | "quota" | "overloaded" | "timeout" | "generic";

export interface SearchErrorInfo {
  kind: SearchErrorKind;
  message: string;
}

/** 424 codes naming a permanent provider config/auth fault — never a transient one. */
const CONFIG_ERROR_MESSAGES: Record<string, string> = {
  embedder_unreachable: "Search unavailable — the collection's embedder is unreachable. Fix its provider config.",
  embedder_auth_failed: "Search unavailable — the collection's embedder rejected its credentials. Fix its provider config.",
};

/**
 * Classify a failed `search()` call into a UI-facing kind + message.
 *
 * A 424 `embedder_unreachable`/`embedder_auth_failed` is a permanent config fault (never "retry
 * shortly"); a 503 `provider_quota_exhausted` is a used-up provider quota, named with its model and
 * the local time it resets (`resume_at`), not retryable before then; a 503 `embedder_overloaded` or
 * any other 503 is a genuine transient overload; a 504
 * `search_timeout` (or any 504) is a timeout; anything else falls back to the raw error message.
 *
 * @param error - Whatever the `search()` promise rejected with.
 * @returns The classified kind and a human-readable message to render.
 */
export function classifySearchError(error: unknown, now: Date = new Date()): SearchErrorInfo {
  if (error instanceof HttpError) {
    const code = error.issues[0]?.code;
    if (code && code in CONFIG_ERROR_MESSAGES) {
      return { kind: "config", message: CONFIG_ERROR_MESSAGES[code] };
    }
    if (code === "provider_quota_exhausted") {
      return { kind: "quota", message: quotaMessage(error.detail, now) };
    }
    if (code === "embedder_overloaded" || error.status === 503) {
      return { kind: "overloaded", message: "Search is temporarily degraded — the embedder is overloaded. Retry shortly." };
    }
    if (code === "search_timeout" || error.status === 504) {
      return { kind: "timeout", message: "Search timed out — the run took too long. Retry." };
    }
    return { kind: "generic", message: error.message };
  }
  return { kind: "generic", message: error instanceof Error ? error.message : String(error) };
}

/** "Search unavailable — the provider quota of openweight-embeddings is used up until 14:30." */
function quotaMessage(detail: Record<string, unknown> | null, now: Date): string {
  const scope = detail?.scope && typeof detail.scope === "object" ? (detail.scope as Record<string, unknown>) : {};
  const model = typeof scope.model === "string" ? ` of ${scope.model}` : "";
  const resumeAt = typeof detail?.resume_at === "string" ? detail.resume_at : null;
  const until = resumeAt ? ` until ${formatResumeAt(resumeAt, now)}` : "";
  return `Search unavailable — the provider quota${model} is used up${until}. Retry after it resets.`;
}
