import React from "react";
import {act, cleanup, render, screen} from "@testing-library/react";
import {afterEach, expect, it} from "vitest";
import {AudioLevel, createAudioLevels} from "./AudioLevel";

afterEach(cleanup);

it("updates meters without rerendering the caption owner", () => {
  const store = createAudioLevels();
  let parentRenders = 0, captionRenders = 0;
  function Caption() { captionRenders++; return <p>확정된 자막</p>; }
  function Reader() {
    parentRenders++;
    return <><Caption/><AudioLevel store={store} source="mic" active/><AudioLevel store={store} source="system" active/></>;
  }
  const view = render(<Reader/>);
  const parentBefore = parentRenders, captionBefore = captionRenders;
  for (let index = 1; index <= 20; index++) {
    act(() => store.update({micLevel: index / 1000, systemLevel: index / 500}));
  }
  expect(screen.getByText("확정된 자막")).toBeTruthy();
  expect(parentRenders).toBe(parentBefore);
  expect(captionRenders).toBe(captionBefore);
  const levels = view.container.querySelectorAll<HTMLElement>(".level > i");
  expect(levels[0].style.width).toBe("16%");
  expect(levels[1].style.width).toBe("32%");
});
