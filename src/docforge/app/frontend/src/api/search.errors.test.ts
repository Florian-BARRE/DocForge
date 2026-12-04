// ====== Code Summary ======
// classifySearchError: a 503 `provider_quota_exhausted` is its own kind, named with the model and the
// local time the quota resets (never "retry shortly"); malformed hints degrade to a plain sentence;
// the other codes keep their kinds.

import { describe, expect, it } from "vitest";
import { HttpError } from "./http";
import { classifySearchError } from "./search";

const NOW = new Date(2026, 11, 4, 12, 0);

function quotaError(detail: Record<string, unknown>): HttpError {
  return new HttpError(503, [{ code: "provider_quota_exhausted", message: "used up" }], { detail });
}

describe("classifySearchError — provider quota", () => {
  it("names the model and the reset time, and is its own kind", () => {
    const reset = new Date(2026, 11, 4, 14, 30);
    const resumeAt = reset.toISOString();
    // The time reads in the viewer's locale ("14:30", "02:30 PM"…): build the expected text the same way.
    const time = reset.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
    const info = classifySearchError(
      quotaError({ code: "provider_quota_exhausted", resume_at: resumeAt, scope: { model: "openweight-embeddings" } }),
      NOW,
    );
    expect(info.kind).toBe("quota");
    expect(info.message).toContain("of openweight-embeddings");
    expect(info.message).toContain(`until ${time}.`);
    expect(info.message).not.toContain("shortly");
  });

  it("degrades to a plain sentence when the hints are missing or malformed", () => {
    const info = classifySearchError(quotaError({ code: "provider_quota_exhausted", scope: "x" }), NOW);
    expect(info).toEqual({ kind: "quota", message: "Search unavailable — the provider quota is used up. Retry after it resets." });
  });

  it("keeps a plain busy embedder as overloaded", () => {
    const error = new HttpError(503, [{ code: "embedder_overloaded", message: "busy" }]);
    expect(classifySearchError(error, NOW).kind).toBe("overloaded");
  });
});
