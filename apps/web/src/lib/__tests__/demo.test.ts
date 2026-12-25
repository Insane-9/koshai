import { describe, expect, it } from "vitest";
import { interpretLayout } from "../dashboard/agent";
import { DEMO_TRIES, DEMO_WIDGETS } from "../dashboard/demo";
import { originalSpec } from "../dashboard/spec";

const base = originalSpec(DEMO_WIDGETS);
const ask = (text: string) => interpretLayout(text, base, DEMO_WIDGETS);

describe("the dashboard on the front page", () => {
  it.each(DEMO_TRIES.filter((t) => t !== "Undo"))("does what it suggests: %s", (text) => expect(ask(text).outcome).toBe("changed"));
  it("moves, redraws, hides and undoes the right card", () => {
    expect(ask("Put tax first").spec.widgets[0]?.id).toBe("tax");
    expect(ask("Chart ko upar karo").spec.widgets[0]?.id).toBe("chart");
    expect(ask("Show the chart as lines").spec.widgets.find((w) => w.id === "chart")?.view).toBe("lines");
    expect(ask("Hide spending").spec.widgets.filter((w) => !w.visible).map((w) => w.id)).toEqual(["spend"]);
    expect(ask("Undo").outcome).toBe("undo");
  });
});
