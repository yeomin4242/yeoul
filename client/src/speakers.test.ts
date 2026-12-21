import {describe,it,expect} from "vitest";
import {speakerLabel,captionTime} from "./speakers";
describe("speaker metadata",()=>{
  it("never shows a fabricated person for unknown/mixed/unavailable voices",()=>{
    expect(speakerLabel(3,"matched")).toBe("화자 3");
    expect(speakerLabel(null,"mixed")).toBe("여러 목소리");
    expect(speakerLabel(null,"unavailable")).toBe("화자 구분 꺼짐");
    expect(speakerLabel(null,"uncertain")).toBe("화자 미확인");
    expect(speakerLabel(-1)).toBe("화자 미확인");
  });
  it("retains elapsed minutes for long meetings",()=>{
    expect(captionTime(16000*3661)).toBe("61:01");
  });
});
