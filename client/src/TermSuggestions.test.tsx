import React from 'react';
import { render, screen, fireEvent, waitFor, cleanup, act } from '@testing-library/react';
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest';
const bridge = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock('@tauri-apps/api/core', () => ({ invoke: bridge.invoke }));
import { TermSuggestions } from './TermSuggestions';
const resources = [{ title: 'Architecture', text: 'Whisper and Qwen run locally.' }];
const candidate = { id: 'term-1', term: 'Whisper', translations: { ko: '위스퍼', en: 'Whisper', ru: 'Уиспер', vi: 'Whisper', km: 'Whisper', bn: 'হুইসপার' }, evidence: { source: 'resource-1', title: 'Architecture', quote: resources[0].text } };
const result = (id: string) => ({ request_id: id, input_hash: 'a'.repeat(64), candidates: [candidate], rejected_count: 0 });
beforeEach(() => bridge.invoke.mockReset());
afterEach(cleanup);
function props() { return { topic: '', resources, existing: [], locked: false, onAdd: vi.fn() }; }
describe('grounded vocabulary proposals', () => {
    it('adds a reviewed proposal only to the editable draft, never saves or starts capture', async () => {
        const p = props();
        bridge.invoke.mockImplementation((name, a) => Promise.resolve(name === 'library_request' ? result(a.request.request_id) : undefined));
        const view = render(<TermSuggestions {...p}/>);
        fireEvent.click(screen.getByRole('button', { name: '용어 후보 찾기' }));
        await screen.findByRole('button', { name: '사전 초안에 추가' });
        expect(screen.getByText(resources[0].text)).toBeTruthy();
        expect(p.onAdd).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: '사전 초안에 추가' }));
        expect(p.onAdd).toHaveBeenCalledWith({ term: 'Whisper', translations: candidate.translations, enabled: true });
        view.rerender(<TermSuggestions {...p} existing={[{ term: 'Whisper', translations: {}, enabled: true }]}/>);
        expect((screen.getByRole('button', { name: '사전에 포함됨' }) as HTMLButtonElement).disabled).toBe(true);
        expect(bridge.invoke.mock.calls.every(([n]) => n === 'library_request')).toBe(true);
        expect(bridge.invoke.mock.calls[0][1].request.op).toBe('suggest_terms');
    });
    it('cancels by exact request ID when source changes and discards an old response', async () => {
        let done!: (value: unknown) => void;
        let id = '';
        bridge.invoke.mockImplementation((name, a) => name === 'library_request' ? (id = a.request.request_id, new Promise(resolve => done = resolve)) : Promise.resolve());
        const p = props(), view = render(<TermSuggestions {...p}/>);
        fireEvent.click(screen.getByRole('button', { name: '용어 후보 찾기' }));
        view.rerender(<TermSuggestions {...p} topic="Updated topic"/>);
        await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith('cancel_notes', { requestId: id }));
        await act(async () => done(result(id)));
        expect(screen.queryByText('Whisper')).toBeNull();
        expect((screen.getByRole('button', { name: '용어 후보 찾기' }) as HTMLButtonElement).disabled).toBe(false);
    });
    it('waits for cancellation to settle and never exposes the cancelled model result', async () => {
        let done!: (value: unknown) => void;
        let id = '';
        bridge.invoke.mockImplementation((name, a) => name === 'library_request' ? (id = a.request.request_id, new Promise(resolve => done = resolve)) : Promise.resolve());
        render(<TermSuggestions {...props()}/>);
        fireEvent.click(screen.getByRole('button', { name: '용어 후보 찾기' }));
        fireEvent.click(screen.getByRole('button', { name: '후보 찾기 취소' }));
        expect((screen.getByRole('button', { name: '용어 후보 찾기' }) as HTMLButtonElement).disabled).toBe(true);
        await act(async () => done(result(id)));
        expect(screen.queryByText('Whisper')).toBeNull();
    });
    it('disables generation without material and prevents a translated existing form from being added twice', async () => {
        const p = props(), view = render(<TermSuggestions {...p} resources={[]}/>);
        expect((screen.getByRole('button', { name: '용어 후보 찾기' }) as HTMLButtonElement).disabled).toBe(true);
        view.rerender(<TermSuggestions {...p} existing={[{ term: '위스퍼', translations: { en: 'Whisper' }, enabled: true }]}/>);
        bridge.invoke.mockImplementation((name, a) => Promise.resolve(name === 'library_request' ? result(a.request.request_id) : undefined));
        fireEvent.click(screen.getByRole('button', { name: '용어 후보 찾기' }));
        await screen.findByRole('button', { name: '사전에 포함됨' });
        expect(bridge.invoke.mock.calls[0][1].request.excluded).toEqual(['위스퍼', 'Whisper']);
    });
    it('rejects mismatched request IDs and keeps the source ready for retry', async () => {
        bridge.invoke.mockResolvedValue(result('wrong'));
        render(<TermSuggestions {...props()}/>);
        fireEvent.click(screen.getByRole('button', { name: '용어 후보 찾기' }));
        await screen.findByRole('alert');
        expect(screen.queryByText('Whisper')).toBeNull();
        expect((screen.getByRole('button', { name: '용어 후보 찾기' }) as HTMLButtonElement).disabled).toBe(false);
    });
    it('cancels a running request on lock or unmount without cancelling an unrelated job', async () => {
        let id = '';
        bridge.invoke.mockImplementation((name, a) => name === 'library_request' ? (id = a.request.request_id, new Promise(() => { })) : Promise.resolve());
        const p = props(), view = render(<TermSuggestions {...p}/>);
        fireEvent.click(screen.getByRole('button', { name: '용어 후보 찾기' }));
        view.rerender(<TermSuggestions {...p} locked/>);
        await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith('cancel_notes', { requestId: id }));
        view.unmount();
        expect(bridge.invoke.mock.calls.filter(([name]) => name === 'cancel_notes')).toHaveLength(1);
    });
});
