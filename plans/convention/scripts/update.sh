#!/usr/bin/env bash
# Обновление канона конвенции в репозитории-потребителе.
#
# Использование (по умолчанию — текущий каталог, как из репозитория-потребителя):
#   plans/convention/scripts/update.sh                 # до последнего тега канона
#   plans/convention/scripts/update.sh vX.Y.Z          # до конкретного тега (в т.ч. откат)
#   plans/convention/scripts/update.sh --check         # проверка свежести для CI
# Каталог потребителя можно указать первым аргументом:
#   convention/scripts/update.sh <репозиторий> [--latest | vX.Y.Z | --check]
#
# Переменные: CANON_URL — источник канона; старше приоритета файла .source,
# который install.sh записывает в plans/convention/.source.
#
# Поведение: rsync canon/, scripts/ и skills/ из тега канона, штамп
# plans/convention/.version, отдельный коммит «convention: update vOLD → vNEW»
# (его дифф показывает, что изменилось в методике), затем план-гейт.
set -euo pipefail

CANON_DIR="plans/convention"
STAMP="$CANON_DIR/.version"
SOURCE="$CANON_DIR/.source"

if [[ -n "${CANON_URL:-}" ]]; then
  :  # env CANON_URL имеет приоритет
elif [[ -f "$SOURCE" ]]; then
  CANON_URL="$(cat "$SOURCE")"
else
  CANON_URL="git@github.com:imt/planning-convention.git"
fi

REPO_DIR="."
POS_DIR=""
TARGET="--latest"
CHECK=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) CHECK=1 ;;
    --latest|-l) TARGET="--latest" ;;
    v[0-9]*) TARGET="$1" ;;
    -*) echo "Неизвестный флаг: $1" >&2; exit 2 ;;
    *) if [[ -n "$POS_DIR" ]]; then
         echo "Лишний позиционный аргумент: $1" >&2
         exit 2
       fi
       POS_DIR="$1" ;;
  esac
  shift
done
REPO_DIR="${POS_DIR:-.}"

cd "$REPO_DIR"

current_version() {
  if [[ -f "$STAMP" ]]; then cat "$STAMP"; else echo ""; fi
}

# Числительная сортировка тегов v<майор>.<минор>.<патч> без опции sort -V
# (POSIX-совместимо, включая BSD sort macOS).
latest_tag() {
  git ls-remote --refs --tags "$CANON_URL" \
    | awk -F'/' '{print $NF}' \
    | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' \
    | sort -t. -k1.2,1n -k2,2n -k3,3n \
    | tail -1 || true
}

# Расстояние между версиями: same | near (в пределах одного минора) |
# far (больше минора) | major | back (NEW меньше OLD).
semver_distance() {
  local o_maj o_min o_pat n_maj n_min n_pat
  IFS=. read -r o_maj o_min o_pat <<< "${1#v}"
  IFS=. read -r n_maj n_min n_pat <<< "${2#v}"
  if (( n_maj < o_maj )); then echo back; return; fi
  if (( n_maj > o_maj )); then echo major; return; fi
  if (( n_min > o_min + 1 )); then echo far; return; fi
  if (( n_min > o_min )) || (( n_pat > o_pat )); then echo near; return; fi
  echo same
}

if [[ "$CHECK" -eq 1 ]]; then
  OLD="$(current_version)"
  if [[ -z "$OLD" ]]; then
    echo "Штамп $STAMP не найден — канон не установлен (см. install.sh)."
    exit 1
  fi
  NEW="$(latest_tag)"
  if [[ -z "$NEW" ]]; then
    echo "Не удалось получить теги канона из $CANON_URL."
    exit 1
  fi
  case "$(semver_distance "$OLD" "$NEW")" in
    same)
      echo "Канон актуален: $OLD = последний тег."
      exit 0
      ;;
    near)
      echo "Канон $OLD; доступен минорный выпуск $NEW (в пределах нормы одного минора)."
      echo "Обновление: plans/convention/scripts/update.sh --latest"
      exit 0
      ;;
    *)
      echo "Канон $OLD существенно отстаёт от канона ($NEW доступен)."
      echo "Обновите: plans/convention/scripts/update.sh --latest"
      exit 1
      ;;
  esac
fi

# --- Обновление -------------------------------------------------------------

OLD="$(current_version)"
if [[ -z "$OLD" ]]; then
  echo "Штамп $STAMP не найден — канон не установлен. Выполните install.sh:"
  echo "  convention/scripts/install.sh <репозиторий> vX.Y.Z"
  exit 1
fi

if [[ "$TARGET" == "--latest" ]]; then
  TARGET="$(latest_tag)"
fi
if [[ -z "$TARGET" ]]; then
  echo "Не удалось определить целевой тег канона из $CANON_URL."
  exit 1
fi
# Нормализация: штамп и сообщения — без префикса v (§15.6, монотонность по числам);
# git-операции (ls-remote/fetch) — с v: все теги remote v-префиксные (4.7.1.b1).
TARGET="${TARGET#v}"
OLD="${OLD#v}"
TARGET_V="v$TARGET"
if [[ "$TARGET" == "$OLD" ]]; then
  echo "Канон уже $OLD — обновление не требуется."
  exit 0
fi
# Тег должен существовать на remote — проверяем до fetch (#44).
if ! git ls-remote --exit-code --tags "$CANON_URL" "refs/tags/$TARGET_V" >/dev/null 2>&1; then
  echo "Тег $TARGET_V не найден в $CANON_URL." >&2
  exit 1
