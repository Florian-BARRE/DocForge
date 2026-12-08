// ====== Code Summary ======
// The job's item-failure warning — the `JobItemFailures` mirror of the backend model (items a
// fail-soft stage absorbed: its provider calls failed, the item kept no value) and its display
// helpers: the chip label "65/104 items failed" and one plain sentence per stage with its causes in
// words. Pure functions over the served data; categories are the backend's closed public set.

/** The items one stage's fail-soft terminal absorbed. */
export interface StageItemFailures {
  /** The stage (its node id, e.g. `meta_chunk_loop`). */
  stage: string;
  items: number;
  failed: number;
  /** The failures by public category (e.g. `timeout`, `output_truncated`). */
  by_category: Record<string, number>;
  /** The failures by exception class name — read_technical callers only. */
  by_error_type?: Record<string, number> | null;
}

/** The job's warning: the items its fail-soft stages absorbed, in total and per stage. */
export interface JobItemFailures {
  items: number;
  failed: number;
  stages: StageItemFailures[];
}

/** Plain words for a category; an unknown one falls back to its code with spaces. */
const CATEGORY_WORDS: Record<string, string> = {
  timeout: "timed out",
  output_truncated: "answer cut at max tokens",
  output_repetition: "answer kept repeating",
  invalid_output: "unreadable answer",
  provider_busy: "provider busy or 5xx",
  provider_unreachable: "provider unreachable",
  provider_auth_failed: "credentials refused",
  internal: "other error",
};

/** The chip label: "65/104 items failed". */
export function itemFailuresLabel(failures: JobItemFailures): string {
  return `${failures.failed}/${failures.items} items failed`;
}

/** One sentence per stage: "meta_chunk_loop: 65 of 104 items kept no value — timed out 30, …". */
export function itemFailuresSentences(failures: JobItemFailures): string[] {
  return failures.stages.map((stage) => {
    const causes = Object.entries(stage.by_category)
      .sort(([, a], [, b]) => b - a)
      .map(([category, count]) => `${CATEGORY_WORDS[category] ?? category.replaceAll("_", " ")} ${count}`)
      .join(", ");
    return `${stage.stage}: ${stage.failed} of ${stage.items} items kept no value${causes ? ` — ${causes}` : ""}.`;
  });
}
