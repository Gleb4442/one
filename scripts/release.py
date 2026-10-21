#!/usr/bin/env python3
"""DiskPulse release pipeline: build → sign → notarize → DMG/ZIP → signed update manifest.

    python3 scripts/release.py doctor            what is ready, what is missing
    python3 scripts/release.py keygen            once: update-signing key (private → Keychain, public → repo)
    python3 scripts/release.py notes             the release notes that will ship for VERSION
    python3 scripts/release.py build             everything into dist/<version>/ (nothing is uploaded)
    python3 scripts/release.py publish           tag + GitHub release from dist/<version>/ (asks first)

Secrets never pass through this script's arguments or the repository:
  * Developer ID certificate: your login Keychain (codesign finds it by name).
  * Notarization: `xcrun notarytool store-credentials diskpulse-notary` (you type the password).
  * Update-signing key: Keychain item `diskpulse-update-signing`, created by `keygen`.
Local settings without secrets: ~/.config/diskpulse/release.json
  {"identity": "Developer ID Application: Name (TEAMID)", "notaryProfile": "diskpulse-notary"}

See docs/UPDATES.md. Standard library only.
"""
import argparse
import datetime
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "Gleb4442/diskpulse"
KEY_SERVICE = "diskpulse-update-signing"
KEY_ACCOUNT = "ed25519"
CONFIG = Path.home() / ".config" / "diskpulse" / "release.json"
PUBLIC_KEY_FILE = ROOT / "Packaging" / "update-public-key.txt"
SIGNER_SOURCE = ROOT / "scripts" / "update_signer.swift"
SIGNER = ROOT / ".build" / "update-signer"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?$")
ENGINE_TESTS = ["test_safety", "test_watch", "test_regressions", "test_audit_fixes", "test_smart", "test_resume", "test_git_garbage"]


class ReleaseError(Exception):
    pass


def say(text):
    print(text, flush=True)


def run(argv, *, capture=False, input_text=None, env=None, cwd=ROOT, check=True) -> str:
    """Runs a command; returns its stripped stdout when captured, otherwise ""."""
    result = subprocess.run([str(a) for a in argv], cwd=cwd, env=env, text=True, input=input_text,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.PIPE if capture else None)
    if check and result.returncode != 0:
        detail = (result.stderr or "").strip() if capture else ""
        raise ReleaseError(f"command failed ({result.returncode}): {' '.join(map(str, argv[:3]))} … {detail}")
    return (result.stdout or "").strip()


def settings(args):
    data = {}
    if CONFIG.exists():
        data = json.loads(CONFIG.read_text())
    return {
        "identity": args.identity or os.environ.get("DISKPULSE_SIGN_IDENTITY") or data.get("identity", ""),
        "notaryProfile": args.notary_profile or os.environ.get("DISKPULSE_NOTARY_PROFILE")
                         or data.get("notaryProfile", "diskpulse-notary"),
    }


def keychain_args(args):
    return [args.keychain] if args.keychain else []


def version_of(args):
    version = args.version or (ROOT / "VERSION").read_text().strip()
    if not VERSION_RE.match(version):
        raise ReleaseError(f"VERSION is not semantic: {version!r}")
    return version


def build_number(args):
    if args.build is not None:
        return int(args.build)
    return int(run(["git", "rev-list", "--count", "HEAD"], capture=True))


def public_key_path(args):
    return Path(args.public_key_file) if args.public_key_file else PUBLIC_KEY_FILE


# ---------------------------------------------------------------- signing key

def signer():
    if not SIGNER.exists() or SIGNER.stat().st_mtime < SIGNER_SOURCE.stat().st_mtime:
        SIGNER.parent.mkdir(parents=True, exist_ok=True)
        run(["swiftc", "-O", "-o", SIGNER, SIGNER_SOURCE])
    return SIGNER


def private_key(args):
    value = run(["security", "find-generic-password", "-s", KEY_SERVICE, "-a", KEY_ACCOUNT, "-w",
                 *keychain_args(args)], capture=True, check=False)
    if not value:
        raise ReleaseError("update-signing key not found in Keychain — run: python3 scripts/release.py keygen")
    return value


