// ====== Code Summary ======
// The humanization layer for every schema-driven form (`SchemaForm`/`SchemaField`): turns a raw
// backend wire name (`job_timeout_seconds`, `do_ocr`) into a human label, and — for the handful of
// fields whose backend `description` leaks an internal name (an env var, "stored blob", a Python
// type) — a rewritten, jargon-free help sentence. Unknown fields still get a readable label via
// `autoHumanizeLabel`'s snake_case → Title Case fallback, so a brand-new backend field is never
// worse than today, even before anyone adds it here. Purely additive: nothing here can change what
// gets submitted, only how the control reads.

/** A human label + a jargon-free help sentence for one wire field name. Both optional — a field can
 *  override just the label (keep the backend's own description) or just the help text. */
interface FieldCopy {
  label?: string;
  help?: string;
}

// Seeded with the collection contract's own fields (the wizard's Identity step) plus the handful of
// cross-cutting config knobs every provider node shares via `TimeoutConfig`/`TimeoutRetryConfig`
// (see shared_libs/public_models/base.py) — the fields a user meets across nearly every stage-rail
// config card. Intentionally partial, not exhaustive: every other field still reads fine through
// the auto-humanized fallback below.
const FIELD_COPY: Record<string, FieldCopy> = {
  // Collection contract (StepIdentity).
  name: { label: "Collection name" },
  supported_formats: {
    label: "Accepted file formats",
    help: "Only files in these formats can be uploaded to this collection.",
  },
  max_file_size_bytes: { label: "Max file size" },
  job_timeout_seconds: {
    label: "Job timeout",
    help: "How long one ingest job may run before it's stopped. Leave unset to use the server default.",
  },
  preset: {
    label: "Starting pipeline",
    help: "A ready-made ingestion recipe, fully customizable afterwards from the Pipeline tab. Every "
      + "recipe but Albert runs on local, free in-stack services out of the box — no paid API calls "
      + "until you opt a provider-hosted stage in. Albert describes figures and fills metadata "
      + "through Albert API: set its API key in the Pipeline tab before ingesting.",
  },

  // Shared timeout/retry mixin — present on almost every provider-hosted node config.
  timeout_seconds: { label: "Request timeout", help: "How long to wait for one provider call before giving up." },
  preflight_timeout_seconds: {
    label: "Reachability check timeout",
    help: "How long the health check waits for this provider to respond before flagging it unreachable.",
  },
  max_retries: { label: "Max retries", help: "How many times to retry a failed call before giving up." },
  retry_backoff_seconds: { label: "Retry delay", help: "How long to wait between retries." },

  // Other very common provider knobs.
  base_url: { label: "Endpoint URL" },
  api_key: { label: "API key" },
  model: { label: "Model" },
  temperature: { label: "Temperature", help: "Higher values make the output more varied; lower values more deterministic." },
  batch_size: { label: "Batch size", help: "How many items are sent to the provider in one call." },
  enabled: { label: "Enabled" },
  do_ocr: { label: "Run OCR", help: "Extract text from scanned pages and images." },
  do_table_structure: { label: "Detect table structure", help: "Recognize table rows/columns instead of reading them as plain text." },

  // Search pipeline — query/normalize + encode/collection node knobs. Sentence case (not the
  // auto-humanized Title Case fallback) to match the rest of the search rail's control labels.
  fold_case: { label: "Fold case" },
  candidate_multiplier: { label: "Candidate multiplier" },
  candidate_floor: { label: "Candidate floor" },
  // The `_seconds` suffix already renders as a unit adornment (humanizeFieldUnit) — repeating
  // "seconds" in the label itself would say it twice.
  axis_timeout_seconds: { label: "Axis timeout" },
  // The hybrid-retrieve node's branch-fusion strategy — the backend's own description (mirrored in
  // shared_libs/pipelines/search/nodes/retrieve/hybrid/core.py) is expert-only prose with no plain
  // lead; this rewrite leads with a one-line plain-English summary before the same technical detail.
  fusion: {
    help: "Default (RRF) works well when dense and lexical results disagree; switch to DBSF to let "
      + "exact keyword hits dominate. RRF (Reciprocal Rank Fusion) merges by rank, agnostic to each "
      + "branch's score scale. DBSF (Distribution-Based Score Fusion) normalises each branch's score "
      + "distribution first, so a confident axis can dominate. Tune per collection to shift the "
      + "semantic ↔ lexical balance.",
  },
};

