"""Install the optional checksum-pinned local Silero speech activity model."""
from pathlib import Path
import hashlib
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
COMMIT = '1e261b036686cd0017d500ee96acd1c4ba572a9d'
BASE = f'https://raw.githubusercontent.com/snakers4/silero-vad/{COMMIT}/'
FILES = [('src/silero_vad/data/silero_vad.onnx', 'silero-vad.onnx', '1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3'),
         ('LICENSE', 'LICENSE-speech-activity', '2e63e9a38b6e8fc0c7bc37ce174caca1862870856c6daf5697cfb785e925520b')]


def main():
    folder = ROOT / 'work/speaker-models'
    folder.mkdir(parents=True, exist_ok=True)
    for remote, name, digest in FILES:
        dest = folder / name
        if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == digest:
            continue
        pending = dest.with_suffix('.download')
        try:
            with urllib.request.urlopen(BASE + remote, timeout=60) as response:
                data = response.read(5_000_001)
            if len(data) > 5_000_000 or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError('Speech activity download checksum mismatch')
            pending.write_bytes(data)
            pending.replace(dest)
        finally:
            pending.unlink(missing_ok=True)
    print('Local speech activity model and license SHA256 verified.')


if __name__ == '__main__':
    main()