def cmd_keygen(args):
    exists = subprocess.run(["security", "find-generic-password", "-s", KEY_SERVICE, "-a", KEY_ACCOUNT,
                             *keychain_args(args)], capture_output=True).returncode == 0
    if exists:
        raise ReleaseError("a signing key already exists in Keychain. Replacing it would make every installed copy "
                           "refuse future updates; delete it by hand only if you really mean it.")
    pair = json.loads(run([signer(), "generate"], capture=True))
    # `security -i` reads the command from stdin, so the key never appears in a process list.
    command = (f'add-generic-password -s {KEY_SERVICE} -a {KEY_ACCOUNT} -l "DiskPulse update signing key" '
               f'-D "Ed25519 private key" -w {pair["private"]}')
    if args.keychain:
        command += f' "{args.keychain}"'
    run(["security", "-i"], input_text=command + "\n", capture=True)
    del pair["private"]
    path = public_key_path(args)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(pair["public"] + "\n")
    say(f"✅ Private key stored in Keychain ({KEY_SERVICE}). Public key written to {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}.")
    say("   Commit the public key. Back up the Keychain item (e.g. export to your password manager):")
    say("   without it you cannot ship updates to people who already installed DiskPulse.")


def sign_file(args, path):
    signature = run([signer(), "sign", path], capture=True, input_text=private_key(args))
    Path(str(path) + ".sig").write_text(signature + "\n")
    return Path(str(path) + ".sig")


def verify_signature(args, path, signature):
    public = public_key_path(args).read_text().strip()
    run([signer(), "verify", path, signature, public], capture=True)


# ---------------------------------------------------------------- notes

def changelog_section(path, version):
    if not path.exists():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    heading = re.compile(r"^##\s+\[?" + re.escape(version) + r"\]?(\s|$)")
    body, inside = [], False
    for line in lines:
        if line.startswith("## "):
            if inside:
                break
            inside = bool(heading.match(line))
            continue
        if inside:
            body.append(line)
    text = "\n".join(body).strip()
    return text or None


def release_notes(version):
    notes = {}
    english = changelog_section(ROOT / "CHANGELOG.md", version)
    if not english:
        raise ReleaseError(f"CHANGELOG.md has no section `## [{version}]` — write the release notes first")
    notes["en"] = english
    russian = changelog_section(ROOT / "CHANGELOG.ru.md", version)
    if russian:
        notes["ru"] = russian
    return notes


def cmd_notes(args):
    version = version_of(args)
    for language, text in release_notes(version).items():
        say(f"--- {language}\n{text}\n")


# ---------------------------------------------------------------- doctor

def identity_available(identity):
    if not identity:
        return False
    listing = run(["security", "find-identity", "-v", "-p", "codesigning"], capture=True, check=False)
    return identity in listing


def team_of(identity):
    match = re.search(r"\(([A-Z0-9]{10})\)\s*$", identity or "")
    return match.group(1) if match else None


def cmd_doctor(args):
    conf = settings(args)
    ok = True

    def line(good, text, hint=""):
        nonlocal ok
        ok &= good
        say(("✅ " if good else "❌ ") + text + ("" if good or not hint else f"\n   → {hint}"))

    line(bool(VERSION_RE.match((ROOT / "VERSION").read_text().strip())), f"VERSION = {(ROOT / 'VERSION').read_text().strip()}")
    try:
        release_notes(version_of(args))
        line(True, "release notes for this version in CHANGELOG.md")
    except ReleaseError as error:
        line(False, str(error))
    for tool in ("swift", "xcrun", "codesign", "ditto", "hdiutil", "tiffutil"):
        line(shutil.which(tool) is not None, f"{tool} available")
    line(identity_available(conf["identity"]), "Developer ID identity in Keychain",
         f"put \"identity\": \"Developer ID Application: … (TEAMID)\" into {CONFIG}")
    notary = subprocess.run(["xcrun", "notarytool", "history", "--keychain-profile", conf["notaryProfile"]],
                            capture_output=True).returncode == 0
    line(notary, f"notarytool profile `{conf['notaryProfile']}`",
         f"run yourself: xcrun notarytool store-credentials {conf['notaryProfile']} --apple-id <APPLE_ID> --team-id <TEAMID>")
    path = public_key_path(args)
    line(path.exists(), f"public update key in {path.name}", "run: python3 scripts/release.py keygen")
    if path.exists():
        try:
            derived = run([signer(), "public"], capture=True, input_text=private_key(args))
            line(derived == path.read_text().strip(), "Keychain private key matches the committed public key",
                 "the committed key and the Keychain key differ — releases would be rejected by installed apps")
        except ReleaseError as error:
            line(False, str(error))
    gh = shutil.which("gh", path="/opt/homebrew/bin:" + os.environ.get("PATH", ""))
    gh_ok = bool(gh) and subprocess.run([gh, "--version"], capture_output=True).returncode == 0
    line(gh_ok, "GitHub CLI (for publish)", "brew install gh  (an Intel copy in /usr/local/bin will not run)")
    say("\nReady to release." if ok else "\nFix the ❌ items above, then run doctor again.")
    return 0 if ok else 1


