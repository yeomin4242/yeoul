"""Build macOS Yeoul Captions.app and optional drag-to-Applications DMG."""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

CLIENT = Path(__file__).resolve().parents[1]


def resolve_signing_identity(adhoc: bool) -> str:
    if adhoc:
        print('Using ad-hoc signing identity ("-").', flush=True)
        return '-'
    identity = os.environ.get('APPLE_SIGNING_IDENTITY')
    if identity:
        return identity
    result = subprocess.run(
        ['security', 'find-identity', '-v', '-p', 'codesigning'],
        text=True,
        capture_output=True,
        check=True,
    )
    candidates = re.findall(r'\d+\) ([A-F0-9]{40}) "Apple Development:[^"]+"', result.stdout)
    if len(candidates) > 1:
        raise SystemExit('Set APPLE_SIGNING_IDENTITY to select one of the existing development identities.')
    if candidates:
        print('Using the existing Apple Development identity to retain app identity across builds.', flush=True)
        return candidates[0]
    if os.environ.get('CI'):
        print('No Apple signing identity found in CI; falling back to ad-hoc signing ("-").', flush=True)
        return '-'
    raise SystemExit(
        'No Apple Development identity found. Set APPLE_SIGNING_IDENTITY, or pass --adhoc for an ad hoc build.'
    )


def create_dmg(app_bundle: Path, output_dmg: Path) -> Path:
    output_dmg.parent.mkdir(parents=True, exist_ok=True)
    if output_dmg.exists():
        output_dmg.unlink()
    with tempfile.TemporaryDirectory(prefix='yeoul-dmg-') as staging_raw:
        staging = Path(staging_raw)
        staged_app = staging / app_bundle.name
        subprocess.run(['ditto', str(app_bundle), str(staged_app)], check=True)
        (staging / 'Applications').symlink_to('/Applications')
        subprocess.run(
            [
                'hdiutil', 'create',
                '-volname', 'Yeoul Captions',
                '-srcfolder', str(staging),
                '-ov',
                '-format', 'UDZO',
                str(output_dmg),
            ],
            check=True,
        )
    digest = hashlib.sha256(output_dmg.read_bytes()).hexdigest()
    sha_file = output_dmg.with_name(f'{output_dmg.name}.sha256')
    sha_file.write_text(f'{digest}  {output_dmg.name}\n', encoding='utf-8')
    print(f'Created DMG: {output_dmg} ({output_dmg.stat().st_size / (1024 * 1024):.2f} MiB)', flush=True)
    print(f'SHA256:      {digest}', flush=True)
    return output_dmg


def main() -> None:
    parser = argparse.ArgumentParser(description='Build macOS app and DMG installer for Yeoul Captions.')
    parser.add_argument('--dmg', action='store_true', help='Also package a deterministic Yeoul-Captions-macOS-<arch>.dmg')
    parser.add_argument('--adhoc', action='store_true', help='Sign ad-hoc ("-") without an Apple Developer identity')
    parser.add_argument('--output-dir', type=Path, default=None, help='Optional directory to write the DMG into')
    args = parser.parse_args()

    identity = resolve_signing_identity(args.adhoc)
    is_arm64 = platform.machine() in {'arm64', 'aarch64'}
    target = 'aarch64-apple-darwin' if is_arm64 else 'x86_64-apple-darwin'
    arch_label = 'arm64' if is_arm64 else 'x86_64'

    # Strip empty signing/notarization env vars (e.g. unset GitHub Actions secrets)
    # so Tauri CLI does not override --config signingIdentity with an empty string.
    build_env = os.environ.copy()
    for key in (
        'APPLE_SIGNING_IDENTITY',
        'APPLE_ID',
        'APPLE_PASSWORD',
        'APPLE_TEAM_ID',
        'APPLE_API_KEY',
        'APPLE_API_ISSUER',
        'APPLE_API_KEY_PATH',
    ):
        if not build_env.get(key, '').strip():
            build_env.pop(key, None)

    # Build the .app bundle via Tauri (avoid Tauri's AppleScript Finder DMG step in headless CI)
    override = json.dumps({
        'bundle': {
            'targets': ['app'],
            'macOS': {'signingIdentity': identity},
        }
    })
    subprocess.run(
        ['npm', 'run', 'tauri', '--', 'build', '--target', target, '--config', override],
        cwd=CLIENT,
        env=build_env,
        check=True,
    )

    bundle_root = CLIENT / 'src-tauri/target' / target / 'release/bundle'
    app_bundle = bundle_root / 'macos/Yeoul Captions.app'
    if not app_bundle.is_dir():
        raise SystemExit(f'Expected built app bundle at {app_bundle}')

    if args.dmg:
        out_dir = args.output_dir or (bundle_root / 'dmg')
        dmg_path = out_dir / f'Yeoul-Captions-macOS-{arch_label}.dmg'
        create_dmg(app_bundle, dmg_path)


if __name__ == '__main__':
    main()
