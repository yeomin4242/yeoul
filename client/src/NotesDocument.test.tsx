import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NotesDocument } from "./NotesDocument";
afterEach(cleanup);
describe("safe meeting document", () => {
  it("renders topic hierarchy, nested evidence bullets and bold actions", () => {
    const reference = vi.fn();
    const view = render(<NotesDocument text={'# 회의 제목\n\n## Vertica 계획\n- 별도 Python 서비스\n  - HTTP 요청 [C000001]\n  - 화면 확인 [S000001]\n\n## 다음 할 일\n- **PR 올리기**'} onReference={reference} />);
    expect(screen.getByRole("heading", { name: "회의 제목", level: 2 })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Vertica 계획", level: 3 })).toBeTruthy();
    expect(view.container.querySelectorAll("ul ul li")).toHaveLength(2);
    expect(view.container.querySelector("strong")?.textContent).toBe("PR 올리기");
    fireEvent.click(screen.getByRole("button", { name: "근거 S000001" }));
    expect(reference).toHaveBeenCalledWith("S000001");
    fireEvent.click(screen.getByRole("button", { name: "근거 C000001" }));
    expect(reference).toHaveBeenCalledWith("C000001");
  });
  it("keeps HTML, image and external link source inert", () => {
    const text = '<img src=x onerror=alert(1)>\n<script>alert(1)</script>\n[열기](javascript:alert(1)) ![그림](https://example.com/a.png)';
    const view = render(<NotesDocument text={text} />);
    expect(view.container.querySelector("script,img,a,iframe")).toBeNull();
    expect(view.container.textContent).toContain('<img src=x onerror=alert(1)>');
    expect(view.container.textContent).toContain('javascript:alert(1)');
  });
  it("retains legacy headings, paragraph line breaks and literal references without handlers", () => {
    render(<NotesDocument text={'## 요약\n첫 줄\n둘째 줄 [C000002]\n### 결정\n- 없음'} />);
    expect(screen.getByRole("heading", { name: "결정", level: 4 })).toBeTruthy();
    expect(screen.getByText(/첫 줄/).textContent).toBe('첫 줄\n둘째 줄 [C000002]');
    expect(screen.queryByRole("button")).toBeNull();
  });
  it("advances through empty and whitespace-only bullets without hanging", () => {
    const view = render(<NotesDocument text={'- \n  -    \n* \t\n+    \n- 실제 항목\n\n다음 문단'} />);
    expect(view.container.querySelectorAll("li")).toHaveLength(5);
    expect(screen.getByText("실제 항목")).toBeTruthy();
    expect(screen.getByText("다음 문단")).toBeTruthy();
  });

});

it("opens personal memo evidence as a reference instead of an external link",()=>{
 const open=vi.fn();render(<NotesDocument text="- 개인 메모의 질문 [N000001]" onReference={open}/>);
 fireEvent.click(screen.getByRole("button",{name:"근거 N000001"}));expect(open).toHaveBeenCalledWith("N000001");
});

it('keeps retained notes readable but disables missing original evidence, including bold citations',()=>{
 const open=vi.fn();render(<NotesDocument text="- **보존된 정리본 [C000001]**\n- 화면 [S000001]\n- 메모 [N000001]" onReference={open} availableReferences={new Set(['S000001','N000001'])}/>);
 const missing=screen.getByRole('button',{name:'근거 C000001 · 사용할 수 없음'}) as HTMLButtonElement;expect(missing.disabled).toBe(true);fireEvent.click(missing);expect(open).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole('button',{name:'근거 S000001'}));fireEvent.click(screen.getByRole('button',{name:'근거 N000001'}));expect(open.mock.calls.map(c=>c[0])).toEqual(['S000001','N000001']);expect(screen.getByText(/보존된 정리본/)).toBeTruthy();
});
it('renders ordered lists, inline code, blockquotes and horizontal rules safely without executing HTML',()=>{
 const open=vi.fn();
 const text='## 실행 순서\n1. `npm run build` 실행 [C000001]\n2. 결과 확인\n\n> 중요 인용: <script>alert(1)</script> [S000001]\n\n---\n\n완료';
 const view=render(<NotesDocument text={text} onReference={open}/>);
 expect(view.container.querySelectorAll('ol li')).toHaveLength(2);
 expect(view.container.querySelector('code')?.textContent).toBe('npm run build');
 expect(view.container.querySelector('blockquote')?.textContent).toContain('<script>alert(1)</script>');
 expect(view.container.querySelector('hr')).toBeTruthy();
 expect(view.container.querySelector('script,img,a,iframe')).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'근거 C000001'}));
 fireEvent.click(screen.getByRole('button',{name:'근거 S000001'}));
 expect(open.mock.calls.map(c=>c[0])).toEqual(['C000001','S000001']);
});