# ---------------------------------------------------------------- build

def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def notarize(path, profile):
    say(f"📨 Notarizing {path.name} (this takes a few minutes)…")
    output = run(["xcrun", "notarytool", "submit", path, "--keychain-profile", profile, "--wait",
                  "--output-format", "json"], capture=True)
    status = json.loads(output).get("status")
    if status != "Accepted":
        raise ReleaseError(f"notarization of {path.name} returned {status!r}; see `xcrun notarytool log <id>`")


DMG_VENV = ROOT / ".build" / "dmg-venv"
DMGBUILD_VERSION = "1.6.5"


def dmgbuild():
    """dmgbuild writes the Finder layout (.DS_Store) directly: no AppleScript, no Finder automation prompt."""
    tool = DMG_VENV / "bin" / "dmgbuild"
    if not tool.exists():
        say(f"📥 Installing dmgbuild {DMGBUILD_VERSION} into {DMG_VENV.relative_to(ROOT)} (release machine only)…")
        run([sys.executable, "-m", "venv", DMG_VENV], capture=True)
        run([DMG_VENV / "bin" / "pip", "install", "-q", f"dmgbuild=={DMGBUILD_VERSION}"], capture=True)
    return tool


def make_dmg(app, dmg):
    """The installer window: background with an arrow, app on the left, Applications on the right."""
    art = dmg.parent / "dmg-art"
    run(["swift", ROOT / "scripts" / "make_dmg_background.swift", art], capture=True)
    background = art / "dmg-background.tiff"
    run(["tiffutil", "-cathidpicheck", art / "dmg-background.png", art / "dmg-background-2x.png",
         "-out", background], capture=True)
    run([dmgbuild(), "-s", ROOT / "Packaging" / "dmg_settings.py", "-D", f"app={app}",
         "-D", f"background={background}", "-D", f"icon={ROOT / 'AppIcon.icns'}", "DiskPulse", dmg], capture=True)
    shutil.rmtree(art)


def preflight(args, version, conf):
    if not args.allow_dirty:
        dirty = run(["git", "status", "--porcelain"], capture=True)
        if dirty:
            raise ReleaseError("working tree has uncommitted changes (use --allow-dirty only for test builds)")
    release_notes(version)
    if not public_key_path(args).exists():
        raise ReleaseError("no public update key — run: python3 scripts/release.py keygen")
    derived = run([signer(), "public"], capture=True, input_text=private_key(args))
    if derived != public_key_path(args).read_text().strip():
        raise ReleaseError("Keychain signing key does not match the committed public key")
    if not identity_available(conf["identity"]):
        raise ReleaseError("Developer ID identity not found — run: python3 scripts/release.py doctor")
    if not args.skip_tests:
        say("🧪 Running all checks…")
        for name in ENGINE_TESTS:
            run([sys.executable, f"Engine/tests/{name}.py"], capture=True)
        run([sys.executable, "scripts/privacy_check.py", "--authors"], capture=True)
        run([sys.executable, "scripts/test_privacy_check.py"], capture=True)
        run(["swift", "test"], capture=True)


