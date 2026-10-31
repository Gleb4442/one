#!/bin/bash
# Автоуборка диска через launchd: `diskcare.py watch` каждые 5 минут.
#
#   schedule.sh install        поставить (и запустить первый тик сразу)
#   schedule.sh uninstall      снять
#   schedule.sh status         стоит ли + короткий отчёт диска
#   schedule.sh notify on|off  уведомления macOS о нехватке места
#   schedule.sh pressure install|uninstall|status
#                              постоянный процесс вытеснения (режим — config.json,
#                              по умолчанию shadow: решает и пишет, ничего не удаляет)
#
# Тик стоит ~0,1 с (statfs + ps) плюс ~0,5 с на память (ps, top) и чистит только когда надо: свободно < 20 ГБ,
# до 3 ГБ меньше часа при текущей скорости, < 3 ГБ (авария) или раз в 6 часов
# плановая safe-уборка. Первым делом проверяет оперативную память (`memory --act`):
# при давлении завершает строгих сирот и задаёт вопросы, даже когда DiskPulse закрыт.
# Пропускает чужие контейнеры (иначе launchd-процесс
# получил бы запрос TCC) и медленные brew/pnpm/uv.
set -euo pipefail

LABEL="local.diskpulse.diskcare"   # тот же, что AGENT_LABEL в diskcare.py
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SCRIPT="$(cd "$(dirname "$0")" && pwd)/diskcare.py"
LOG="$HOME/Library/Logs/diskcare-scheduled.log"
CONFIG="$HOME/Library/Application Support/diskcare/config.json"
PY="/usr/bin/python3"
PRESSURE_LABEL="local.diskpulse.pressure"
PRESSURE_PLIST="$HOME/Library/LaunchAgents/$PRESSURE_LABEL.plist"
PRESSURE_LOG="$HOME/Library/Logs/diskcare-pressure.log"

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
    launchctl bootout "gui/$(id -u)/$PRESSURE_LABEL" 2>/dev/null || true
    rm -f "$PRESSURE_PLIST"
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
      on|off) ;;
      *)      echo "usage: $0 notify on|off" >&2; exit 2 ;;
    esac
    "$PY" "$SCRIPT" configure --notify "${2}" --json >/dev/null
    echo "Уведомления: ${2}"
    ;;
  pressure)
    case "${2:-status}" in
      install)
        mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
        # KeepAlive: переживает падение, сон и перезагрузку. Не Background: слежение не
        # должно отставать от сборок, а замер стоит один statvfs раз в 12 с.
        cat > "$PRESSURE_PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PRESSURE_LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PY</string><string>$SCRIPT</string><string>pressure</string><string>--daemon</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Standard</string>
  <key>StandardOutPath</key><string>$PRESSURE_LOG</string>
  <key>StandardErrorPath</key><string>$PRESSURE_LOG</string>
</dict>
</plist>
PL
        launchctl bootout "gui/$(id -u)/$PRESSURE_LABEL" 2>/dev/null || true
        launchctl bootstrap "gui/$(id -u)" "$PRESSURE_PLIST"
        echo "Поставлено: $PRESSURE_LABEL. Режим задаёт config.json → heuristics.pressure_evict (по умолчанию shadow)."
        ;;
      uninstall)
        launchctl bootout "gui/$(id -u)/$PRESSURE_LABEL" 2>/dev/null || true
        rm -f "$PRESSURE_PLIST"
        echo "Снято: $PRESSURE_LABEL"
        ;;
      status)
        launchctl print "gui/$(id -u)/$PRESSURE_LABEL" 2>/dev/null | grep -E 'state =|last exit|runs =' || echo "Не стоит"
        "$PY" "$SCRIPT" pressure --json || true
        ;;
      *) echo "usage: $0 pressure install|uninstall|status" >&2; exit 2 ;;
    esac
    ;;
  *)
    echo "usage: $0 install|uninstall|status|notify on|off|pressure install|uninstall|status" >&2; exit 2 ;;
esac
