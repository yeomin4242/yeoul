import React from 'react';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {ScreenImage} from './ScreenImage';
afterEach(cleanup);

it('fits a large slide, shows its original pixels on demand, and resets for a different image',()=>{
 const error=vi.fn();const view=render(<ScreenImage src="first.jpg" alt="회의 슬라이드" width={2560} height={1600} onError={error}/>);
 const image=screen.getByRole('img') as HTMLImageElement;
 expect(parseFloat(image.style.width)).toBeLessThan(2560);expect(parseFloat(image.style.height)).toBeLessThan(1600);
 fireEvent.click(screen.getByRole('button',{name:'이미지 원본 크기'}));expect(document.activeElement).toBe(screen.getByRole('button',{name:'이미지 원본 크기'}));expect(image.style.width).toBe('2560px');expect(image.style.height).toBe('1600px');
 fireEvent.click(screen.getByRole('button',{name:'이미지 화면에 맞춤'}));expect(parseFloat(image.style.width)).toBeLessThan(2560);
 fireEvent.click(screen.getByRole('button',{name:'이미지 확대'}));
 view.rerender(<ScreenImage src="second.jpg" alt="회의 슬라이드" width={1280} height={800} onError={error}/>);
 expect(screen.getByRole('button',{name:'이미지 화면에 맞춤'}).getAttribute('aria-pressed')).toBe('true');expect(parseFloat(image.style.width)).toBeLessThanOrEqual(640);
 expect(error).not.toHaveBeenCalled();
});

it('retains keyboard focus at zoom limits and does not exceed them',()=>{
 render(<ScreenImage src="slide.jpg" alt="발표" width={2560} height={1600} onError={()=>{}}/>);
 const plus=screen.getByRole('button',{name:'이미지 확대'}),minus=screen.getByRole('button',{name:'이미지 축소'}),image=screen.getByRole('img') as HTMLImageElement;
 plus.focus();for(let i=0;i<20;i++)fireEvent.click(plus);
 expect(document.activeElement).toBe(plus);expect(plus.getAttribute('aria-disabled')).toBe('true');expect(image.style.width).toBe('2560px');
 minus.focus();for(let i=0;i<20;i++)fireEvent.click(minus);
 expect(document.activeElement).toBe(minus);expect(minus.getAttribute('aria-disabled')).toBe('true');expect(parseFloat(image.style.width)).toBeLessThanOrEqual(640);
 expect(screen.getByRole('region',{name:'이미지 이동 영역'}).tabIndex).toBe(0);
});

it('waits for dimensions and reports an image decode failure',()=>{
 const fail=vi.fn();render(<ScreenImage src="broken.jpg" alt="화면" onError={fail}/>);
 expect((screen.getByRole('button',{name:'이미지 원본 크기'}) as HTMLButtonElement).disabled).toBe(true);
 const image=screen.getByRole('img');Object.defineProperties(image,{naturalWidth:{value:1920},naturalHeight:{value:1080}});fireEvent.load(image);
 expect((screen.getByRole('button',{name:'이미지 원본 크기'}) as HTMLButtonElement).disabled).toBe(false);
 fireEvent.error(image);expect(fail).toHaveBeenCalledTimes(1);
});

it('supports +, -, 0 keyboard zoom and double-click fit/1:1 toggle on the viewport',()=>{
 render(<ScreenImage src="slide.jpg" alt="발표" width={2560} height={1600} onError={()=>{}}/>);
 const viewport=screen.getByRole('region',{name:'이미지 이동 영역'}),image=screen.getByRole('img') as HTMLImageElement;
 const initial=parseFloat(image.style.width);
 fireEvent.keyDown(viewport,{key:'+'});
 expect(parseFloat(image.style.width)).toBeGreaterThan(initial);
 fireEvent.keyDown(viewport,{key:'0'});
 expect(parseFloat(image.style.width)).toBeCloseTo(initial,1);
 fireEvent.doubleClick(viewport);
 expect(image.style.width).toBe('2560px');
 fireEvent.doubleClick(viewport);
 expect(parseFloat(image.style.width)).toBeCloseTo(initial,1);
});
it('pans a zoomed screen image by dragging the viewport with the pointer',()=>{
 render(<ScreenImage src="slide.jpg" alt="발표" width={2560} height={1600} onError={()=>{}}/>);
 const viewport=screen.getByRole('region',{name:'이미지 이동 영역'});
 fireEvent.click(screen.getByRole('button',{name:'이미지 원본 크기'}));
 viewport.scrollLeft=200;viewport.scrollTop=150;
 fireEvent.mouseDown(viewport,{button:0,clientX:300,clientY:250});
 fireEvent.mouseMove(window,{clientX:240,clientY:200});
 fireEvent.mouseUp(window);
 expect(viewport.scrollLeft).toBe(260);expect(viewport.scrollTop).toBe(200);
});