def cmd_build(args):
    conf = settings(args)
    version = version_of(args)
    build = build_number(args)
    preflight(args, version, conf)
    out = Path(args.out or ROOT / "dist" / version).resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    env = dict(os.environ, DISKPULSE_UNIVERSAL="1", DISKPULSE_SIGN_IDENTITY=conf["identity"],
               DISKPULSE_VERSION=version, DISKPULSE_BUILD=str(build), DISKPULSE_PACKAGE_DIR=str(out),
               DISKPULSE_BUILD_DIR=str(ROOT / ".build" / "release-universal"),
               DISKPULSE_UPDATE_PUBLIC_KEY=public_key_path(args).read_text().strip())
    run(["./build_app.sh"], env=env)
    app = out / "DiskPulse.app"

    say("🔍 Verifying the bundle…")
    run(["codesign", "--verify", "--strict", "--deep", "--verbose=1", app], capture=True)
    details = subprocess.run(["codesign", "-dv", "--verbose=2", str(app)], capture_output=True, text=True).stderr
    signed_team = re.search(r"TeamIdentifier=([A-Z0-9]{10})", details)
    if not signed_team:
        raise ReleaseError("bundle has no Developer ID team")
    team = team_of(conf["identity"])
    if team and signed_team.group(1) != team:
        raise ReleaseError("bundle is not signed by the configured team")
    if "runtime" not in details:
        raise ReleaseError("hardened runtime missing")
    archs = run(["lipo", "-archs", app / "Contents/MacOS/DiskPulse"], capture=True).split()
    if sorted(archs) != ["arm64", "x86_64"]:
        raise ReleaseError(f"expected a universal binary, got {archs}")
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if info["CFBundleShortVersionString"] != version or info["CFBundleVersion"] != str(build) \
            or not info.get("DPUpdatePublicKey"):
        raise ReleaseError("Info.plist does not carry the expected version / update key")

    if not args.no_notarize:
        upload = out / "notary-upload.zip"
        run(["ditto", "-c", "-k", "--keepParent", app, upload])
        notarize(upload, conf["notaryProfile"])
        upload.unlink()
        run(["xcrun", "stapler", "staple", app])
        run(["xcrun", "stapler", "validate", app])
        run(["spctl", "--assess", "--type", "execute", "--verbose=2", app])

    say("📦 Packaging ZIP and DMG…")
    archive = out / f"DiskPulse-{version}.zip"
    run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", app, archive])
    dmg = out / f"DiskPulse-{version}.dmg"
    make_dmg(app, dmg)
    run(["codesign", "--force", "--timestamp", "-s", conf["identity"], dmg])
    if not args.no_notarize:
        notarize(dmg, conf["notaryProfile"])
        run(["xcrun", "stapler", "staple", dmg])
        run(["xcrun", "stapler", "validate", dmg])

    say("✍️  Writing the signed update manifest…")
    base = args.base_url or f"https://github.com/{REPO}/releases/download/v{version}/"
    template = plistlib.loads((ROOT / "Packaging/Info.plist").read_bytes())
    manifest = {
        "schema": 1,
        "version": version,
        "build": build,
        "published": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
                     .isoformat().replace("+00:00", "Z"),
        "minimum_system": template.get("LSMinimumSystemVersion", "15.0"),
        "critical": bool(args.critical),
        "url": base + archive.name,
        "size": archive.stat().st_size,
        "sha256": sha256(archive),
        "notes": release_notes(version),
        "page": f"https://github.com/{REPO}/releases/tag/v{version}",
    }
    feed = out / "update.json"
    feed.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    verify_signature(args, feed, sign_file(args, feed))

    # One-line terminal installer and the Homebrew cask, filled in for this release.
    get_sh = (ROOT / "Packaging" / "get.sh").read_text().replace("__TEAM_ID__", signed_team.group(1))
    (out / "get.sh").write_text(get_sh)
    os.chmod(out / "get.sh", 0o755)
    cask = (ROOT / "Packaging" / "homebrew" / "diskpulse.rb.template").read_text()
    (out / "diskpulse.rb").write_text(cask.replace("__VERSION__", version).replace("__SHA256__", manifest["sha256"]))

    # Stable names for the landing page button: releases/latest/download/DiskPulse.dmg
    shutil.copyfile(dmg, out / "DiskPulse.dmg")
    shutil.copyfile(archive, out / "DiskPulse.zip")
    sums = [f"{sha256(p)}  {p.name}" for p in sorted(out.iterdir())
            if p.is_file() and p.suffix in {".zip", ".dmg", ".json", ".sig", ".sh"}]
    (out / "SHA256SUMS").write_text("\n".join(sums) + "\n")

    say(f"\n✅ DiskPulse {version} ({build}) is ready in {out}")
    for path in sorted(out.iterdir()):
        if path.is_file():
            say(f"   {path.name:28} {path.stat().st_size:>12,} bytes")
    if args.no_notarize:
        say("⚠️  Not notarized: for local testing only, do not publish.")
    else:
        say("Next: python3 scripts/release.py publish")


