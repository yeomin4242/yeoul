"""Exercise the production isolated PDF reader, without a desktop/TCC or models.
Run cargo test first to compile the reader. Fixtures contain authored test text.
"""
from pathlib import Path
import json,platform,subprocess,argparse
r=Path(__file__).resolve().parents[2];native=r/'client/src-tauri';fixtures=native/'native/tests/fixtures';arch='aarch64' if platform.machine()=='arm64' else 'x86_64';helper=native/f'binaries/document-reader-{arch}-apple-darwin'
parser=argparse.ArgumentParser();parser.add_argument('--reader',type=Path);args=parser.parse_args();helper=args.reader or helper
results={}
for filename,mode in [('release-reference.pdf','text'),('release-reference.pdf','ocr'),('scanned-reference.pdf','text'),('scanned-reference.pdf','ocr'),('blank-reference.pdf','ocr'),('many-pages.pdf','text'),('locked-reference.pdf','text')]:
 p=subprocess.run([str(helper),mode,str(fixtures/filename)],capture_output=True,text=True,timeout=60);value=json.loads(p.stdout);results[filename+':'+mode]={'exit':p.returncode,**value}
 assert p.returncode==(1 if filename=='locked-reference.pdf' else 0),(filename,p.stdout,p.stderr)
assert results['release-reference.pdf:ocr']['ocrLanguages']==[]
assert 'Asker benchmark: 27' in results['release-reference.pdf:text']['pages'][0]['text']
assert '다음 검토에서는' in results['release-reference.pdf:text']['pages'][1]['text']
assert results['scanned-reference.pdf:text']['characters']==0
assert all(term in results['scanned-reference.pdf:ocr']['pages'][0]['text'] for term in ['Asker','27'])
assert results['blank-reference.pdf:ocr']['characters']==0
assert results['many-pages.pdf:text']['truncated'] and len(results['many-pages.pdf:text']['pages'])==300 and results['many-pages.pdf:text']['pageCount']==301
assert '암호' in results['locked-reference.pdf:text']['error']
print(json.dumps({'checks':'passed','cases':results},ensure_ascii=False,indent=2))
