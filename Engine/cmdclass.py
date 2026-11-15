# -*- coding: utf-8 -*-
"""Классификация команд оболочки: что в строке Bash — тяжёлая работа.

Общий для guard в diskcare.py и для ARM (arm.py). Отдельный маленький модуль:
хук PreToolUse зовётся на каждую команду агента, и ему незачем компилировать
весь движок (440 КБ) ради разбора одной строки. Только stdlib, Python 3.9.
"""
import os
import re

_ASSIGN_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WRAPPERS = {"sudo", "env", "time", "nice", "nohup", "command", "exec", "builtin", "caffeinate",
             "arch", "stdbuf", "unbuffer"}
_FLAG_WITH_VALUE = {"-n", "-u", "-g", "-C"}   # старый общий набор; оставлен для импорта из diskcare
# Флаги обёрток, за которыми идёт значение (`env -u NAME`, `caffeinate -t 3600`). Без этого
# значение принималось за команду, и `env -u X xcodebuild` уходил в общий пул мимо слота сборки.
_WRAPPER_VALUE_FLAGS = {
    "env": {"-u", "-C", "-P", "--unset", "--chdir"},
    "nice": {"-n", "--adjustment"},
    "sudo": {"-u", "-g", "-C", "-p", "-U", "-D", "-r", "-t", "-T", "--user", "--group", "--prompt",
             "--chdir", "--close-from", "--role", "--type", "--command-timeout", "--other-user"},
    "caffeinate": {"-t", "-w"},
    "arch": {"-arch", "-d", "-e"},
    "time": {"-o", "-f", "--output", "--format"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "gtimeout": {"-s", "-k", "--signal", "--kill-after"},
    "exec": {"-a"},
}
_WRAPPERS |= {"timeout", "gtimeout"}
_WRAPPER_POSITIONAL = {"timeout": 1, "gtimeout": 1}   # `timeout 600 xcodebuild`: длительность
_XCRUN_VALUE = {"-sdk", "--sdk", "-toolchain", "--toolchain"}
_XCRUN_NO_RUN = {"-f", "--find", "-h", "--help", "--version", "--show-sdk-path", "--show-sdk-version",
                 "--show-sdk-build-version", "--show-sdk-platform-path", "--show-sdk-platform-version",
                 "--show-toolchain-path"}
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
_LEADING = {"{", "!", "if", "then", "else", "elif", "do", "while", "until"}
_XCODEBUILD_LIGHT = {"-version", "-showsdks", "-list", "-help", "-usage", "-showBuildSettings",
                     "-showdestinations", "-showTestPlans"}
_JS_INSTALL = {"i", "install", "ci", "add"}
_JS_OTHER = {"run", "run-script", "exec", "help", "view", "info", "why", "explain", "ls", "list",
             "config", "cache", "test", "start", "dlx", "x"}


def _command_segments(command):
    """Простые команды строки: список argv без кавычек (см. _segments_with_bodies)."""
    return [argv for argv, _ in _segments_with_bodies(command)]


def _read_delimiter(command, j):
    """Слово-ограничитель heredoc с позиции j: (слово без кавычек, позиция после него)."""
    n, out, quote = len(command), [], None
    while j < n:
        ch = command[j]
        if quote:
            if ch == quote:
                quote = None
            else:
                out.append(ch)
        elif ch in "'\"":
            quote = ch
        elif ch == "\\" and j + 1 < n:
            j += 1
            out.append(command[j])
        elif ch in " \t\n;&|()<>":
            break
        else:
            out.append(ch)
        j += 1
    return "".join(out), j


def _segments_with_bodies(command):
    """Простые команды строки: [(argv, [тела heredoc этой команды])].

    Разделители внутри кавычек не делят; незакрытая кавычка и висящий `\\` не ломают
    разбор (guard не вправе падать). Тело heredoc (`<<EOF … EOF`) — это данные, а не
    команды: `python3 - <<EOF` со строкой `("xcodebuild" in t)` внутри не сборка. Тело
    отдаётся своей команде, и только оболочка (`bash <<EOF`) читает его как команды."""
    segments, words, buf = [], [], []
    bodies = {}
    pending = []   # [(ограничитель, срезать табы, номер команды)]
    state = {"in_word": False}
    quote = None

    def flush_word():
        if state["in_word"]:
            words.append("".join(buf))
            buf.clear()
            state["in_word"] = False

    def flush_segment():
        flush_word()
        if words:
            segments.append(list(words))
            words.clear()

    def read_bodies(pos):
        for delim, strip_tabs, owner in pending:
            lines = []
            while pos < n:
                eol = command.find("\n", pos)
                line = command[pos:] if eol < 0 else command[pos:eol]
                pos = n if eol < 0 else eol + 1
                if (line.lstrip("\t") if strip_tabs else line) == delim:
                    break
                lines.append(line)
            bodies.setdefault(owner, []).append("\n".join(lines))
        pending.clear()
        return pos

    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if quote:
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                buf.append(command[i])
            else:
                buf.append(ch)
        elif ch in "'\"":
            quote = ch
            state["in_word"] = True
        elif ch == "\\":
            if i + 1 < n:
                i += 1
                buf.append(command[i])
                state["in_word"] = True
        elif ch == "<" and command[i:i + 2] == "<<" and command[i:i + 3] != "<<<":
            flush_word()
            j = i + 2
            strip_tabs = command[j:j + 1] == "-"
            j += 1 if strip_tabs else 0
            while j < n and command[j] in " \t":
                j += 1
            delim, j = _read_delimiter(command, j)
            if delim:
                pending.append((delim, strip_tabs, len(segments)))
            i = j
            continue
        elif ch in " \t":
            flush_word()
        elif ch == "\n" and pending:
            flush_segment()
            i = read_bodies(i + 1)
            continue
        elif ch in ";&|()`\n":
            flush_segment()
        elif ch == "$" and command[i + 1:i + 2] == "(":
            flush_segment()
            i += 1
        elif ch == "#" and not state["in_word"]:
            break
        else:
            buf.append(ch)
            state["in_word"] = True
        i += 1
    flush_segment()
    return [(argv, bodies.get(k, [])) for k, argv in enumerate(segments)]


def _strip_wrappers(argv):
    """argv без ведущих присваиваний, ключевых слов и обёрток (env, nice, timeout…) с их флагами."""
    i = 0
    while i < len(argv):
        word = argv[i]
        base = os.path.basename(word)
        if _ASSIGN_RX.match(word) or word in _LEADING:
            i += 1
            continue
        if base not in _WRAPPERS:
            break
        flags = _WRAPPER_VALUE_FLAGS.get(base, ())
        i += 1
        while i < len(argv) and (argv[i].startswith("-") or _ASSIGN_RX.match(argv[i])):
            arg = argv[i]
            if arg == "--":
                i += 1
                break
            if base == "env" and (arg == "-S" or arg.startswith("--split-string") or
                                  (arg.startswith("-S") and not arg.startswith("--"))):
                # `env -S 'xcodebuild build'`: строка сама — команда с аргументами
                if arg in ("-S", "--split-string"):
                    value, i = (argv[i + 1] if i + 1 < len(argv) else ""), i + 2
                else:
                    value, i = (arg.split("=", 1)[1] if arg.startswith("--") else arg[2:]), i + 1
                split = _command_segments(value)
                return _strip_wrappers((split[0] if split else []) + argv[i:])
            i += 2 if arg in flags else 1
        i += _WRAPPER_POSITIONAL.get(base, 0)
    return argv[i:]


def _heavy_argv(argv, depth=0):
    """Название тяжёлой команды или None. Смотрит на позицию команды, а не на любое упоминание."""
    return _find(argv, depth, ())[0]


def _find(argv, depth, bodies):
    """(название тяжёлой команды, её argv без обёрток) или (None, None)."""
    argv = _strip_wrappers(argv)
    if not argv:
        return None, None
    name, rest = os.path.basename(argv[0]), argv[1:]
    sub = [a for a in rest if not a.startswith("-")]
    first = sub[0] if sub else None
    label = None
    if name in _SHELLS and depth < 3:
        for j, arg in enumerate(rest):
            if arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:] and j + 1 < len(rest):
                return _classify(rest[j + 1], depth + 1)
        for body in bodies:   # `bash <<EOF … EOF`: тело читает оболочка
            found = _classify(body, depth + 1)
            if found[0]:
                return found
        return None, None
    if name == "eval" and depth < 3:
        return _classify(" ".join(rest), depth + 1)
    if name == "xcrun" and depth < 3:
        j = 0
        while j < len(rest) and rest[j].startswith("-"):
            if rest[j] in _XCRUN_NO_RUN:
                return None, None
            j += 2 if rest[j] in _XCRUN_VALUE else 1
        return _find(rest[j:], depth + 1, bodies) if j < len(rest) else (None, None)
    if name == "xcodebuild":
        label = None if any(a in _XCODEBUILD_LIGHT for a in rest) else "xcodebuild"
    elif name == "swift":
        if first in ("build", "test"):
            label = f"swift {first}"
        elif first == "package" and len(sub) > 1 and sub[1] in ("resolve", "update"):
            label = f"swift package {sub[1]}"
    elif name == "docker":
        if first in ("build", "pull"):
            label = f"docker {first}"
        elif first == "compose" and len(sub) > 1 and sub[1] in ("up", "build", "pull"):
            label = f"docker compose {sub[1]}"
    elif name == "docker-compose":
        label = f"docker-compose {first}" if first in ("up", "build", "pull") else None
    elif name in ("npm", "pnpm", "yarn", "bun"):
        if first not in _JS_OTHER:
            label = next((f"{name} {w}" for w in sub[:2] if w in _JS_INSTALL), None)
    elif name == "pod":
        label = "pod install" if first == "install" else None
    elif name == "cargo":
        label = f"cargo {first}" if first in ("build", "test", "install") else None
    elif name in ("gradlew", "gradle"):
        label = name
    elif name == "fastlane":
        label = "fastlane"
    elif name == "brew":
        label = f"brew {first}" if first in ("install", "upgrade") else None
    elif name == "simctl":
        label = f"simctl {first}" if first in ("create", "clone", "boot", "install") else None
    return (label, argv) if label else (None, None)


