#!/usr/bin/env bash
# Локальный прогон план-гейтов конвенции без OpenCode (agentsOps: единая точка).
#
# Использование:
#   scripts/check.sh                # каталог планов plans/ (репозиторий-потребитель)
#   scripts/check.sh <файл.md | каталог>
#   scripts/check.sh plans/ --json            # машинночитаемый вывод (агенты/CI)
#   scripts/check.sh plans/ --show-excluded   # аудит реестра исключений
#   scripts/check.sh plans/ --exclusions FILE # свой реестр исключений
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ ! -f "$SCRIPT_DIR/plan_integrity.py" || ! -f "$SCRIPT_DIR/plan_lib.py" ]]; then
  echo "Ошибка: рядом с check.sh нет plan_integrity.py/plan_lib.py ($SCRIPT_DIR) —" >&2
  echo "канон установлен не полностью. Повторите install.sh или update.sh." >&2
  exit 2
fi

TARGET=""
JSON_MODE=0
EXTRA=()
for arg in "$@"; do
  case "$arg" in
    --json) JSON_MODE=1; EXTRA+=("$arg") ;;
    --show-excluded|--exclusions) EXTRA+=("$arg") ;;
    --exclusions=*) EXTRA+=("$arg") ;;
    -*) echo "Неизвестный флаг: $arg" >&2; exit 2 ;;
    *) if [[ -z "$TARGET" ]]; then TARGET="$arg"; else echo "Лишний аргумент: $arg" >&2; exit 2; fi ;;
  esac
done

if [[ -z "$TARGET" ]]; then
  if [[ -d plans ]]; then
    TARGET="plans"
  else
    echo "Укажите файл или каталог планов, например: scripts/check.sh plans/" >&2
    exit 2
  fi
fi

# Штамп версии канона, если прогон выполняется в репозитории-потребителе.
# В режиме --json баннер уходит в stderr, чтобы не ломать JSON на stdout.
if [[ -f plans/convention/.version ]]; then
  echo "Канон: конвенция $(cat plans/convention/.version)" >&2
else
  echo "Штамп plans/convention/.version не найден — прогон вне репозитория-потребителя" >&2
fi

exec env PYTHONDONTWRITEBYTECODE=1 python3 "$SCRIPT_DIR/plan_integrity.py" "$TARGET" ${EXTRA[@]+"${EXTRA[@]}"}
