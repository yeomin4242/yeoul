import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
import {DocumentImport,ImportedDocument} from './DocumentImport';
const document:ImportedDocument={filename:'Reference.pdf',format:'pdf',pageCount:2,pages:[{index:1,label:'1쪽',text:'Read the benchmark report.\nThis is background only.',method:'text'},{index:2,label:'2쪽',text:'한국어 Русский Tiếng Việt ខ្មែរ বাংলা <img src=x> INJECTED_9999',method:'ocr'}],characters:110,truncated:false,warnings:['표와 이미지는 원본을 확인하세요.'],ocrLanguages:['ko-KR','en-US']};
const props=()=>({locked:false,remaining:2000,slots:3,onAdd:vi.fn()});
function pending(){let resolve!:(v:any)=>void;return{promise:new Promise(r=>resolve=r),resolve};}
async function choose(){fireEvent.click(screen.getByRole('button',{name:'참고 파일 선택'}));await screen.findByRole('region',{name:'가져온 문서 미리보기'});}
beforeEach(()=>{bridge.invoke.mockReset();bridge.invoke.mockImplementation(name=>Promise.resolve(name==='import_reference_document'?document:undefined));});afterEach(cleanup);
describe('reference document import',()=>{
 it('reads only after an explicit file choice, previews literal content and accepts only an explicitly reviewed excerpt',async()=>{
  bridge.invoke.mockResolvedValueOnce({...document,filename:'Reference\ncopy.pdf'});const p=props(),{container}=render(<DocumentImport {...p}/>);expect(bridge.invoke).not.toHaveBeenCalled();await choose();
  expect(bridge.invoke).toHaveBeenCalledWith('import_reference_document',{requestId:expect.any(String),ocr:true});expect(p.onAdd).not.toHaveBeenCalled();expect((screen.getByRole('textbox',{name:'가져온 자료 제목'}) as HTMLInputElement).value).toBe('Reference copy');expect(screen.getByText(/별도 OCR 언어로 지원되지 않는 회의 언어/)).toBeTruthy();
  expect((screen.getByRole('textbox',{name:'가져온 문서 전체 글자'}) as HTMLTextAreaElement).readOnly).toBe(true);
  fireEvent.change(screen.getByRole('combobox',{name:'가져온 문서 쪽'}),{target:{value:'2'}});expect(container.querySelector('img')).toBeNull();
  fireEvent.change(screen.getByRole('textbox',{name:'가져온 자료 제목'}),{target:{value:'  ａｓｋｅｒ  '}});fireEvent.change(screen.getByRole('textbox',{name:'가져온 자료 선택 내용'}),{target:{value:' ﬃ বাংলা় <img src=x> '}});
  fireEvent.click(screen.getByRole('button',{name:'선택한 내용만 자료에 추가'}));expect(p.onAdd).toHaveBeenCalledWith({title:'asker',text:'ffi বাংলা় <img src=x>'});expect(screen.queryByRole('region',{name:'가져온 문서 미리보기'})).toBeNull();
  expect(window.document.activeElement).toBe(screen.getByRole("button",{name:"참고 파일 선택"}));
  expect(bridge.invoke.mock.calls.some(([name])=>name==='save_settings'||name==='library_request')).toBe(false);
 });
 it('searches pages and selects the exact highlighted text without treating file instructions as actions',async()=>{
  const p=props();render(<DocumentImport {...p}/>);await choose();fireEvent.change(screen.getByRole('searchbox',{name:'가져온 문서 검색'}),{target:{value:'INJECTED'}});
  expect(screen.getByRole('option',{name:'2쪽 · OCR'})).toBeTruthy();const full=screen.getByRole('textbox',{name:'가져온 문서 전체 글자'}) as HTMLTextAreaElement;
  const start=full.value.indexOf('ខ្មែរ'),end=full.value.indexOf(' <img');full.setSelectionRange(start,end);fireEvent.select(full);
  expect((screen.getByRole('textbox',{name:'가져온 자료 선택 내용'}) as HTMLTextAreaElement).value).toBe('ខ្មែរ বাংলা');expect(p.onAdd).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole('searchbox',{name:'가져온 문서 검색'}),{target:{value:'missing'}});expect(screen.getByText('일치하는 글자가 없습니다. 다른 검색어로 확인해 주세요.')).toBeTruthy();
 });
 it('enforces the shared character budget after Unicode normalization and provides an explicit bounded prefix action',async()=>{
  bridge.invoke.mockResolvedValueOnce({...document,pages:[{...document.pages[0],text:'ﬃa reference'}]});const p={...props(),remaining:3};render(<DocumentImport {...p}/>);await choose();fireEvent.change(screen.getByRole('textbox',{name:'가져온 자료 선택 내용'}),{target:{value:'ﬃa'}});
  expect((screen.getByRole('button',{name:'선택한 내용만 자료에 추가'}) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole('button',{name:'이 위치 앞에서 최대 3자 선택'}));expect((screen.getByRole('textbox',{name:'가져온 자료 선택 내용'}) as HTMLTextAreaElement).value).toBe('ffi');
  fireEvent.click(screen.getByRole('button',{name:'선택한 내용만 자료에 추가'}));expect(p.onAdd).toHaveBeenCalledWith({title:'Reference · 1쪽',text:'ffi'});
 });
 it('cancels the matching job and ignores an older result after a newer file was selected',async()=>{
  const first=pending(),second=pending(),p=props();let calls=0;bridge.invoke.mockImplementation(name=>name==='import_reference_document'?(++calls===1?first.promise:second.promise):Promise.resolve());render(<DocumentImport {...p}/>);
  fireEvent.click(screen.getByRole('button',{name:'참고 파일 선택'}));const old=bridge.invoke.mock.calls[0][1].requestId;fireEvent.click(screen.getByRole('button',{name:'파일 읽기 취소'}));expect(bridge.invoke).toHaveBeenCalledWith('cancel_document_import',{requestId:old});
  fireEvent.click(screen.getByRole('button',{name:'참고 파일 선택'}));await act(async()=>second.resolve({...document,filename:'New.docx'}));await screen.findByText('New.docx');await act(async()=>first.resolve({...document,filename:'Old.pdf'}));expect(screen.queryByText('Old.pdf')).toBeNull();expect(p.onAdd).not.toHaveBeenCalled();
 });
 it('preserves the preview when another file selection is canceled and exposes extraction warnings and errors',async()=>{
  render(<DocumentImport {...props()}/>);await choose();fireEvent.change(screen.getByRole('textbox',{name:'가져온 자료 선택 내용'}),{target:{value:'keep selection'}});
  bridge.invoke.mockResolvedValueOnce(null);fireEvent.click(screen.getByRole('button',{name:'다른 참고 파일 선택'}));await screen.findByText('파일 선택을 취소했습니다.');expect((screen.getByRole('textbox',{name:'가져온 자료 선택 내용'}) as HTMLTextAreaElement).value).toBe('keep selection');
  bridge.invoke.mockRejectedValueOnce('암호로 잠긴 PDF입니다.');fireEvent.click(screen.getByRole('button',{name:'다른 참고 파일 선택'}));await screen.findByRole('alert');expect(screen.getByText('표와 이미지는 원본을 확인하세요.')).toBeTruthy();expect((screen.getByRole('textbox',{name:'가져온 자료 선택 내용'}) as HTMLTextAreaElement).value).toBe('keep selection');
 });
 it('blocks imports while capturing or at capacity and cancels its native job when unmounted',async()=>{
  const p=props(),work=pending();bridge.invoke.mockReturnValue(work.promise);let view=render(<DocumentImport {...p} locked/>);expect((screen.getByRole('button',{name:'참고 파일 선택'}) as HTMLButtonElement).disabled).toBe(true);view.rerender(<DocumentImport {...p} slots={0}/>);expect((screen.getByRole('button',{name:'참고 파일 선택'}) as HTMLButtonElement).disabled).toBe(true);
  view.rerender(<DocumentImport {...p}/>);fireEvent.click(screen.getByRole('button',{name:'참고 파일 선택'}));const id=bridge.invoke.mock.calls[0][1].requestId;view.unmount();expect(bridge.invoke).toHaveBeenCalledWith('cancel_document_import',{requestId:id});await act(async()=>work.resolve(document));expect(p.onAdd).not.toHaveBeenCalled();
 });
 it('reports invalid native data instead of opening a broken preview',async()=>{
  bridge.invoke.mockResolvedValue({filename:'bad.pdf',pages:[],warnings:[]});render(<DocumentImport {...props()}/>);fireEvent.click(screen.getByRole('button',{name:'참고 파일 선택'}));await screen.findByRole('alert');expect(screen.queryByRole('region',{name:'가져온 문서 미리보기'})).toBeNull();
 });
});
