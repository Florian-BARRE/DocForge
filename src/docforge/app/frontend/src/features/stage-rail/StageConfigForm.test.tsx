// ====== Code Summary ======
// StageConfigForm for a stage whose config node is not in the palette — the metadata stages' prep
// node. Its schema rides on the stage view, so the stage's default endpoint, API key and model are
// editable (the key masked) and an edit goes to the stage config; a stage with neither a palette card
// nor a schema still renders nothing.

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Palette, StageView } from "../../api/types";
import type { StageRailActions } from "./actions";
import { StageConfigForm } from "./StageConfigForm";

const palette: Palette = { families: [] }; // metagen offers no selectable node

const prepSchema = {
  properties: {
    base_url: { type: "string", description: "OpenAI-compatible endpoint." },
    api_key: { type: "string", default: "", description: "API key for the endpoint." },
    model: { type: "string", description: "Model name served by the endpoint." },
  },
  required: ["base_url", "model"],
};

const stage: StageView = {
  key: "metagen_chunk",
  title: "Chunk metadata",
  description: "Fill the contract's generated chunk-scope fields with an LLM.",
  kind: "toggle",
  enabled: true,
  removable: true,
  family: "metagen",
  provider: null,
  available: [],
  config: { base_url: "https://albert.example/v1", api_key: "", model: "openweight-medium" },
  chains: [],
  stack: [],
  slots: [],
  requires: ["chunk"],
  notes: null,
  config_schema: prepSchema,
};

function actions(): StageRailActions {
  return {
    enableStage: vi.fn(), disableStage: vi.fn(), setProvider: vi.fn(), setSlotProvider: vi.fn(),
    setSlotConfig: vi.fn(), setConfig: vi.fn(), setStackSteps: vi.fn(), setStackMethodConfig: vi.fn(),
    setChainSteps: vi.fn(), setChainStepConfig: vi.fn(), setChainStepScoreBelow: vi.fn(),
    setStackMethodChainSteps: vi.fn(), setStackMethodChainStepConfig: vi.fn(),
  };
}

describe("StageConfigForm — a config node the palette does not offer", () => {
  it("edits the stage's endpoint, masked API key and model from the schema on the view", () => {
    const rail = actions();
    render(<StageConfigForm stage={stage} palette={palette} actions={rail} />);

    expect(screen.getByDisplayValue("https://albert.example/v1")).toBeInTheDocument();
    expect(screen.getByDisplayValue("openweight-medium")).toBeInTheDocument();
    const key = screen.getByLabelText(/API key/i);
    expect(key).toHaveAttribute("type", "password");

    fireEvent.change(key, { target: { value: "sk-typed" } }); // gitleaks:allow
    expect(rail.setConfig).toHaveBeenCalledWith("metagen_chunk", "api_key", "sk-typed");
  });

  it("renders nothing without a palette card or a schema on the view", () => {
    const { container } = render(
      <StageConfigForm stage={{ ...stage, config_schema: null }} palette={palette} actions={actions()} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
