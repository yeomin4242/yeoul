import {describe,it,expect} from 'vitest';import{twoLineBlocks}from'./CaptionFlow';
describe('two-line reading blocks',()=>{
 it('keeps every character once and starts a new block on the third rendered line',()=>{
  const text='첫 줄 둘째 줄 셋째 줄 넷째 줄 다섯째';
  const blocks=twoLineBlocks(text,[{index:0,top:0},{index:4,top:30},{index:9,top:60},{index:14,top:90},{index:19,top:120}],30);
  expect(blocks).toEqual([text.slice(0,9),text.slice(9,19),text.slice(19)]);expect(blocks.join('')).toBe(text);
 });
 it('respects grapheme boundaries supplied by the browser and does not modify repeated speech',()=>{
  const text='you you বাংলা ភាសាខ្មែរ';const boundary=text.indexOf('ភ');
  expect(twoLineBlocks(text,[{index:0,top:0},{index:4,top:30},{index:boundary,top:60}],30)).toEqual([text.slice(0,boundary),text.slice(boundary)]);
 });
 it('preserves a short or not-yet-measurable caption intact',()=>{
  expect(twoLineBlocks('you',[],30)).toEqual(['you']);expect(twoLineBlocks('yes',[{index:0,top:0}],30)).toEqual(['yes']);
 });
});
