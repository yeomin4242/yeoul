"""Check native snapshot policies and synthetic OCR without desktop capture/TCC."""
from pathlib import Path
import platform
import subprocess

ROOT = Path(__file__).resolve().parents[2]
native = ROOT / "client/src-tauri/native"
work = ROOT / "work/native-snapshot-check"
work.mkdir(parents=True, exist_ok=True)
source = work / "CombinedSnapshotTests.swift"
source.write_text((native / "ScreenSnapshots.swift").read_text() + "\n" + (native / "tests/SnapshotTests.swift").read_text())
command = ["xcrun", "swiftc", "-parse-as-library", "-swift-version", "5", "-target", platform.machine() + "-apple-macos13.0", str(source), "-o", str(work / "SnapshotTests")]
for framework in ["AppKit", "ApplicationServices", "CoreGraphics", "CoreText", "ScreenCaptureKit", "Foundation", "Vision", "ImageIO", "UniformTypeIdentifiers"]:
    command += ["-framework", framework]
subprocess.run(command, check=True)
subprocess.run([str(work / "SnapshotTests")], check=True)
