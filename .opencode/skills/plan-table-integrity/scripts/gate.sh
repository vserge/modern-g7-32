#!/usr/bin/env bash
# agentsOps: тонкая обёртка скилла вокруг канонического план-гейта.
# Единый источник скриптов — plans/convention/scripts/ канонического
# репозитория (обновляется update.sh); обёртка находит гейт от текущего
# каталога вверх по дереву.
#
# Использование: эквивалентно check.sh — см. SKILL.md, Step 2.
set -euo pipefail

dir="$(pwd)"
while [[ "$dir" != "/" ]]; do
  if [[ -x "$dir/plans/convention/scripts/check.sh" ]]; then
    exec bash "$dir/plans/convention/scripts/check.sh" "$@"
  fi
  dir="$(dirname "$dir")"
done

echo "Ошибка: канонический план-гейт не найден (plans/convention/scripts/check.sh)." >&2
echo "Установите канон: install.sh <репозиторий> vX.Y.Z — см. README репозитория planning-convention." >&2
exit 2
