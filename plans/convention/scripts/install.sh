#!/usr/bin/env bash
# Импорт канона конвенции в репозиторий-потребитель.
#
# Использование:
#   convention/scripts/install.sh <репозиторий-потребитель> vX.Y.Z [опции]
# Опции:
#   --dry-run       — только проверка существующих планов и план действий, без записи
#   --no-templates  — не создавать стартовые планы из templates/, когда планов нет
#   --force         — переустановить при уже установленном каноне другой версии
# Переменные: CANON_URL — источник канона
# (по умолчанию git@github.com:imt/planning-convention.git).
#
# Проверка существующих планов (главное при установке в рабочий репозиторий):
#   plans/ отсутствует или пуст        → стартовые планы создаются из templates/
#                                        (plans/README.md, roadmap.md, patch-plan.md);
#   plans/ с планами по конвенции      → НЕ изменяются; печатается версия конвенции
#                                        (реплика/инстанс) и подрелизы; канон
#                                        устанавливается в plans/convention/;
#   plans/ с посторонними файлами      → НЕ изменяются; печатается предупреждение.
# Повторная установка: при установленном каноне другой версии предлагается
# update.sh; переустановка — только с --force.
set -euo pipefail

CANON_URL="${CANON_URL:-git@github.com:imt/planning-convention.git}"
CANON_DIR="plans/convention"
STAMP="$CANON_DIR/.version"

REPO_DIR=""
TARGET=""
DRY_RUN=0
NO_TEMPLATES=0
FORCE=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --no-templates) NO_TEMPLATES=1 ;;
    --force) FORCE=1 ;;
    v[0-9]*) TARGET="$arg" ;;
    -*) echo "Неизвестный флаг: $arg" >&2; exit 2 ;;
    *) if [[ -z "$REPO_DIR" ]]; then
         REPO_DIR="$arg"
       else
         echo "Лишний позиционный аргумент: $arg (ожидается <репозиторий> и тег)" >&2
         exit 2
       fi ;;
  esac
done
REPO_DIR="${REPO_DIR:?укажите путь к репозиторию-потребителю}"
TARGET="${TARGET:?укажите тег, например v3.2.0}"

cd "$REPO_DIR"

# --- 1. Проверка уже установленного канона ----------------------------------

CURRENT=""
if [[ -f "$STAMP" ]]; then CURRENT="$(cat "$STAMP")"; fi
if [[ -n "$CURRENT" ]]; then
  if [[ "$CURRENT" == "${TARGET#v}" ]]; then
    echo "Канон $CURRENT уже установлен — установка не требуется."
    echo "Проверка свежести: plans/convention/scripts/update.sh --check"
    exit 0
  fi
  if (( ! FORCE )); then
    echo "Канон уже установлен ($CURRENT). Для перехода на $TARGET используйте:"
    echo "  plans/convention/scripts/update.sh $TARGET"
    echo "Принудительная переустановка: повторите команду с --force."
    exit 1
  fi
  echo "⚠ Переустановка канона: $CURRENT → $TARGET (--force)."
fi

# --- 2. Проверка существующих планов -----------------------------------------

PLANS_STATE="absent"     # absent | empty | existing
CONV_VERSION=""          # версия конвенции из реплики plans/README.md
PODRELIZES=""            # подрелизы версионной раскладки (X.Y.Z)
FLAT_LAYOUT=0            # плоская раскладка: plans/patch-plan.md (§5.4)

if [[ -d plans ]]; then
  if [[ -n "$(ls -A plans 2>/dev/null)" ]]; then
    PLANS_STATE="existing"
    PODRELIZES="$(find plans -maxdepth 1 -type d -name '*[0-9]' 2>/dev/null \
      | grep -E '/[0-9]+\.[0-9]+\.[0-9]+$' | sed 's|.*/||' \
      | sort -t. -k1,1n -k2,2n -k3,3n | tr '\n' ' ' || true)"
    [[ -z "$PODRELIZES" && -f plans/patch-plan.md ]] && FLAT_LAYOUT=1
    if [[ -f plans/README.md ]] \
       && grep -q "Конвенция ведения планов" plans/README.md 2>/dev/null; then
      # Реплики-README со ссылкой на конвенцию могут не иметь строки
      # «Версия конвенции:** X.Y» (ссылка-заголовок) — это не ошибка (#pipefail).
      CONV_VERSION="$( (grep -o 'Версия конвенции:\*\* *[0-9][0-9.]*' plans/README.md \
        | head -1 | grep -o '[0-9][0-9.]*$') || true )"
    fi
  else
    PLANS_STATE="empty"
  fi
