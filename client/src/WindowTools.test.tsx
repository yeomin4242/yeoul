import React from 'react';
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import {WindowTools} from './WindowTools';
afterEach(cleanup);

it('closes before opening placement so its dialog returns focus to a visible control', () => {
  const onPlacement=vi.fn();
  const {container}=render(<WindowTools pinned onPin={()=>{}} onPlacement={onPlacement} onMinimize={()=>{}}/>);
  const disclosure=container.querySelector('details')!, opener=container.querySelector('summary')!;
  disclosure.open=true;
  fireEvent.click(screen.getByRole('button',{name:'창 위치'}));
  expect(onPlacement).toHaveBeenCalledOnce(); expect(disclosure.open).toBe(false); expect(document.activeElement).toBe(opener);
});

it('preserves the pin action and state and dismisses Escape or outside clicks', () => {
  const onPin=vi.fn();
  const {container}=render(<WindowTools pinned onPin={onPin} onPlacement={()=>{}} onMinimize={()=>{}}/>);
  const disclosure=container.querySelector('details')!, opener=container.querySelector('summary')!;
  disclosure.open=true;
  const pin=screen.getByRole('button',{name:'항상 위에'}); expect(pin.getAttribute('aria-pressed')).toBe('true');
  fireEvent.click(pin); expect(onPin).toHaveBeenCalledOnce(); expect(disclosure.open).toBe(false);
  disclosure.open=true; fireEvent.keyDown(opener,{key:'Escape'}); expect(disclosure.open).toBe(false); expect(document.activeElement).toBe(opener);
  disclosure.open=true; fireEvent.pointerDown(document.body); expect(disclosure.open).toBe(false);
});