/** snake_case → "Title Case" — the fallback for any field not curated in `FIELD_COPY` above. */
function autoHumanizeLabel(name: string): string {
  return name
    .replace(/_/g, " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

// A unit is MEANING, not a technical detail — it must render as a visible field adornment, never
// hidden behind "Show technical details". Derived from the backend's own unit-suffixed field
// naming convention (`*_seconds`, `*_bytes`…), so a brand-new timeout/size field gets its unit for
// free, with zero edits here.
const UNIT_SUFFIX_PATTERNS: [RegExp, string][] = [
  [/_seconds$/, "seconds"],
  [/_ms$/, "ms"],
  [/_bytes$/, "bytes"],
  [/_mb$/, "MB"],
  [/_percent$/, "%"],
];

/** The unit adornment a numeric field's control should show next to its input, derived from the
 *  wire field name's own unit suffix — `undefined` for unitless numbers (counts, ratios, scores). */
export function humanizeFieldUnit(name: string): string | undefined {
  return UNIT_SUFFIX_PATTERNS.find(([pattern]) => pattern.test(name))?.[1];
}

// A field whose wire name IS a real credential — masked as `type="password"` in SchemaField so it
// isn't shoulder-surfable on screen. Purely a rendering choice (same input, same value/onChange
// wiring): it does not imply the backend redacts or round-trips the value specially, unlike the
// search pipeline's own `__redacted__` convention (see SearchQueryCard) which is a distinct,
// backend-driven behaviour this generic schema-form does not have.
//
// Exact leaf names only (matched on the whole field name, or after a trailing `_` — e.g. a future
// `basic_auth_password`) — mirrors the backend's own `SECRET_FIELDS` frozenset
// (`shared/libs/pipelines/secret_identity.py`), the ONE definition of "what counts as a secret" across
// every node config (also used server-side to mask outbound blobs / restore on PATCH / redact export
// bundles). No schema flag exposes this over the wire today, so this is a deliberate frontend mirror
// — keep it in lockstep with `SECRET_FIELDS` if that ever changes. A prior *substring* regex
// (`/token/i`) masked `tokenizer_encoding` (Chunk step's tiktoken encoding name, e.g. `cl100k_base` —
// a public identifier, not a secret) as a password field; substring matching is exactly the class of
// bug an exact-leaf allowlist rules out.
const SECRET_LEAF_NAMES = ["api_key", "password"];

/** Whether a wire field name should render as a masked (`type="password"`) control. */
export function isSecretFieldName(name: string): boolean {
  const lower = name.toLowerCase();
  return SECRET_LEAF_NAMES.some((leaf) => lower === leaf || lower.endsWith(`_${leaf}`));
}

/** The label a `SchemaField` should render for a wire field name. */
export function humanizeFieldLabel(name: string): string {
  return FIELD_COPY[name]?.label ?? autoHumanizeLabel(name);
}

/** The help sentence a `SchemaField` should render — the curated rewrite when one exists, otherwise
 *  the backend's own `description` verbatim (falls through to `undefined` when neither exists). */
export function humanizeFieldHelp(name: string, backendDescription?: string): string | undefined {
  return FIELD_COPY[name]?.help ?? backendDescription;
}

// A handful of enum members ARE acronyms (fusion strategies, mostly) — Title Case would mangle them
// into "Rrf"/"Dbsf" instead of the industry-standard all-caps spelling.
const ACRONYM_ENUM_OPTIONS: Record<string, string> = {
  rrf: "RRF",
  dbsf: "DBSF",
};

/** snake_case enum member → "Title Case" display text (or its curated acronym spelling) — the wire
 *  `value` never changes, only the rendered `<option>` label, so a raw backend literal
 *  (`digital_born`, `keyword_list`) never reaches the user verbatim. */
export function humanizeEnumOption(value: string): string {
  return ACRONYM_ENUM_OPTIONS[value] ?? autoHumanizeLabel(value);
}
