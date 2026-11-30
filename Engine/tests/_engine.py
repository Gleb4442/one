# -*- coding: utf-8 -*-
"""Загружает Engine/diskcare.py для тестов с отдельным каталогом состояния.

Настоящие status.json/config.json пользователя тесты не видят и не меняют.
"""
import importlib.util
import itertools
import json
import os
import tempfile

ENGINE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "diskcare.py")
_n = itertools.count()


def load(config=None):
    state = tempfile.mkdtemp(prefix="diskcare-state-")
    if config is not None:
        with open(os.path.join(state, "config.json"), "w", encoding="utf-8") as fh:
            json.dump(config, fh)
    os.environ["DISKCARE_STATE_DIR"] = state
    # watch/scheduled в тестах не шлют SIGSTOP/SIGCONT живым сборкам машины.
    os.environ["DISKCARE_NO_THROTTLE"] = "1"
    # …и не обходят настоящие сессии агентов (maybe_scan_sessions в watch).
    os.environ["DISKCARE_NO_SESSION_SCAN"] = "1"
    # …и не запускают фоновый пересчёт слоёв (du по настоящему диску).
    os.environ["DISKCARE_NO_LAYERS"] = "1"
    # Журнал удалённого — тоже в песочнице: иначе пункты-заглушки тестов
    # («pif … 1000 байт») попадают в настоящий ~/Library/Logs/diskcare-removed.jsonl.
    os.environ.setdefault("DISKCARE_REMOVED_LOG", os.path.join(state, "removed.jsonl"))
    spec = importlib.util.spec_from_file_location(f"diskcare_{next(_n)}", ENGINE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Checks:
    def __init__(self):
        self.ok = True

    def __call__(self, name, cond):
        self.ok &= bool(cond)
        print(("PASS " if cond else "FAIL ") + name)

    def done(self):
        print("ALL OK" if self.ok else "SOME FAILED")
        return 0 if self.ok else 1
