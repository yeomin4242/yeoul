"""Install official, checksum-pinned speaker and speech/overlap models once."""
from pathlib import Path
import hashlib
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
BASE = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/'
URL = BASE+'speaker-recongition-models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx'
SHA256 = 'aa3cfc16963a10586a9393f5035d6d6b57e98d358b347f80c2a30bf4f00ceba2'
SEGMENTATION_URL = BASE+'speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2'
ARCHIVE_SHA256 = '24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488'
SEGMENTATION_SHA256 = '220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079'
LICENSE_SHA256 = '14d7016ad68e7394d6e6b78d96cc2ae431c905287b89674cfdf021e79e62b8ba'


def verified(path, expected):
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == expected


def main():
    folder = ROOT/'work/speaker-models'
    folder.mkdir(parents=True,exist_ok=True)
    dest = folder/'campplus-multilingual.onnx'
    if not verified(dest,SHA256):
        temp = dest.with_suffix('.download')
        try:
            urllib.request.urlretrieve(URL,temp)
            if not verified(temp,SHA256):raise ValueError('Speaker model checksum mismatch')
            temp.replace(dest)
        finally:temp.unlink(missing_ok=True)
    segmentation = folder/'speaker-segmentation.onnx'
    license_file = folder/'LICENSE-segmentation'
    if not verified(segmentation,SEGMENTATION_SHA256) or not verified(license_file,LICENSE_SHA256):
        temp = folder/'segmentation.download'
        try:
            urllib.request.urlretrieve(SEGMENTATION_URL,temp)
            if not verified(temp,ARCHIVE_SHA256):raise ValueError('Segmentation archive checksum mismatch')
            with tarfile.open(temp) as archive:
                for name,destination,checksum in [('model.onnx',segmentation,SEGMENTATION_SHA256),('LICENSE',license_file,LICENSE_SHA256)]:
                    member=next(m for m in archive.getmembers() if m.isfile() and Path(m.name).name==name)
                    data=archive.extractfile(member).read()
                    if hashlib.sha256(data).hexdigest()!=checksum:raise ValueError('Segmentation member checksum mismatch')
                    pending=destination.with_suffix('.installing')
                    try:pending.write_bytes(data);pending.replace(destination)
                    finally:pending.unlink(missing_ok=True)
        finally:temp.unlink(missing_ok=True)
    from setup_speech_activity import main as setup_speech_activity
    setup_speech_activity()
    print('Speaker and speech/overlap models installed and SHA256 verified.')

if __name__=='__main__':main()
