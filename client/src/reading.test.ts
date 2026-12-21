import { describe, it, expect } from "vitest";
import { captureAnchor, restoreAnchor, isNearBottom } from "./reading";
function rect(top: number, bottom = top + 80) {
  return { top, bottom } as DOMRect;
}
describe("reading position", () => {
  it("preserves the visible paragraph after late translation above it and resize", () => {
    const el = document.createElement("div"),
      first = document.createElement("article"),
      visible = document.createElement("article");
    first.dataset.paragraph = "first";
    visible.dataset.paragraph = "visible";
    el.append(first, visible);
    el.getBoundingClientRect = () => rect(100, 500);
    first.getBoundingClientRect = () => rect(-50, 80);
    let y = 120;
    visible.getBoundingClientRect = () => rect(y);
    el.scrollTop = 300;
    const anchor = captureAnchor(el);
    expect(anchor?.id).toBe("visible");
    y = 180;
    restoreAnchor(el, anchor);
    expect(el.scrollTop).toBe(360);
    y = 140;
    el.getBoundingClientRect = () => rect(80, 400);
    restoreAnchor(el, anchor);
    expect(el.scrollTop).toBe(400);
  });
  it("only follows when the reader is close to the bottom", () => {
    const el = document.createElement("div");
    Object.defineProperty(el, "scrollHeight", { value: 1000 });
    Object.defineProperty(el, "clientHeight", { value: 500 });
    el.scrollTop = 100;
    expect(isNearBottom(el)).toBe(false);
    el.scrollTop = 480;
    expect(isNearBottom(el)).toBe(true);
  });
});