fi

echo "Проверка существующих планов:"
case "$PLANS_STATE" in
  absent)
    echo "  plans/ отсутствует — из templates/ будут созданы стартовые планы."
    ;;
  empty)
    echo "  plans/ пуст — из templates/ будут созданы стартовые планы."
    ;;
  existing)
    if [[ -n "$CONV_VERSION" ]]; then
      echo "  найдены планы по конвенции (реплика/инстанс v$CONV_VERSION):"
    elif (( FLAT_LAYOUT )); then
      echo "  найдены планы по конвенции (плоская раскладка §5.4):"
    else
      echo "  ⚠ в plans/ есть файлы, но это не структура конвенции ведения планов:"
    fi
    find plans -mindepth 1 -maxdepth 1 \( -type f -o -type d \) | sed 's|^|    |'
    [[ -n "$PODRELIZES" ]] && echo "  подрелизы (версионная раскладка): $PODRELIZES"
    (( FLAT_LAYOUT )) && echo "  плоская раскладка: plans/patch-plan.md (§5.4)"
    echo "  существующие планы НЕ изменяются; канон устанавливается в $CANON_DIR/."
    if [[ -n "$CONV_VERSION" ]]; then
      echo "  после установки сократите plans/README.md до шапки инстанса"
      echo "  (методика — plans/convention/, отклонения — секция «Отступления от конвенции»);"
      echo "  образец — templates/plans-README.md, прежнюю реплику можно перенести в архив проекта."
    elif (( FLAT_LAYOUT )); then
      echo "  после установки укажите в шапке plans/patch-plan.md канон plans/convention/"
      echo "  вместо внешней ссылки и заведите plans/README.md по образцу templates/plans-README.md."
    else
      echo "  сведите их с шаблонами templates/ или перенесите содержимое, прежде чем"
      echo "  вести планы по конвенции (roadmap.md, patch-plan.md, гейт plan-table-integrity)."
    fi
    ;;
esac

# --- 3. DRY-RUN: отчёт без записи --------------------------------------------

if (( DRY_RUN )); then
  echo
  echo "DRY-RUN — изменений не внесено. Установка выполнит:"
  echo "  - $CANON_DIR/            — канон $TARGET из $CANON_URL"
  echo "  - $CANON_DIR/scripts/    — check.sh, plan.py, branch.py, summary.py, update.sh"
  echo "  - .opencode/skills/      — скиллы OpenCode"
  echo "  - штампы .version и .source"
  if [[ "$PLANS_STATE" == "existing" ]]; then
    echo "  - стартовые планы не создаются: в plans/ уже есть планы${NO_TEMPLATES:+ (учтён --no-templates)}"
  elif [[ "$NO_TEMPLATES" -eq 1 ]]; then
    echo "  - стартовые планы НЕ создаются (--no-templates)"
  else
    echo "  - plans/README.md, plans/roadmap.md, plans/patch-plan.md — стартовые планы"
    echo "    из templates/ (подставлены имя проекта и версия $TARGET)"
  fi
  echo "  - git-коммит «convention: import ${TARGET}» (внутри git-репозитория)"
  echo "  - план-гейт plans/convention/scripts/check.sh plans/"
  exit 0
fi

# --- 4. Установка ------------------------------------------------------------

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# Тег должен существовать — иначе fetch упадёт с неинформативным сообщением (#44).
if ! git ls-remote --exit-code --tags "$CANON_URL" "refs/tags/$TARGET" >/dev/null 2>&1; then
  echo "Тег $TARGET не найден в $CANON_URL." >&2
  echo "Доступные теги: $(git ls-remote --refs --tags "$CANON_URL" | awk -F/ '{print $NF}' | tr '\n' ' ')" >&2
  exit 1
fi

