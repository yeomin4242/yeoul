import {HelpDisclosure} from "./ui/HelpDisclosure";
import React, { useEffect, useRef, useState } from 'react';
import { invoke } from './api';
import type { ReferenceDocument, Term } from './MeetingContext';
import { useT } from './i18n';
interface Candidate {
    id: string;
    term: string;
    translations: Record<string, string>;
    evidence: {
        source: string;
        title: string;
        quote: string;
    };
}
interface Result {
    request_id: string;
    input_hash: string;
    candidates: Candidate[];
    rejected_count: number;
}
const languageNames: Record<string, string> = { ko: '한국어', en: '영어', ru: '러시아어', vi: '베트남어', km: '크메르어', bn: '벵골어' };
const key = (value: string) => value.normalize('NFKC').trim().toLocaleLowerCase();
export function TermSuggestions({ topic, resources, existing, locked, onAdd }: {
    topic: string;
    resources: ReferenceDocument[];
    existing: Term[];
    locked: boolean;
    onAdd: (value: Term) => void;
}) {
    const { t } = useT();
    const [result, setResult] = useState<Result | null>(null), [busy, setBusy] = useState(false), [cancelling, setCancelling] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');
    const alive = useRef(true), epoch = useRef(0), running = useRef<string | null>(null), cancelSent = useRef(false), previous = useRef('');
    const fingerprint = JSON.stringify({ topic, resources }), latest = useRef(fingerprint);
    latest.current = fingerprint;
    const forms = existing.flatMap(entry => [entry.term, ...Object.values(entry.translations)]).filter(value => value.trim());
    const known = new Set(forms.map(key));
    const cancel = (message = '용어 후보 찾기를 취소했습니다.') => {
        epoch.current++;
        if (running.current && !cancelSent.current) {
            cancelSent.current = true;
            setCancelling(true);
            void invoke('cancel_notes', { requestId: running.current }).catch(cause => { if (alive.current)
                setError(String(cause)); });
        }
        setNotice(message);
    };
    useEffect(() => { alive.current = true; return () => { alive.current = false; epoch.current++; if (running.current && !cancelSent.current)
        void invoke('cancel_notes', { requestId: running.current }).catch(() => { }); }; }, []);
    useEffect(() => { if (previous.current && previous.current !== fingerprint) {
        setResult(null);
        setError('');
        if (running.current)
            cancel('자료가 바뀌어 이전 용어 후보 찾기를 취소했습니다.');
        else
            setNotice('자료가 바뀌었습니다. 용어 후보를 다시 찾아 주세요.');
    } previous.current = fingerprint; }, [fingerprint]);
    useEffect(() => { if (locked && running.current)
        cancel('회의 또는 설정 작업이 시작되어 용어 후보 찾기를 취소했습니다.'); }, [locked]);
    const generate = async () => {
        if (busy || locked)
            return;
        const identity = 'terms-' + crypto.randomUUID(), ticket = ++epoch.current, source = fingerprint;
        running.current = identity;
        cancelSent.current = false;
        setBusy(true);
        setCancelling(false);
        setError('');
        setNotice('');
        setResult(null);
        try {
            const value = await invoke<Result>('library_request', { request: { op: 'suggest_terms', request_id: identity, topic, resources, excluded: [...new Set(forms)] } });
            if (!alive.current || ticket !== epoch.current || source !== latest.current)
                return;
            if (!value || value.request_id !== identity || typeof value.input_hash !== 'string' || !Array.isArray(value.candidates) || value.candidates.length > 8 || !value.candidates.every(c => c && typeof c.id === 'string' && typeof c.term === 'string' && c.term.length <= 80 && c.evidence && typeof c.evidence.title === 'string' && typeof c.evidence.quote === 'string' && c.translations && typeof c.translations === 'object' && Object.entries(c.translations).every(([language, form]) => language in languageNames && typeof form === 'string' && form.length <= 120)))
                throw new Error(t('용어 후보 응답을 확인할 수 없습니다.'));
            setResult(value);
            setNotice(value.candidates.length ? '원문 근거와 언어별 표기를 확인하고 필요한 용어만 추가하세요.' : '추가할 용어 후보를 찾지 못했습니다. 직접 용어를 입력할 수도 있습니다.');
        }
        catch (cause) {
            if (alive.current && ticket === epoch.current)
                setError(String(cause));
        }
        finally {
            if (running.current === identity) {
                running.current = null;
                cancelSent.current = false;
                if (alive.current) {
                    setBusy(false);
                    setCancelling(false);
                }
            }
        }
    };
    return <section className="term-suggestions" aria-label={t("자료에서 용어 후보 찾기")}><h3>{t("자료에서 용어 찾기")}</h3><HelpDisclosure label={t("용어 후보 안내")}><p className="library-help">{t("위에 작성한 주제·참고 자료를 연결한 로컬 모델이 읽고 이름·전문 용어를 제안합니다. AI 표기는 초안입니다. 추가한 뒤 편집하고 ‘용어 사전 저장’을 눌러야 적용됩니다.")}</p></HelpDisclosure><div className="term-suggestion-actions"><button disabled={locked || busy || (!topic.trim() && !resources.some(d => d.text.trim()))} onClick={() => void generate()}>{t("용어 후보 찾기")}</button>{busy && <button disabled={cancelling} onClick={() => cancel()}>{cancelling ? t('취소 중…') : t('후보 찾기 취소')}</button>}</div>{busy && <p role="status">{cancelling ? t('이전 요청이 끝나기를 기다리고 있습니다.') : t('로컬 모델에서 용어와 표기 후보를 찾고 있습니다…')}</p>}{result && <ul className="term-candidates">{result.candidates.map(candidate => { const added = known.has(key(candidate.term)); return <li key={candidate.id}><div className="term-candidate-heading"><strong>{candidate.term}</strong><button disabled={locked || busy || added || existing.length >= 100} onClick={() => { if (known.has(key(candidate.term)) || existing.length >= 100)
        return; onAdd({ term: candidate.term, translations: candidate.translations, enabled: true }); setNotice(t('{term}을 사전 초안에 추가했습니다. 아래에서 표기를 편집할 수 있습니다.', { term: candidate.term })); }}>{added ? t('사전에 포함됨') : t('사전 초안에 추가')}</button></div><p className="library-help">{t("근거 · {title}", { title: candidate.evidence.title })}</p><blockquote>{candidate.evidence.quote}</blockquote><details><summary>{t("언어별 표기 후보")}</summary><dl>{Object.entries(languageNames).filter(([language]) => candidate.translations[language]).map(([language]) => <div key={language}><dt>{languageNames[language] ? t(languageNames[language]) : language}</dt><dd>{candidate.translations[language]}</dd></div>)}</dl></details></li>; })}</ul>}{existing.length >= 100 && <p>{t("사전이 100개로 가득 찼습니다. 기존 용어를 정리한 뒤 추가해 주세요.")}</p>}{result && result.rejected_count > 0 && <p className="library-help">{t("근거가 없거나 중복·형식이 잘못된 후보 {count}개는 제외했습니다.", { count: result.rejected_count })}</p>}{notice && <p role="status">{t(notice)}</p>}{error && <p role="alert">{error}</p>}</section>;
}
