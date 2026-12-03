// ====== Code Summary ======
// Render smoke-test for the fleet card's tag chips: renders nothing for an untagged collection,
// shows every tag up to the cap, and collapses the rest into a "+N" overflow pill. The
// `incomplete-import` tag of a collection an unfinished import left is always shown, first.

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CollectionTagChips } from "./CollectionTagChips";

describe("CollectionTagChips", () => {
  it("renders nothing when untagged", () => {
    const { container } = render(<CollectionTagChips tags={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows every tag chip within the cap", () => {
    render(<CollectionTagChips tags={["finance", "q3"]} />);
    expect(screen.getByText("finance")).toBeInTheDocument();
    expect(screen.getByText("q3")).toBeInTheDocument();
  });

  it("collapses tags beyond the cap into a +N overflow pill", () => {
    render(<CollectionTagChips tags={["a", "b", "c", "d", "e"]} />);
    expect(screen.getByText("a")).toBeInTheDocument();
    expect(screen.getByText("b")).toBeInTheDocument();
    expect(screen.getByText("c")).toBeInTheDocument();
    expect(screen.getByText("+2")).toBeInTheDocument();
    expect(screen.queryByText("d")).not.toBeInTheDocument();
  });

  it("always shows the incomplete-import flag first, even past the cap", () => {
    render(<CollectionTagChips tags={["a", "b", "c", "d", "incomplete-import"]} />);
    const flag = screen.getByText("incomplete-import");
    expect(flag).toHaveAttribute("title", expect.stringMatching(/did not finish/));
    expect(screen.getByText("+1")).toBeInTheDocument();
  });
});
