#!/usr/bin/env python3
"""Privacy gate: nothing personal may land in this public repository.

    python3 scripts/privacy_check.py            check every tracked + new file
    python3 scripts/privacy_check.py --staged   check what is about to be committed
    python3 scripts/privacy_check.py --authors  also check commit author emails

Runs from the git hooks in .githooks/ (pre-commit, pre-push) and in CI.

Besides the built-in patterns it reads an optional local word list that is
never committed: `.privacy-denylist` in the repo root (git-ignored) or
`.git/info/privacy-denylist`. One word or phrase per line, case-insensitive,
`#` starts a comment. Put your name, nicknames, private project names there.
"""
import os
import re
import subprocess
import sys


def git(*args):
    out = subprocess.run(["git", *args], capture_output=True, check=True).stdout
    return out.decode("utf-8", "surrogateescape")


ROOT = git("rev-parse", "--show-toplevel").strip()
COMMON_DIR = os.path.abspath(os.path.join(ROOT, git("rev-parse", "--git-common-dir").strip()))

PATTERNS = [
    ("home path", re.compile(r"/Users/(?!(?:me|you|Shared|USER|example)\b)[A-Za-z0-9._-]+")),
    ("home path", re.compile(r"/home/(?!(?:runner|me|you|user|example)\b)[A-Za-z0-9._-]+")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}")),
    ("API key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}")),
    ("AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
]
EMAIL_OK = re.compile(r"@(?:users\.noreply\.github\.com|noreply\.github\.com|example\.(?:com|org)|anthropic\.com)$", re.I)

# DiskPulse is local-only by promise: no network APIs in app or engine code.
NETWORK = re.compile(r"URLSession|AsyncImage\s*\(\s*url|NWConnection|URLRequest|WKWebView|"
                     r"\burllib\b|http\.client|\bsocket\.|\brequests\.")
CODE = re.compile(r"^(Sources|Engine)/.*\.(swift|py|sh)$")
# The one exception: the updater fetches its signed manifest and archive from GitHub Releases.
# Nothing else may talk to the network; see docs/UPDATES.md and docs/PRIVACY.md.
NETWORK_ALLOWED = {"Sources/DiskPulse/Updates/UpdateTransport.swift"}

FORBIDDEN_NAMES = re.compile(
    r"(^|/)(\.env(\..*)?|.*\.(pem|p12|key|mobileprovision|sqlite|db|jsonl|log))$", re.I)
IMAGE = re.compile(r"\.(png|jpe?g|gif|heic|tiff?|mov|mp4)$", re.I)
IMAGE_OK = re.compile(r"^docs/images/")
MAX_BYTES = 5 * 1024 * 1024


def denylist():
    words = []
    for path in (os.path.join(ROOT, ".privacy-denylist"),
                 os.path.join(COMMON_DIR, "info", "privacy-denylist")):
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.split("#", 1)[0].strip()
                    if len(line) >= 3:
                        words.append(line)
        except OSError:
            pass
    return [(w, re.compile(re.escape(w), re.I)) for w in words]


def split0(text):
    return [p for p in text.split("\0") if p]


def files(staged):
    if staged:
        return split0(git("-C", ROOT, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"))
    return split0(git("-C", ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard"))


def content(path, staged):
    if staged:
        return subprocess.run(["git", "-C", ROOT, "show", f":{path}"], capture_output=True).stdout
    try:
        with open(os.path.join(ROOT, path), "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def main():
    staged = "--staged" in sys.argv
    problems = []
    words = denylist()
    me = "scripts/privacy_check.py"
    for path in files(staged):
        if FORBIDDEN_NAMES.search(path):
            problems.append(f"{path}: this file type must not be published")
        if IMAGE.search(path) and not IMAGE_OK.search(path):
            problems.append(f"{path}: images belong in docs/images/ and must be checked by eye "
                            "(screenshots leak tab titles, file names, chats)")
        data = content(path, staged)
        if len(data) > MAX_BYTES:
            problems.append(f"{path}: larger than 5 MB")
        if b"\0" in data[:8000]:
            continue   # binary: name, type and size are checked above
        text = data.decode("utf-8", "replace")
        for no, line in enumerate(text.splitlines(), 1):
            if path != me:
                for label, rx in PATTERNS:
                    for m in rx.finditer(line):
                        if label == "email" and EMAIL_OK.search(m.group(0)):
                            continue
                        problems.append(f"{path}:{no}: {label}: {m.group(0)}")
            if CODE.search(path) and path not in NETWORK_ALLOWED and NETWORK.search(line):
                problems.append(f"{path}:{no}: network API — DiskPulse must stay local-only")
            for word, rx in words:
                if rx.search(line):
                    problems.append(f"{path}:{no}: denylisted word: {word}")
    if "--authors" in sys.argv:
        author_ref = "HEAD"
        log_args = []
        if "--author-ref" in sys.argv:
            index = sys.argv.index("--author-ref") + 1
            if index >= len(sys.argv):
                print("--author-ref needs a revision")
                return 1
            # Resolve to a commit before passing it to log; option-like input cannot become an option.
            author_ref = git("-C", ROOT, "rev-parse", "--verify", "--end-of-options", sys.argv[index] + "^{commit}").strip()
            log_args = [author_ref]
        else:
            try:
                upstream = git("-C", ROOT, "rev-parse", "--verify", "@{u}").strip()
                log_args = [author_ref, "--not", upstream]
            except Exception:
                log_args = [author_ref]
        for email in set(split0(git("-C", ROOT, "log", *log_args, "-z", "--format=%ae%x00%ce"))):
            email = email.strip()
            if email and not EMAIL_OK.search(email):
                problems.append(f"commit email is personal: {email} (use your GitHub noreply address)")
    if problems:
        print("Privacy check FAILED: this would publish something personal.")
        for p in problems:
            print("  " + p)
        return 1
    print(f"Privacy check passed ({'staged' if staged else 'all'} files, "
          f"{len(words)} local denylist words).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