git init -q "$tmp"
git -C "$tmp" remote add origin "$CANON_URL"
git -C "$tmp" fetch -q --depth 1 --no-tags origin "refs/tags/$TARGET:refs/tags/$TARGET"
git -C "$tmp" checkout -q FETCH_HEAD

mkdir -p "$CANON_DIR" .opencode/skills
# Потребительские файлы (.version, .source, exclusions.json) защищены от --delete (#37).
rsync -a --delete --exclude='.version' --exclude='.source' --exclude='exclusions.json' \
  "$tmp/canon/"   "$CANON_DIR/"
rsync -a --delete "$tmp/scripts/" "$CANON_DIR/scripts/"
# Скиллы обновляются по каталогам канона: пользовательские скиллы не удаляются (#37).
for skill_dir in "$tmp/skills"/*/; do
  [[ -d "$skill_dir" ]] || continue
  rsync -a --delete "$skill_dir" ".opencode/skills/$(basename "$skill_dir")/"
done
find "$CANON_DIR/scripts" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
echo "${TARGET#v}" > "$STAMP"
echo "$CANON_URL" > "$CANON_DIR/.source"

# Стартовые планы — только когда своих планов нет.
BOOTSTRAP=0
if [[ "$PLANS_STATE" != "existing" && "$NO_TEMPLATES" -eq 0 ]]; then
  BOOTSTRAP=1
  NAME="$(basename "$(pwd)")"
  mkdir -p plans
  for t in plans-README.md roadmap.md patch-plan.md; do
    sed -e "s|<имя проекта>|$NAME|g" -e "s|vX\.Y\.Z|$TARGET|g" \
      "$tmp/templates/$t" > "plans/${t/plans-/}"
  done
  echo "Созданы стартовые планы: plans/README.md, plans/roadmap.md, plans/patch-plan.md"
fi

# --- 5. Коммит и гейт --------------------------------------------------------

GIT_OK=0
git rev-parse --is-inside-work-tree >/dev/null 2>&1 && GIT_OK=1
if (( GIT_OK )); then
  git add "$CANON_DIR" .opencode/skills
  (( BOOTSTRAP )) && git add plans/README.md plans/roadmap.md plans/patch-plan.md
  if git diff --cached --quiet; then
    echo "Изменений нет — коммит не нужен."
  else
    MSG="convention: import $TARGET"
    (( BOOTSTRAP )) && MSG="$MSG + стартовые планы"
    git commit -q -m "$MSG"
    echo "Коммит: $(git log -1 --format='%h %s')"
  fi
else
  echo "Не git-репозиторий — коммит пропущен."
fi

echo
GATE_RC=0
if [[ -d plans ]]; then
  if ! bash "$CANON_DIR/scripts/check.sh" plans; then
    GATE_RC=$?
    echo "check.sh завершился с кодом $GATE_RC" >&2
  fi
fi
if (( GATE_RC == 1 )); then
  echo
  echo "⚠ план-гейт нашёл нарушения в планах (код 1) — исправьте их или внесите файлы"
  echo "в plans/convention/exclusions.json; импорт канона при этом выполнен."
  exit 1
elif (( GATE_RC > 1 )); then
  echo
  echo "Ошибка: план-гейт завершился аварийно (код $GATE_RC) — проверьте установку канона." >&2
  exit "$GATE_RC"
fi

echo
echo "Импортирован канон $TARGET:"
echo "  $CANON_DIR/            — текст конвенции и глоссарий"
echo "  $CANON_DIR/scripts/    — check.sh, plan.py, branch.py, summary.py, update.sh"
echo "  .opencode/skills/      — скиллы OpenCode"
echo
echo "Дальше:"
echo "  plans/convention/scripts/check.sh plans/                # план-гейт"
echo "  plans/convention/scripts/plan.py add <X.y> \"<название>\" # задача в план"
echo "  plans/convention/scripts/branch.py create <ID>          # ветка задачи (§2.4)"
echo "  plans/convention/scripts/summary.py plans -o status/summary.md  # сводка"
echo "  plans/convention/scripts/update.sh --latest             # обновление канона (--check для CI)"
echo
echo "Не забудьте заполнить секцию «Отступления от конвенции» в plans/README.md."