fi

ORDER="$(semver_distance "$OLD" "$TARGET")"
case "$ORDER" in
  back)  VERB="Откат канона" ;;
  major) VERB="Мажорное обновление канона (проверьте миграционную записку в CHANGELOG)" ;;
  *)     VERB="Обновление канона" ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git init -q "$tmp"
git -C "$tmp" remote add origin "$CANON_URL"
git -C "$tmp" fetch -q --depth 1 --no-tags origin "refs/tags/$TARGET_V:refs/tags/$TARGET_V"
git -C "$tmp" checkout -q FETCH_HEAD

mkdir -p "$CANON_DIR" .opencode/skills
# Потребительские файлы защищены от --delete (#37).
rsync -a --delete --exclude='.version' --exclude='.source' --exclude='exclusions.json' \
  "$tmp/canon/"   "$CANON_DIR/"
rsync -a --delete "$tmp/scripts/" "$CANON_DIR/scripts/"
for skill_dir in "$tmp/skills"/*/; do
  [[ -d "$skill_dir" ]] || continue
  rsync -a --delete "$skill_dir" ".opencode/skills/$(basename "$skill_dir")/"
done
# Штампы не входят в canon/ — перезаписываем после rsync:
printf "%s\n" "$TARGET" > "$STAMP"
echo "$CANON_URL" > "$SOURCE"

git add "$CANON_DIR" .opencode/skills
if git diff --cached --quiet; then
  echo "Содержимое канона $TARGET не отличается от установленного — коммит не нужен."
  exit 0
fi
git commit -q -m "convention: update $OLD → $TARGET"
git show --stat --oneline HEAD | sed -n '1,12p'

# Напомнить о локальных отступлениях: их нужно перепроверить против нового канона.
# Вывод — с осязаемыми названиями разделов канона: §2.4 → «Git-ветки, worktree и
# теги», §11.4 → «Скиллы — план-гейт» (имя — из заголовков свежего
# canon/convention.md). Отступления ищутся в строчной форме (`- §…`) и в
# табличной (строки таблицы отступлений, содержащие § в тексте).
if [[ -f plans/README.md && -f "$tmp/canon/convention.md" ]]; then
  CANON_TEXT="$tmp/canon/convention.md"
  # Разделы канона: sec_num[i] = номер, sec_title[i] = название (заголовки
  # ##/### с номером — «2.4. Git-ветки, worktree и теги»).
  nsec=0
  while IFS= read -r h; do
    h="${h#\#* }"
    case "$h" in [0-9]*) ;; *) continue ;; esac
    num="${h%% *}"
    title="${h#* }"
    num="${num%.}"
    [[ -n "$num" && -n "$title" ]] || continue
    nsec=$((nsec + 1))
    sec_num[nsec]="$num"
    sec_title[nsec]="$title"
  done < <(grep -E '^#+[[:space:]]+[0-9]' "$CANON_TEXT" 2>/dev/null)

  # Отступления: строчная форма (`- §…`) и табличная (строки таблицы
  # отступлений с § в тексте).
  DEVIATIONS="$(awk '/^## [Оо]тступления/{f=1; next} /^## /{f=0} f && ($0 ~ /^[ \t]*-[ \t]*§/ || ($0 ~ /^[ \t]*\|[ \t]*[0-9]+[ \t]*\|/ && $0 ~ /§/))' plans/README.md 2>/dev/null || true)"

  if [[ -n "$DEVIATIONS" ]]; then
    echo
    echo "Перепроверьте отступления от конвенции (plans/README.md) против $TARGET:"
    n=0
    while IFS= read -r line; do
      [[ -n "$line" ]] || continue
      # осязаемые названия: каждая §-ссылка строки → §… «название раздела»
      refs="$(grep -oE '§[0-9]+(\.[0-9]+)*' <<< "$line" 2>/dev/null | sort -u || true)"
      if [[ -n "$refs" ]]; then
        while IFS= read -r ref; do
          [[ -n "$ref" ]] || continue
          for ((si = 1; si <= nsec; si++)); do
            if [[ "${sec_num[si]}" == "${ref#§}" ]]; then
              line="${line//"$ref"/"$ref «${sec_title[si]}»"}"
              break
            fi
          done
        done <<< "$refs"
      fi
      n=$((n + 1))
      printf '[%s] %s\n' "$n" "$line"
    done <<< "$DEVIATIONS"
  fi
fi

# План-гейт нового канона по текущим планам потребителя.
GATE_RC=0
if [[ -d plans ]]; then
  echo
  if ! bash "$CANON_DIR/scripts/check.sh" plans; then
    GATE_RC=$?
    echo "check.sh завершился с кодом $GATE_RC" >&2
  fi
fi
if (( GATE_RC == 1 )); then
  echo
  echo "⚠ $VERB выполнен ($OLD → $TARGET), но план-гейт нового канона находит"
  echo "нарушения в планах (код 1). Исправьте планы или откатите коммит обновления."
  exit 1
elif (( GATE_RC > 1 )); then
  echo
  echo "Ошибка: план-гейт завершился аварийно (код $GATE_RC) — коммит обновления"
  echo "выполнен; проверьте установку канона или откатите коммит." >&2
  exit "$GATE_RC"
fi

echo
echo "$VERB: $OLD → $TARGET готов (коммит $(git rev-parse --short HEAD))."