# ---------------------------------------------------------------- publish

def cmd_publish(args):
    version = version_of(args)
    out = Path(args.out or ROOT / "dist" / version).resolve()
    assets = [out / name for name in (f"DiskPulse-{version}.dmg", f"DiskPulse-{version}.zip", "DiskPulse.dmg",
                                      "DiskPulse.zip", "update.json", "update.json.sig", "get.sh", "SHA256SUMS")]
    missing = [p.name for p in assets if not p.exists()]
    if missing:
        raise ReleaseError(f"missing in {out}: {', '.join(missing)} — run build first")
    verify_signature(args, out / "update.json", out / "update.json.sig")
    run(["xcrun", "stapler", "validate", out / f"DiskPulse-{version}.dmg"], capture=True)   # notarized builds only
    gh = shutil.which("gh", path="/opt/homebrew/bin:" + os.environ.get("PATH", ""))
    if not gh:
        raise ReleaseError("GitHub CLI not found: brew install gh")
    notes = out / "release-notes.md"
    notes.write_text(release_notes(version)["en"] + "\n")
    tag = f"v{version}"
    say(f"About to create tag {tag}, push it to origin and publish a GitHub release with:")
    for path in assets:
        say(f"   {path.name}")
    if input("Publish now? Type 'yes': ").strip() != "yes":
        say("Cancelled.")
        return 1
    if subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}"], cwd=ROOT,
                      capture_output=True).returncode != 0:
        run(["git", "tag", "-a", tag, "-m", f"DiskPulse {version}"])
    run(["git", "push", "origin", tag])
    run([gh, "release", "create", tag, *assets, "--repo", REPO, "--title", f"DiskPulse {version}",
         "--notes-file", notes, "--latest"])
    say(f"✅ Published. Installed copies will see {version} on their next daily check.")
    say(f"   Homebrew: copy {out / 'diskpulse.rb'} to Casks/diskpulse.rb in github.com/{REPO.split('/')[0]}/homebrew-tap.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["doctor", "keygen", "notes", "build", "publish"])
    parser.add_argument("--version", help="override VERSION (test builds)")
    parser.add_argument("--build", help="override the build number (test builds)")
    parser.add_argument("--identity", help="codesign identity (default: release.json)")
    parser.add_argument("--notary-profile", help="notarytool keychain profile (default: release.json)")
    parser.add_argument("--keychain", help="use this keychain file for the signing key (tests)")
    parser.add_argument("--public-key-file", help="public key file (default Packaging/update-public-key.txt)")
    parser.add_argument("--out", help="output folder (default dist/<version>)")
    parser.add_argument("--base-url", help="URL prefix of the archive in the manifest (local end-to-end tests)")
    parser.add_argument("--critical", action="store_true", help="mark as an important safety update")
    parser.add_argument("--no-notarize", action="store_true", help="skip notarization (local tests only)")
    parser.add_argument("--skip-tests", action="store_true", help="skip the test suite (local tests only)")
    parser.add_argument("--allow-dirty", action="store_true", help="allow uncommitted changes (local tests only)")
    args = parser.parse_args()
    handlers = {"doctor": cmd_doctor, "keygen": cmd_keygen, "notes": cmd_notes, "build": cmd_build,
                "publish": cmd_publish}
    try:
        return handlers[args.command](args) or 0
    except ReleaseError as error:
        say(f"❌ {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
