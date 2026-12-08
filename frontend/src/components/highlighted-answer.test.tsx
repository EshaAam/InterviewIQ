import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { HighlightedAnswer, segmentAnswer } from "./highlighted-answer";

afterEach(cleanup);

const TEXT = "An index avoids a scan. Writes get slower. I like it.";

describe("segmentAnswer", () => {
  it("cuts the answer into plain runs and highlighted sentences", () => {
    const segments = segmentAnswer(TEXT, {
      "index lookup": "An index avoids a scan.",
      "write cost": "Writes get slower.",
    });
    expect(segments.map((s) => s.text).join("")).toBe(TEXT); // nothing lost
    expect(segments.filter((s) => s.concepts.length).map((s) => s.concepts)).toEqual([
      ["index lookup"],
      ["write cost"],
    ]);
  });

  it("names every concept a shared sentence covers, and ignores unknown text", () => {
    const segments = segmentAnswer(TEXT, {
      a: "Writes get slower.",
      b: "Writes get slower.",
      c: "Not in the answer.",
    });
    expect(segments.find((s) => s.concepts.length)?.concepts).toEqual(["a", "b"]);
    expect(segments.map((s) => s.text).join("")).toBe(TEXT);
  });
});

describe("HighlightedAnswer", () => {
  it("marks evidence and lists concepts that were not found", () => {
    render(
      <HighlightedAnswer
        text={TEXT}
        concepts={["index lookup", "plan with EXPLAIN"]}
        evidence={{ "index lookup": "An index avoids a scan." }}
      />,
    );
    expect(screen.getByTitle("Covers: index lookup").textContent).toBe("An index avoids a scan.");
    expect(screen.getByText(/Not found:/).textContent).toContain("plan with EXPLAIN");
  });

  it("shows the plain answer when there is no evidence", () => {
    render(<HighlightedAnswer text={TEXT} concepts={["x"]} evidence={null} />);
    expect(screen.getByText(TEXT).tagName).toBe("DIV");
    expect(screen.queryByText(/rule-based pass found/)).toBeNull();
  });
});
