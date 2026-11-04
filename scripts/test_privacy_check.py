"""The generated PR merge author is not the author of the submitted branch."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

checker = Path(__file__).with_name("privacy_check.py").resolve()
neutral = "test@users.noreply.github.com"
private = "synthetic" + "@" + "example.net"

def env(email):
    return dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_COMMITTER_NAME="Test",
                GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email)

with tempfile.TemporaryDirectory(prefix="diskpulse-privacy-") as folder:
    root = Path(folder)
    def git(*args, email=neutral):
        return subprocess.check_output(["git", "-C", folder, *args], env=env(email), stderr=subprocess.DEVNULL, text=True).strip()
    git("init", "-q", "-b", "main")
    (root / "base.txt").write_text("base")
    git("add", "."); git("commit", "-qm", "base")
    git("switch", "-qc", "feature")
    (root / "feature.txt").write_text("feature")
    git("add", "."); git("commit", "-qm", "feature")
    head = git("rev-parse", "HEAD")
    git("switch", "-q", "main")
    (root / "main.txt").write_text("main")
    git("add", "."); git("commit", "-qm", "main")
    git("merge", "--no-ff", "-qm", "synthetic merge", "feature", email=private)
    default = subprocess.run([sys.executable, str(checker), "--authors"], cwd=folder, capture_output=True)
    explicit = subprocess.run([sys.executable, str(checker), "--authors", "--author-ref", head], cwd=folder, capture_output=True)
    assert default.returncode == 1, "default gate must still reject a personal author"
    assert explicit.returncode == 0, "submitted branch authors must not inherit synthetic merge metadata"
    # File privacy still covers the entire merged tree, even with a selected author revision.
    (root / "unsafe.txt").write_text(private)
    merged_files = subprocess.run([sys.executable, str(checker), "--authors", "--author-ref", head], cwd=folder, capture_output=True)
    assert merged_files.returncode == 1, "author selection must not bypass file privacy"
    (root / "unsafe.txt").unlink()

    # Network code: allowed only in the updater transport, refused anywhere else.
    sources = root / "Sources" / "DiskPulse" / "Updates"
    sources.mkdir(parents=True)
    (sources / "UpdateTransport.swift").write_text("let s = URLSession.shared\n")
    allowed = subprocess.run([sys.executable, str(checker)], cwd=folder, capture_output=True)
    assert allowed.returncode == 0, "the updater transport is the one allowed network file"
    (sources / "UpdateCore.swift").write_text("let s = URLSession.shared\n")
    refused = subprocess.run([sys.executable, str(checker)], cwd=folder, capture_output=True)
    assert refused.returncode == 1 and b"UpdateCore.swift" in refused.stdout, "network elsewhere must fail"
    (sources / "UpdateCore.swift").unlink()

    # Upstream awareness: only unpushed commits are evaluated against author privacy
    git("remote", "add", "origin", "http://example.com/repo.git")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("branch", "--set-upstream-to=origin/main", "main")
    (root / "unpushed.txt").write_text("unpushed safe")
    git("add", "."); git("commit", "-qm", "safe unpushed commit", email=neutral)
    unpushed_safe = subprocess.run([sys.executable, str(checker), "--authors"], cwd=folder, capture_output=True)
    assert unpushed_safe.returncode == 0, "safe unpushed commit must pass even if upstream had synthetic merge"
    (root / "unpushed2.txt").write_text("unpushed unsafe")
    git("add", "."); git("commit", "-qm", "unsafe unpushed commit", email=private)
    unpushed_unsafe = subprocess.run([sys.executable, str(checker), "--authors"], cwd=folder, capture_output=True)
    assert unpushed_unsafe.returncode == 1, "unsafe unpushed commit must be rejected"
print("PASS network allow-list (updater transport only)")
print("PASS default author protection, PR revision selection, and merged-tree file protection")