def _classify(command, depth=0):
    for argv, bodies in _segments_with_bodies(command):
        found = _find(argv, depth, bodies)
        if found[0]:
            return found
    return None, None


def heavy_command(command, depth=0):
    return _classify(command or "", depth)[0]


# Классы ARM для тяжёлых команд (arm.py). Сборка и тесты делят одни ядра.
_TEST_WORDS = {"test", "test-without-building"}


def command_class(command):
    """Класс ARM для строки команды или None (лёгкая команда — не управляется).

    build   — компиляция (xcodebuild, swift build, cargo build, gradle, docker build)
    test    — тесты, которые компилируют (xcodebuild test, swift test, cargo test)
    install — зависимости (npm/pnpm/yarn/bun install, pod install, swift package
              resolve/update, brew install, cargo install, docker pull)
    sim     — симуляторы (simctl create/clone/boot/install)
    """
    what, argv = _classify(command or "")
    if not what:
        return None
    if what == "xcodebuild":   # argv самой xcodebuild, а не обёртки: `bash -c "xcodebuild test"` — test
        return "test" if any(a in _TEST_WORDS for a in argv) else "build"
    if what in ("swift test", "cargo test"):
        return "test"
    if what in ("swift build", "cargo build", "gradlew", "gradle", "fastlane", "docker build",
                "docker compose build", "docker-compose build"):
        return "build"
    if what.startswith("simctl"):
        return "sim"
    return "install"
