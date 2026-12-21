"""Exercise production native PCM conversion without invoking TCC or hardware."""
from pathlib import Path
import subprocess
ROOT = Path(__file__).resolve().parents[2]
native = ROOT / 'client/src-tauri/native'
work = ROOT / 'work/native-audio-check'
work.mkdir(parents=True, exist_ok=True)
source = work / 'CombinedPCMTests.swift'
source.write_text((native / 'AudioCapture.swift').read_text() + '\n' + (native / 'tests/PCMTests.swift').read_text())
arch = subprocess.check_output(['uname', '-m'], text=True).strip()
command = ['xcrun', 'swiftc', '-parse-as-library', '-swift-version', '5', '-target', arch+'-apple-macos13.0', str(source), '-o', str(work/'PCMTests')]
for framework in ['AVFoundation','AVFAudio','CoreMedia','CoreAudio','CoreGraphics','ScreenCaptureKit','Foundation']:
    command += ['-framework', framework]
subprocess.run(command, check=True)
subprocess.run([str(work/'PCMTests')], check=True)
