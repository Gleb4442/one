# -*- coding: utf-8 -*-
"""cmdclass: what in a Bash line is heavy work, and which ARM class it belongs to.

Pure parsing; nothing is run. The founder's Mac 16.11: `env -u NAME xcodebuild` went
to the default pool past the one build slot (the flag's value was taken for the
command), and a `python3 - <<EOF` script that only mentioned "xcodebuild" got a red
light as if it were a build (the heredoc body was parsed as commands).
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import Checks

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cmdclass  # noqa: E402

check = Checks()
cls = cmdclass.command_class
heavy = cmdclass.heavy_command

# --- wrappers whose flags take a value: the value is not the command -----------------
for cmd in ("/usr/bin/env -u NSUnbufferedIO xcodebuild -scheme any build",
            "env -C /tmp xcodebuild build",
            "env -P /usr/bin xcodebuild build",
            "env --unset=FOO xcodebuild build",
            "env --unset FOO xcodebuild build",
            "env -i PATH=/usr/bin xcodebuild build",
            "env -- xcodebuild build",
            "nice -n 10 env FOO=1 xcodebuild build",
            "sudo -u pro xcodebuild build",
            "caffeinate -t 3600 xcodebuild build",
            "caffeinate -i -w 123 xcodebuild build",
            "arch -arch arm64 xcodebuild build",
            "arch -arm64 -e FOO=1 xcodebuild build",
            "time -o /tmp/t xcodebuild build",
            "stdbuf -o L xcodebuild build",
            "stdbuf -oL xcodebuild build",
            "timeout 600 xcodebuild build",
            "gtimeout -k 5 600 xcodebuild build",
            "exec -a builder xcodebuild build",
            "/usr/bin/xcrun --sdk macosx xcodebuild build",
            "xcrun -toolchain swift xcodebuild build"):
    check(f"wrapper value is skipped: {cmd} -> build", cls(cmd) == "build" and heavy(cmd) == "xcodebuild")

check("env -S splits its string into the command", cls("env -S 'xcodebuild build'") == "build")
check("env -S with test words keeps the test class", cls("env -S 'xcodebuild test -scheme A'") == "test")
check("env --split-string= works too", cls("env --split-string='swift build' ") == "build")
check("timeout around swift test -> test", cls("timeout 1200 swift test --parallel") == "test")
check("caffeinate -t around pnpm install -> install", cls("caffeinate -t 60 pnpm install") == "install")
check("xcrun simctl boot behind --sdk -> sim", cls("xcrun --sdk iphonesimulator simctl boot X") == "sim")

# A wrapper with only flags, or a dangling value flag, is light and does not crash.
for cmd in ("env -u", "caffeinate -t 3600", "timeout 600", "env -S", "env -S ''", "xcrun --sdk",
            "nice -n", "sudo -u pro"):
    check(f"wrapper without a command is light: {cmd!r}", cls(cmd) is None and heavy(cmd) is None)

# xcrun that only looks a tool up does not run it.
check("xcrun --find xcodebuild is light", cls("xcrun --find xcodebuild") is None)
check("xcrun -f swift is light", heavy("xcrun -f swift") is None)
check("xcrun --show-sdk-path is light", heavy("xcrun --show-sdk-path") is None)

# --- heredoc bodies are data -------------------------------------------------------
script = ("python3 - <<'EOF'\nimport json\nfor t in rows:\n    if t and (\"xcodebuild\" in t):\n"
          "        print(t)\nEOF")
check("python heredoc mentioning xcodebuild is light", cls(script) is None and heavy(script) is None)
check("cat heredoc into a file is light",
      cls("cat > notes.md <<EOF\nrun: xcodebuild -scheme A test\n(swift build)\nEOF") is None)
check("unquoted, quoted and <<- delimiters all end the body",
      cls("cat <<EOF\n(xcodebuild build)\nEOF") is None
      and cls('cat <<"END"\n(xcodebuild build)\nEND') is None
      and cls("cat <<-EOF\n\t(xcodebuild build)\n\tEOF") is None)
check("a command after the heredoc is still seen",
      cls("cat > f <<EOF\nhello\nEOF\nxcodebuild -scheme A build") == "build")
check("a command on the heredoc line is still seen",
      cls("cat <<EOF && swift build\ntext\nEOF") == "build")
check("two heredocs on one line: both bodies skipped",
      cls("cmd <<A <<B\n(xcodebuild)\nA\n(swift build)\nB\necho done") is None)
check("unterminated heredoc: the rest is data, no crash", cls("cat <<EOF\n(xcodebuild build)") is None)
check("here-string <<< is not a heredoc", cls("cat <<< hi; swift build") == "build")
check("bash <<EOF: the shell reads its body as commands",
      cls("bash <<'EOF'\nset -e\nxcodebuild -scheme A test\nEOF") == "test")
check("env-wrapped zsh -s <<EOF too", cls("env FOO=1 zsh -s <<EOF\nswift build\nEOF") == "build")

# --- classes come from the heavy command's own argv, not the wrapper's --------------
check('bash -c "xcodebuild test" -> test', cls('bash -c "xcodebuild test -scheme A"') == "test")
check("eval of xcodebuild test -> test", cls("eval 'xcodebuild test'") == "test")

# --- regressions of what already worked --------------------------------------------
check("plain xcodebuild build", cls("cd app && xcodebuild -scheme A build") == "build")
check("xcodebuild test", cls("xcodebuild -scheme A test") == "test")
check("xcodebuild -version is light", cls("xcodebuild -version") is None)
check("env VAR=1 xcodebuild", cls("env DEVELOPER_DIR=/x xcodebuild build") == "build")
check("assignment prefix", cls("NSUnbufferedIO=YES xcodebuild build 2>&1 | tee log") == "build")
check("pipefail chain", cls("set -o pipefail && xcodebuild build | xcpretty") == "build")
check("xcrun simctl boot -> sim", cls("xcrun simctl boot X") == "sim")
check("pnpm install -> install", cls("pnpm install --frozen-lockfile") == "install")
check("npm run build is light", cls("npm run build") is None)
check("echo / grep mentioning xcodebuild are light",
      cls("echo xcodebuild build") is None and cls("grep -n 'xcodebuild' log") is None)
check("comment is ignored", cls("ls # xcodebuild build") is None)
check("$(…) is parsed", cls("echo $(swift build)") == "build")
check("None and empty are light", cls(None) is None and cls("") is None and heavy("") is None)
check("_heavy_argv keeps its old contract",
      cmdclass._heavy_argv(["env", "-u", "X", "xcodebuild"]) == "xcodebuild"
      and cmdclass._heavy_argv(["ls"]) is None)
check("_command_segments keeps its old contract",
      cmdclass._command_segments("a b; c 'd e'") == [["a", "b"], ["c", "d e"]])

sys.exit(check.done())
