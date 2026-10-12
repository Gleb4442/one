#!/bin/bash
# Автоуборка диска через launchd: `diskcare.py watch` каждые 5 минут.
#
#   schedule.sh install        поставить (и запустить первый тик сразу)
#   schedule.sh uninstall      снять
#   schedule.sh status         стоит ли + короткий отчёт диска
#   schedule.sh notify on|off  уведомления macOS о нехватке места
#
# Тик стоит ~0,1 с (statfs + ps) и чистит только когда надо: свободно < 20 ГБ,
# до 3 ГБ меньше часа при текущей скорости, < 3 ГБ (авария) или раз в 6 часов
# плановая safe-уборка. Пропускает чужие контейнеры (иначе launchd-процесс
# получил бы запрос TCC) и медленные brew/pnpm/uv.
set -euo pipefail

LABEL="local.diskpulse.diskcare"   # тот же, что AGENT_LABEL в diskcare.py
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SCRIPT="$(cd "$(dirname "$0")" && pwd)/diskcare.py"
LOG="$HOME/Library/Logs/diskcare-scheduled.log"
CONFIG="$HOME/Library/Application Support/diskcare/config.json"
PY="/usr/bin/python3"

case "${1:-status}" in
  install)
    mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
    cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PY</string><string>$SCRIPT</string><string>watch</string></array>
  <key>StartInterval</key><integer>300</integer>
  <key>RunAtLoad</key><true/>
  <key>Nice</key><integer>10</integer>
  <key>LowPriorityIO</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PL
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    echo "Поставлено: $LABEL, тик раз в 5 минут. Лог: $LOG"
    ;;
  uninstall)
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    "$PY" "$SCRIPT" status >/dev/null 2>&1 || true   # статус узнает, что автоуборки больше нет
    echo "Снято: $LABEL"
    ;;
  status)
    if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
      echo "Стоит: $LABEL"
      launchctl print "gui/$(id -u)/$LABEL" | grep -E 'state =|last exit|runs =' || true
    else
      echo "Не стоит. Поставить: $0 install"
    fi
    "$PY" "$SCRIPT" status || true
    [ -f "$LOG" ] && { echo "--- хвост $LOG"; tail -n 10 "$LOG"; }
    ;;
  notify)
    case "${2:-}" in
      on)  val=true ;;
      off) val=false ;;
      *)   echo "usage: $0 notify on|off" >&2; exit 2 ;;
    esac
    mkdir -p "$(dirname "$CONFIG")"
    "$PY" - "$CONFIG" "$val" <<'PYEOF'
import json, sys
path, val = sys.argv[1], sys.argv[2] == "true"
try:
    cfg = json.load(open(path))
except Exception:
    cfg = {}
cfg["notify"] = val
json.dump(cfg, open(path, "w"))
PYEOF
    echo "Уведомления: ${2}"
    ;;
  *)
    echo "usage: $0 install|uninstall|status|notify on|off" >&2; exit 2 ;;
esac
