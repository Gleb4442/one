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
_FLAG_WITH_VALUE = {"-n", "-u", "-g", "-C"}
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
_LEADING = {"{", "!", "if", "then", "else", "elif", "do", "while", "until"}
_XCODEBUILD_LIGHT = {"-version", "-showsdks", "-list", "-help", "-usage", "-showBuildSettings",
                     "-showdestinations", "-showTestPlans"}
_JS_INSTALL = {"i", "install", "ci", "add"}
_JS_OTHER = {"run", "run-script", "exec", "help", "view", "info", "why", "explain", "ls", "list",
             "config", "cache", "test", "start", "dlx", "x"}


def _command_segments(command):
    """Простые команды строки: список argv без кавычек. Разделители внутри кавычек не
    делят; незакрытая кавычка и висящий `\\` не ломают разбор (guard не вправе падать)."""
    segments, words, buf = [], [], []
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
        elif ch in " \t":
            flush_word()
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
    return segments


def _heavy_argv(argv, depth=0):
    """Название тяжёлой команды или None. Смотрит на позицию команды, а не на любое упоминание."""
    i = 0
    while i < len(argv):
        word = argv[i]
        base = os.path.basename(word)
        if _ASSIGN_RX.match(word) or word in _LEADING:
            i += 1
        elif base in _WRAPPERS:
            i += 1
            while i < len(argv) and (argv[i].startswith("-") or _ASSIGN_RX.match(argv[i])):
                i += 2 if (argv[i] in _FLAG_WITH_VALUE and base in ("nice", "sudo")) else 1
        else:
            break
    argv = argv[i:]
    if not argv:
        return None
    name, rest = os.path.basename(argv[0]), argv[1:]
    sub = [a for a in rest if not a.startswith("-")]
    first = sub[0] if sub else None
    if name in _SHELLS and depth < 3:
        for j, arg in enumerate(rest):
            if arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:] and j + 1 < len(rest):
                return heavy_command(rest[j + 1], depth + 1)
        return None
    if name == "eval" and depth < 3:
        return heavy_command(" ".join(rest), depth + 1)
    if name == "xcodebuild":
        return None if any(a in _XCODEBUILD_LIGHT for a in rest) else "xcodebuild"
    if name == "swift":
        if first in ("build", "test"):
            return f"swift {first}"
        if first == "package" and len(sub) > 1 and sub[1] in ("resolve", "update"):
            return f"swift package {sub[1]}"
        return None
    if name == "docker":
        if first in ("build", "pull"):
            return f"docker {first}"
        if first == "compose" and len(sub) > 1 and sub[1] in ("up", "build", "pull"):
            return f"docker compose {sub[1]}"
        return None
    if name == "docker-compose":
        return f"docker-compose {first}" if first in ("up", "build", "pull") else None
    if name in ("npm", "pnpm", "yarn", "bun"):
        if first in _JS_OTHER:
            return None
        for word in sub[:2]:
            if word in _JS_INSTALL:
                return f"{name} {word}"
        return None
    if name == "pod":
        return "pod install" if first == "install" else None
    if name == "cargo":
        return f"cargo {first}" if first in ("build", "test", "install") else None
    if name in ("gradlew", "gradle"):
        return name
    if name == "fastlane":
        return "fastlane"
    if name == "brew":
        return f"brew {first}" if first in ("install", "upgrade") else None
    if name == "simctl":
        return f"simctl {first}" if first in ("create", "clone", "boot", "install") else None
    if name == "xcrun" and depth < 3:
        return _heavy_argv(sub, depth + 1) if sub else None
    return None


def heavy_command(command, depth=0):
    for argv in _command_segments(command):
        found = _heavy_argv(argv, depth)
        if found:
            return found
    return None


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
    for argv in _command_segments(command or ""):
        what = _heavy_argv(argv)
        if not what:
            continue
        if what == "xcodebuild":
            return "test" if any(a in _TEST_WORDS for a in argv) else "build"
        if what in ("swift test", "cargo test"):
            return "test"
        if what in ("swift build", "cargo build", "gradlew", "gradle", "fastlane", "docker build",
                    "docker compose build", "docker-compose build"):
            return "build"
        if what.startswith("simctl"):
            return "sim"
        return "install"
    return None
