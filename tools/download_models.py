"""Resumable, integrity-verified downloads for Yeoul's local speech and LLM weights."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import time

import requests
from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / 'work/model-cache'
BLOCK = 1024 * 1024


def fetch(url, target, size, sha256=None):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    state = target.with_suffix(target.suffix + '.ranges.json')
    old = json.loads(state.read_text()) if state.exists() else {}
    identity = {'url': url, 'size': size, 'sha256': sha256}
    if old and old['identity'] != identity:
        raise RuntimeError(f'Download identity changed: {target}')
    if target.exists() and not old and target.stat().st_size == size and sha256:
        if hashlib.file_digest(target.open('rb'), 'sha256').hexdigest() != sha256:
            raise RuntimeError(f'Hash mismatch: {target}')
        return
    completed = set(old.get('completed', []))
    recovered = set(old.get('recovered_candidates', []))
    previous_block = old.get('block_size', 32 * 1024 * 1024)
    if old and previous_block != BLOCK:
        if previous_block % BLOCK:
            raise RuntimeError('Incompatible download block sizes')
        def convert(indices):
            return {
                j
                for i in indices
                for j in range(
                    i * previous_block // BLOCK,
                    min((i + 1) * previous_block, size) // BLOCK
                    + (min((i + 1) * previous_block, size) % BLOCK != 0),
                )
            }
        completed, recovered = convert(completed), convert(recovered)
    if old and (not target.exists() or target.stat().st_size != size):
        completed.clear()
    prefix = target.stat().st_size if target.exists() and not old else 0
    completed.update(range(prefix // BLOCK))
    with target.open('ab') as stream:
        stream.truncate(size)

    def save_state():
        temporary = state.with_suffix(state.suffix + '.tmp')
        temporary.write_text(json.dumps({
            'identity': identity,
            'block_size': BLOCK,
            'completed': sorted(completed),
            'recovered_candidates': sorted(recovered),
        }))
        temporary.replace(state)

    save_state()
    transfer_url = url
    if url.startswith('https://huggingface.co/'):
        response = requests.head(url, allow_redirects=True, timeout=30)
        response.raise_for_status()
        transfer_url = response.url

    def part(index):
        start, end = index * BLOCK, min((index + 1) * BLOCK, size) - 1
        request_url = transfer_url
        for attempt in range(5):
            try:
                attempt_started = time.monotonic()
                with requests.get(
                    request_url,
                    headers={'Range': f'bytes={start}-{end}'},
                    stream=True,
                    timeout=(30, 90),
                ) as response:
                    if response.status_code in (401, 403) and url.startswith('https://huggingface.co/'):
                        separator = '&' if '?' in url else '?'
                        request_url = url + separator + 'download=1&refresh=' + str(time.time_ns())
                    response.raise_for_status()
                    expected = f'bytes {start}-{end}/{size}'
                    if response.status_code != 206 or response.headers.get('Content-Range') != expected:
                        raise RuntimeError(
                            f'Invalid range response: {response.status_code} '
                            f'{response.headers.get("Content-Range")} expected {expected}'
                        )
                    offset = start
                    with target.open('r+b', buffering=0) as stream:
                        stream.seek(start)
                        for chunk in response.iter_content(64 * 1024):
                            if time.monotonic() - attempt_started > 300:
                                raise TimeoutError('Range transfer exceeded five minutes')
                            if offset + len(chunk) > end + 1:
                                raise RuntimeError('Oversized response')
                            stream.write(chunk)
                            offset += len(chunk)
                    if offset != end + 1:
                        raise RuntimeError('Truncated response')
                    return index
            except Exception as error:
                status = getattr(getattr(error, 'response', None), 'status_code', None)
                print('RANGE_RETRY', target.name, index, attempt + 1, type(error).__name__, status, flush=True)
                if attempt == 4:
                    raise
                time.sleep(min(2 ** attempt, 8))

    count = (size + BLOCK - 1) // BLOCK
    begin = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=int(os.environ.get('YEOUL_DOWNLOAD_WORKERS', '16'))
    ) as pool:
        futures = [pool.submit(part, i) for i in range(count) if i not in completed]
        failures = []
        for future in concurrent.futures.as_completed(futures):
            try:
                completed.add(future.result())
            except Exception as error:
                failures.append(type(error).__name__)
                print('RANGE_FAILED', target.name, type(error).__name__, flush=True)
                continue
            save_state()
            if len(completed) % 16 == 0 or len(completed) == count:
                print(target.name, f'{len(completed)}/{count}', f'{time.monotonic()-begin:.1f}s', flush=True)
    if failures:
        raise RuntimeError(f'{target.name}: {len(failures)} ranges failed; completed ranges saved for retry')
    with target.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if sha256 and actual != sha256:
        if recovered:
            completed.difference_update(recovered)
            recovered.clear()
            save_state()
            print('RETRY_UNVERIFIED_RECOVERY', target.name, flush=True)
            return fetch(url, target, size, sha256)
        state.unlink()
        target.unlink()
        raise RuntimeError(f'SHA256 mismatch; discarded corrupted download: {target}')
    validation = {'bytes': size, 'sha256': actual, 'trusted_sha256_match': bool(sha256)}
    omni_etags = {
        'omniASR-CTC-3B-v2.pt': '041702375631829b7e95d7b05b014423-1470',
        'omniASR-CTC-1B-v2.pt': 'e3f2ead30d1f46419bb0ab3e83b4826e-466',
        'omniASR-LLM-1B-v2.pt': '16d950353a9d19411abf735346240728-1088',
    }
    if target.name in omni_etags:
        expected_etag = omni_etags[target.name]
        parts = []
        with target.open('rb') as stream:
            while chunk := stream.read(8 * 1024 * 1024):
                parts.append(hashlib.md5(chunk).digest())
        actual_etag = hashlib.md5(b''.join(parts)).hexdigest() + '-' + str(len(parts))
        if actual_etag != expected_etag:
            if recovered:
                completed.difference_update(recovered)
                recovered.clear()
                save_state()
                print('RETRY_UNVERIFIED_RECOVERY', target.name, flush=True)
                return fetch(url, target, size, sha256)
            raise RuntimeError(f'Official multipart ETag mismatch: {actual_etag}')
        validation['official_s3_multipart_etag'] = actual_etag
    target.with_suffix(target.suffix + '.integrity.json').write_text(json.dumps(validation, indent=2))
    print('INTEGRITY_CHECKED', target.name, flush=True)


def model(repo, name, *, revision=None):
    api = HfApi()
    info = api.model_info(repo, revision=revision, files_metadata=True)
    dest = CACHE / name
    dest.mkdir(parents=True, exist_ok=True)
    meta = {'repo': repo, 'revision': info.sha, 'files': []}
    jobs = []
    for entry in info.siblings:
        filename = entry.rfilename
        if not filename.endswith(('.json', '.jinja', '.safetensors', '.npz', '.tiktoken', '.txt', '.model')):
            continue
        url = f'https://huggingface.co/{repo}/resolve/{info.sha}/{filename}'
        digest = getattr(entry.lfs, 'sha256', None) if entry.lfs else None
        meta['files'].append({'name': filename, 'size': entry.size, 'sha256': digest})
        if entry.size > BLOCK:
            jobs.append((url, dest / filename, entry.size, digest))
        else:
            existing = dest / filename
            if existing.exists() and existing.stat().st_size == entry.size:
                if digest is None or hashlib.sha256(existing.read_bytes()).hexdigest() == digest:
                    continue
            response = requests.get(url, timeout=60)
            response.raise_for_status()
            (dest / filename).write_bytes(response.content)
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(fetch, *job) for job in jobs]
        for future in futures:
            future.result()
    (dest / 'model-provenance.json').write_text(json.dumps(meta, indent=2))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Download local ASR and LLM weights into work/model-cache.')
    parser.add_argument('asset', choices=['qwen', 'qwen-asr', 'qwen-aligner', 'cohere-asr', 'omni-1b', 'omni-llm-1b'])
    args = parser.parse_args()
    if args.asset in ('omni-1b', 'omni-llm-1b'):
        family, size, byte_count, card_dir = (
            ('LLM', '1B', 9119242568, 'omni-llm-1b-cards')
            if args.asset == 'omni-llm-1b'
            else ('CTC', '1B', 3902956068, 'omni-1b-cards')
        )
        checkpoint = f'omniASR-{family}-{size}-v2.pt'
        fetch(f'https://dl.fbaipublicfiles.com/mms/{checkpoint}', CACHE / checkpoint, byte_count)
        url = 'https://dl.fbaipublicfiles.com/mms/omniASR_tokenizer_written_v2.model'
        response = requests.get(url, timeout=60)
        response.raise_for_status()
        (CACHE / 'omniASR_tokenizer_written_v2.model').write_bytes(response.content)
        cards = CACHE / card_dir
        cards.mkdir(exist_ok=True)
        (cards / 'local.yaml').write_text(
            f'name: omniASR_{family}_{size}_v2@user\n'
            f'checkpoint: {CACHE}/{checkpoint}\n'
            f'---\n'
            f'name: omniASR_tokenizer_written_v2@user\n'
            f'tokenizer: {CACHE}/omniASR_tokenizer_written_v2.model\n'
        )
    else:
        repo = {
            'qwen': 'mlx-community/Qwen3.8-27B-4bit',
            'qwen-asr': 'mlx-community/Qwen3-ASR-1.7B-4bit',
            'qwen-aligner': 'mlx-community/Qwen3-ForcedAligner-0.6B-4bit',
            'cohere-asr': 'mlx-community/cohere-transcribe-2.0-8bit',
        }[args.asset]
        model(repo, args.asset)
