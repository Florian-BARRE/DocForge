// ====== Code Summary ======
// A stage's own top-level config (provider stages: the SELECTED kind's schema; toggle stages:
// the family's primary config-bearing node) rendered with the shared SchemaForm — zero per-stage
// frontend code. A stage whose config node is not in the palette (the metadata stages' prep node)
// carries its own schema on the view, so its default endpoint and API key are editable too.

import { SchemaForm } from "../../components/schema-form/SchemaForm";
import type { JsonSchema, Palette, StageView, ValidationIssue } from "../../api/types";
import type { StageRailActions } from "./actions";
import { findNodeCard, primaryNodeCard } from "../../components/schema-form/paletteLookup";
import { EnrichClassifyPanel } from "./enrich-classify/EnrichClassifyPanel";

interface StageConfigFormProps {
  stage: StageView;
  palette: Palette;
  actions: StageRailActions;
  /** Current `/stages/view` (or `/apply`) issues for the whole ingest blob — see `SchemaForm`'s own
   *  `issues` doc. */
  issues?: ValidationIssue[];
}

export function StageConfigForm({ stage, palette, actions, issues }: StageConfigFormProps) {
  if (!stage.config || !stage.family) return null;
  // The enrich stage's figure-classify config is the one place the generic flat form reads as
  // "bricolage" — its structural choices (classify vs OCR-only, heuristics vs VLM) and its cases are
  // not decisions the user can see. Render a bespoke, graph-native panel over the same flat config.
  if (stage.family === "enrich") {
    return (
      <EnrichClassifyPanel
        config={stage.config}
        onChange={(field, value) => actions.setConfig(stage.key, field, value)}
      />
    );
  }
  const card = stage.kind === "provider"
    ? findNodeCard(palette, stage.family, stage.provider ?? "")
    : primaryNodeCard(palette, stage.family);
  const schema = card?.config_schema ?? (stage.config_schema as JsonSchema | null | undefined);
  if (!schema) return null;
  return (
    <SchemaForm
      schema={schema}
      values={stage.config}
      onChange={(field, value) => actions.setConfig(stage.key, field, value)}
      issues={issues}
    />
  );
}
