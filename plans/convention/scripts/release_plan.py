#!/usr/bin/env python3
"""Релизный поезд (§15.1, направление 1): план релизов по каденции, схемы версионирования.

Формирует план ближайших релизов из открытых задач планов и распределяет их
по слотам такта с учётом зависимостей (§7.1) и ёмкости слота. Режим
`--bugfix X.Y.Z` собирает багфикс-задачи (§2.3) в багфикс-релиз.

Схемы версионирования релизов (§15.6):
  semver  — MAJOR.MINOR.PATCH: слот такта = MINOR+1, багфикс = PATCH+1
            (в экосистеме — нечётный PATCH по ADR-0034, §2.3);
  calver  — YY.0M.MICRO от даты слота (CalVer, calver.org; unpadded —
            совместимо с SemVer; MICRO для нескольких релизов в месяце);
  evover  — EPOCH.PERIOD.GENERATION (EvoVer, habr 2026-01): несовместимые
            изменения — под новым именем (SPECIES), решается владельцем.

Определение схемы (`--detect`) — по секциям подрелизов планов и git-тегам;
смена схемы (`--switch SCHEME`) — миграционный план с guard монотонности
(версия не может пойти назад) и чек-листом.

Использование:
  release_plan.py [PLANS_DIR] [--cadence week|month|quarter] [--from YYYY-MM-DD]
                  [--releases N] [--capacity N] [--scheme auto|semver|calver|evover]
                  [--bugfix-policy oddpatch|next] [--json]
  release_plan.py PLANS_DIR --detect [--json]
  release_plan.py PLANS_DIR --switch calver [--cadence …] [--json]
  release_plan.py PLANS_DIR --bugfix X.Y.Z [--bugfix-policy oddpatch|next] [--json]
"""

import argparse
import calendar
import json
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import plan_lib as pl

BUGFIX_TASK_RE = pl.BUGFIX_TASK_RE
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
CALVER_RE = re.compile(r"^(\d{2,4})\.(\d{1,2})(?:\.(\d{1,3}))?$")
TODAY = date.today()


# --- Каденция ----------------------------------------------------------------

def add_months(d, months):
    y, m = d.year, d.month + months
    y += (m - 1) // 12
    m = (m - 1) % 12 + 1
    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day)


def next_slot_date(d, cadence):
    if cadence == "week":
        return d + timedelta(days=7)
    if cadence == "month":
        return add_months(d, 1)
    if cadence == "quarter":
        return add_months(d, 3)
    raise ValueError(f"неизвестная каденция: {cadence}")


def period_ordinal(d, cadence):
    """Порядковый номер периода в году (для EvoVer PERIOD)."""
    if cadence == "quarter":
        return (d.month - 1) // 3 + 1
    if cadence == "month":
        return d.month
    return int(d.strftime("%W")) + 1  # неделя (strftime %W, пн-старт)


# --- Версии ------------------------------------------------------------------

def semver_tuple(v):
    m = SEMVER_RE.match(v)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def version_key(v):
    """Числовой ключ для guard монотонности (плюс строка для сложных случаев)."""
    t = semver_tuple(v)
    if t:
        return t
    parts = []
    for seg in v.split("."):
        parts.append(int(seg)) if seg.isdigit() else parts.append(0)
    return tuple(parts) if parts else (0,)


def looks_calver(v):
    m = CALVER_RE.match(v)
    if not m:
        return False
    maj = int(m.group(1))
    mon = int(m.group(2))
    if maj >= 2000:
        year_ok = maj <= TODAY.year + 1
    else:  # YY/0Y — относительно 2000 (calver.org)
        year_ok = 0 <= maj <= TODAY.year % 100 + 1
    return year_ok and 1 <= mon <= 12


def looks_semver(v):
    return bool(SEMVER_RE.match(v))


def repo_root_for(plans_dir):
    """Корень git-репозитория, содержащего plans_dir, — источник тегов линии.
    None — plans_dir вне git-репозитория."""
    p = Path(plans_dir).resolve()
    for cand in [p, *p.parents]:
        if (cand / ".git").exists():
            return cand
    return None


def detect_lines(plans_dir):
    """Линии в plans_dir (§5, многолинейная раскладка): подкаталоги-версии
    ``X.Y.Z`` с файлами планов. Плоская раскладка (§5.4, одна линия) → ``[]``."""
    lines = []
    for child in sorted(plans_dir.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if child.name in ("convention", "status", "archive"):
            continue
        if not pl.PODRELIZ_RE.match(child.name):
            continue
        if any(pl.iter_markdown_files(child)):
            lines.append(child.name)
    return lines


def detect_scheme(plans_dir, line=None):
    """Определение схемы по секциям подрелизов планов и git-тегам.

    ``line`` — линия (§5, многолинейная раскладка): секции подрелизов и
    git-теги — только этой линии, теги берутся из репозитория планов
    (ранее — из CWD-репозитория: регрессия 4.6.1.b2). Возвращает
    (scheme, evidence): scheme — semver/calver/mixed/unknown.
    CalVer-признак: версии вида YY.0M[.MICRO]/YYYY.0M…, согласованные с
    календарём (год ≤ текущий+1, месяц 1–12). Остальное числовое — SemVer
    (или EvoVer — различить можно только владельцем, §15.6).
    """
    root = plans_dir if line is None else plans_dir / line
    versions = []
    for path in pl.iter_markdown_files(root):
        for _, pid, _ in pl.parse_podreliz_headings(path.read_text(encoding="utf-8")):
            versions.append(pid)
    git_root = repo_root_for(plans_dir)
    try:
        r = subprocess.run(
            ["git", "tag", "-l", "--sort=-creatordate"],
            capture_output=True, text=True, check=False, cwd=git_root,
        )
        if r.returncode == 0:
            major = line.split(".")[0] if line else None
            for tag in r.stdout.split():
                v = tag.lstrip("v")
                if major and v.split(".")[0] != major:
                    continue
                versions.append(v)
    except FileNotFoundError:
        pass
    versions = [v for v in versions if re.match(r"^\d+(\.\d+){1,3}$", v)]

    calver = [v for v in versions if looks_calver(v)]
    other = [v for v in versions if not looks_calver(v)]
    if versions and len(calver) == len(versions):
        return "calver", {"versions": versions, "calver_versions": calver}
    if versions and not calver:
        return "semver", {"versions": versions, "semver_versions": other}
    if versions:
        return "mixed", {"versions": versions,
                         "calver_versions": calver, "semver_versions": other}
    return "unknown", {"versions": []}


def recommend_scheme():
    """Рекомендация по calver.org «When to use CalVer?» и sbarnea (SemVer vs CalVer)."""
    return (
        "Выбор схемы (calver.org «When to use CalVer?», sbarnea «SemVer vs CalVer»):\n"
        "- SemVer (MAJOR.MINOR.PATCH) — библиотеки и API: мажор кодирует\n"
        "  несовместимые изменения; возраст версии не передаётся.\n"
        "- CalVer (YY.0M.MICRO, стиль pip — sbarnea; unpadded — совместимо с SemVer)\n"
        "  — приложения, документация, контент: версия отражает дату и возраст;\n"
        "  несовместимость версией НЕ передаётся — нужен changelog и политика\n"
        "  устареваний (например, год + два релиза — Twisted).\n"
        "- EvoVer (habr 982740, EPOCH.PERIOD.GENERATION + SPECIES): несовместимое\n"
        "  изменение = новый вид под новым именем; несколько мажорных линий живут\n"
        "  одновременно.\n"
        "Критерии CalVer: растущий охват, нетехническая аудитория, внешние\n"
        "события двигают релизы (поддержка, безопасность, регуляторика).\n"
        "Требования к любой схеме (habr 982740): числовая, монотонная,\n"
        "алгоритмически вычисляемая, воспроизводимая, части несут смысл,\n"
        "несовместимость отражается."
    )


# --- Генерация версий слотов -------------------------------------------------

def semver_slot_versions(base, slots):
    maj, minor, patch = semver_tuple(base) if semver_tuple(base) else (0, 1, 0)
    versions = []
    for i in range(slots):
        versions.append(f"{maj}.{minor + 1 + i}.0")
    return versions


def calver_slot_versions(dates):
    """CalVer YY.M[.MICRO] от даты слота (unpadded — совместимо с SemVer,
    calver.org v26; MICRO — несколько релизов в одном месяце)."""
    versions = []
    micro = {}
    for d in dates:
        yy = d.year % 100
        key = (yy, d.month)
        micro[key] = micro.get(key, 0) + 1
        if micro[key] == 1:
            versions.append(f"{yy}.{d.month}")
        else:
            versions.append(f"{yy}.{d.month}.{micro[key] - 1}")
    return versions


def evover_slot_versions(dates, cadence):
    versions = []
    generations = {}
    for d in dates:
        epoch = d.year % 100
        period = period_ordinal(d, cadence)
        key = (epoch, period)
        generations[key] = generations.get(key, 0) + 1
        versions.append(f"{epoch}.{period}.{generations[key] - 1}")
    return versions


def slot_versions(scheme, dates, base_semver, cadence):
    if scheme == "semver":
        return semver_slot_versions(base_semver, len(dates))
    if scheme == "calver":
        return calver_slot_versions(dates)
    if scheme == "evover":
        return evover_slot_versions(dates, cadence)
    raise ValueError(scheme)


def next_bugfix_version(base, scheme, odd_patch=True):
    """Багфикс-версия от базового подрелиза:
    semver — нечётный PATCH (§2.3, ADR-0034) или PATCH+1 (--bugfix-policy next);
    calver — следующий MICRO от даты-базы (YYYY.0M.0D[.MICRO] — calver.org);
    evover — GENERATION+1."""
    if scheme == "calver":
        m = re.match(r"^(\d{2,4})\.(\d{1,2})(?:\.(\d{1,3}))?$", base)
        if not m:
            return None
        micro = int(m.group(3)) if m.group(3) else 0
        return f"{m.group(1)}.{m.group(2)}.{micro + 1}"
    if scheme == "evover":
        parts = base.split(".")
        if len(parts) < 3:
            return None
        gen = int(parts[-1]) + 1
        return ".".join(parts[:-1] + [str(gen)])
    t = semver_tuple(base)
    if not t:
        return None
    if odd_patch:  # §2.3, ADR-0034: багфикс-подрелиз — нечётный PATCH
        patch = t[2] + 1 if t[2] % 2 == 0 else t[2] + 2
    else:
        patch = t[2] + 1
    return f"{t[0]}.{t[1]}.{patch}"


# --- Сбор открытых задач -----------------------------------------------------

def task_sort_key(task_id):
    """Канонический порядок ID (см. ``plan_lib.task_sort_key``): эпики
    ``E<n>.<k>`` первыми, затем числовые и легаси-ID; нечисловые сегменты
    (§2.3/§9.6: ``2.7.3.b1``) не роняют сортировку."""
    return pl.task_sort_key(task_id)


def cell(task, keyword, default="—"):
    idx = pl.column_index(task["header"], keyword)
    if idx is None:
        return default
    return task["cells"][idx].strip() or default


def collect_open(tasks):
    open_map = {}
    for task_id, task in tasks.items():
        status_cell = pl.status_of(task) or ""
        if pl.STATUS_DONE in status_cell:
            continue
        name = cell(task, "задач")
        open_map[task_id] = {
            "id": task_id,
            "name": name,
            "status": pl.status_primary(status_cell) or "—",
            "deps": pl.task_deps(task),
            "podreliz": task.get("podreliz") or "—",
            "bugfix": bool(BUGFIX_TASK_RE.match(task_id))
                      or "багфикс" in name.casefold(),
        }
    return open_map


def assign_slots(open_map, slots, capacity):
    slot_load = [0] * slots
    assigned = {}
    pending = sorted(open_map, key=task_sort_key)

    def deps_state(tid):
        top = -1
        for dep in open_map[tid]["deps"]:
            if dep not in open_map:
                continue
            if dep not in assigned:
                return False, top
            top = max(top, assigned[dep])
        return True, top

    changed = True
    while pending and changed:
        changed = False
        for tid in list(pending):
            ready, top = deps_state(tid)
            if not ready:
                continue
            slot = max(top + 1, 0)
            while slot < slots - 1 and slot_load[slot] >= capacity:
                slot += 1
            if slot_load[slot] >= capacity:
                continue
            slot_load[slot] += 1
            assigned[tid] = slot
            pending.remove(tid)
            changed = True
    return assigned, slot_load, pending


def build_train(open_map, cadence, anchor, slots, capacity):
    dates = [anchor]
    for _ in range(slots - 1):
        dates.append(next_slot_date(dates[-1], cadence))
    assigned, slot_load, pending = assign_slots(open_map, slots, capacity)
    releases = []
    for i, d in enumerate(dates):
        ids = sorted([t for t, s in assigned.items() if s == i], key=task_sort_key)
        releases.append({"slot": i + 1, "date": d.isoformat(), "tasks": ids})
    return releases, sorted(pending, key=task_sort_key), dates


def split_predefined(open_map):
    """Разделение открытых задач: с предопределённым подрелизом (секции
    ``X.Y.Z`` в patch-plan линии, §15.2) и без него (задачи эпик-планов и
    новые — podreliz None, §6.1/§9.6)."""
    planned, free = {}, []
    for tid, t in open_map.items():
        p = t["podreliz"]
        if p and re.match(r"^\d+\.\d+(\.\d+)?$", p):
            planned.setdefault(p, []).append(tid)
        else:
            free.append(tid)
    return planned, sorted(free, key=task_sort_key)


def build_train_predefined(open_map, planned, free, cadence, anchor, capacity):
    """Поезд по предопределённым подрелизам линии (§15.1/§15.2): состав слота
    зафиксирован в patch-plan — версии **не генерируются**; даты слотов — по
    такте от якоря. Задачи без подрелиза — вне слотов (перенос: plan.py
    transfer)."""
    pods = sorted(planned, key=version_key)
    dates = [anchor]
    for _ in pods[1:]:
        dates.append(next_slot_date(dates[-1], cadence))
    releases = []
    for i, pod in enumerate(pods):
        ids = sorted(planned[pod], key=task_sort_key)
        releases.append({
            "slot": i + 1,
            "date": dates[i].isoformat(),
            "version": pod,
            "tasks": ids,
            "over_capacity": len(ids) > capacity,
        })
    return releases, free


# --- Вывод -------------------------------------------------------------------

def train_markdown(releases, tail, open_map, cadence, anchor, capacity,
                   scheme, versions, line=None, predefined=False):
    lines = [
        f"# План релизов (§15.1) — каденция: {cadence} · схема версионирования: {scheme}"
        + (f" · линия: {line}" if line else ""),
        "",
        f"Якорь: {anchor.isoformat()} · слотов: {len(releases)} · "
        f"ёмкость слота: {capacity} · открытых задач: {len(open_map)}"
        + (" · подрелизы слотов предопределены patch-plan линии (§15.2)"
           if predefined else ""),
        "",
        "| Слот | Дата | Версия | Задач | ID задач |",
        "|---|---|---|---|---|",
    ]
    for r in releases:
        ids = ", ".join(r["tasks"]) if r["tasks"] else "—"
        lines.append(f"| R{r['slot']} | {r['date']} | {r['version']} | {len(r['tasks'])} | {ids} |")
    if tail:
        reason = ("нет подрелиза — перенести в подрелиз линии: "
                  "plan.py transfer <ID> <X.Y.Z>" if predefined else
                  "цикл зависимостей или переполнен горизонт "
                  f"{len(releases)} слотов")
        lines += ["", "### Вне слотов", ""]
        for tid in tail:
            lines.append(f"- ⚠ {tid} — {reason}")
    lines += ["", "## Состав слотов", ""]
    for r in releases:
        lines.append(f"### Слот R{r['slot']} — {r['date']} — версия {r['version']}")
        lines.append("")
        if r.get("over_capacity"):
            lines.append(f"⚠ задач {len(r['tasks'])} > ёмкости слота {capacity} "
                         f"(§15.1) — состав фиксирует владелец линии.")
            lines.append("")
        if not r["tasks"]:
            lines.append("_пусто — подтянет задачи из следующих подрелизов (§15.1)_")
            lines.append("")
            continue
        lines.append("| ID | Задача | Статус | Подрелиз | Зависит от |")
        lines.append("|---|---|---|---|---|")
        for tid in r["tasks"]:
            t = open_map[tid]
            deps = ", ".join(t["deps"]) if t["deps"] else "—"
            lines.append(f"| {tid} | {t['name']} | {t['status']} | {t['podreliz']} | {deps} |")
        lines.append("")
    if predefined:
        lines.append("Состав слотов — предопределённые подрелизы линии (§15.2): "
                     "новые задачи в них не добавляются; задачи без подрелиза — "
                     "перенести (`plan.py transfer`) или в следующий слот по такте.")
    else:
        lines.append("Перед фиксацией состава слота — дата фиксации (§15.2): "
                     "перенести подтверждённые задачи в `patch-plan.md` подрелиза "
                     "(`plan.py add`/`transfer`), новые — только в следующий слот. "
                     "Версия слота — по схеме версионирования §15.6.")
    return "\n".join(lines) + "\n"


def bugfix_markdown(base, target_version, items, anchor):
    """Отчёт режима `--bugfix X.Y.Z` (§2.3, ADR-0034): версия багфикс-релиза,
    собранные багфикс-задачи и напоминание о выкате вне такты §15.1."""
    lines = [
        f"# Багфикс-релиз (§2.3, ADR-0034) — база {base} → версия {target_version}",
        "",
        f"Якорь: {anchor.isoformat()} · багфикс-задач: {len(items)}",
        "",
    ]
    if items:
        lines += [
            "| ID | Задача | Статус | Подрелиз |",
            "|---|---|---|---|",
        ]
        for tid in sorted(items, key=task_sort_key):
            t = items[tid]
            lines.append(f"| {tid} | {t['name']} | {t['status']} | {t['podreliz']} |")
    else:
        lines.append("_Багфикс-задачи не найдены (ID-серия `<X.Y.Z>.<b|v><n>` "
                     "или «багфикс» в формулировке, открытые — §2.3)._")
    lines += [
        "",
        "Выкат багфикс-релиза — **вне такты** §15.1: по активации резерва. "
        "Изоляция — ветка `fix/<X.Y.Z>` от тега (§2.4), слияние в линию, "
        "тег `v<версия>`.",
    ]
    return "\n".join(lines) + "\n"


def switch_markdown(detected, evidence, target, dates, versions, latest, guard_ok):
    lines = [
        f"# Миграция схемы версионирования: {detected} → {target} (§15.6)",
        "",
        f"История версий: {', '.join(evidence.get('versions', [])) or '—'}",
        f"Последняя версия: {latest or '—'}",
        "",
        "## Версии ближайших слотов под новую схему",
        "",
        "| Слот | Дата | Версия |",
        "|---|---|---|",
    ]
    for d, v in zip(dates, versions):
        lines.append(f"| — | {d.isoformat()} | {v} |")
    lines += ["", f"Guard монотонности: {'пройден — первая версия новой схемы больше последней' if guard_ok else '⚠ НАРУШЕН: первая версия новой схемы меньше/равна последней — выберите более поздний якорь или схему'}"]
    lines += ["", "## Чек-лист миграции (§15.6)"]
    lines += [
        "1. Миграционная записка в `CHANGELOG.md` линии (мажор/минор — по решению владельца).",
        "2. Новые подрелизы создаются сразу в новой схеме; старые секции не переписываются (§1.4).",
        "3. Теги: новая схема тегами `v<версия>`; при необходимости — псевдоним последнего старого тега.",
        "4. Потребители уведомляются (ссылка на эту миграционную записку в шапках инстансов).",
        "5. `summary.py`/`release_plan.py` продолжают работать: версии — непрозрачные строки, гейт не привязан к схеме.",
    ]
    if target == "calver":
        lines += [
            "",
            "Напоминание (calver.org): версия не передаёт несовместимые изменения —",
            "введите changelog и политику устареваний; unpadded (YY.0M) совместим с SemVer,",
            "padded (YY.0M с нулём) — для лексической сортировки в именах файлов/тегов.",
        ]
    if target == "evover":
        lines += ["", "Напоминание (EvoVer, habr 982740): несовместимое изменение = новый SPECIES (имя продукта); EPOCH — год, PERIOD — период каденции, GENERATION — порядковый номер."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Релизный поезд: план релизов по каденции, багфикс-релизы, схемы версионирования (§15.1, §15.6, §2.3).")
    parser.add_argument("plans", nargs="?", default="plans", help="каталог планов")
    parser.add_argument("--cadence", choices=("week", "month", "quarter"),
                        default="month", help="частота выпуска (§15.1)")
    parser.add_argument("--from", dest="anchor", default=None,
                        help="дата первого релиза (ГГГГ-ММ-ДД, по умолчанию сегодня)")
    parser.add_argument("--releases", type=int, default=4, help="число слотов (по умолчанию 4)")
    parser.add_argument("--capacity", type=int, default=8,
                        help="ёмкость слота: максимум открытых задач (по умолчанию 8)")
    parser.add_argument("--scheme", choices=("auto", "semver", "calver", "evover"),
                        default="auto", help="схема версионирования слотов (§15.6; auto — определить)")
    parser.add_argument("--bugfix", metavar="X.Y.Z", default=None,
                        help="режим багфикс-релиза: базовый подрелиз (§2.3)")
    parser.add_argument("--bugfix-policy", choices=("oddpatch", "next"), default="oddpatch",
                        help="semver-политика багфикса: нечётный PATCH (§2.3, по умолчанию) или PATCH+1")
    parser.add_argument("--detect", action="store_true",
                        help="определить схему версионирования по истории (планы + git-теги)")
    parser.add_argument("--switch", metavar="SCHEME", default=None,
                        help="миграционный план смены схемы (§15.6): semver|calver|evover")
    parser.add_argument("--line", metavar="ЛИНИЯ", default=None,
                        help="линия §5 (многолинейная раскладка, напр. 3.0.0): "
                             "задачи/подрелизы/версии слотов — только этой линии")
    parser.add_argument("--json", action="store_true",
                        help="машинночитаемый вывод для агентов и CI")
    args = parser.parse_args(argv)

    anchor = date.fromisoformat(args.anchor) if args.anchor else date.today()
    if args.releases < 1 or args.capacity < 1:
        print("Ошибка: --releases и --capacity должны быть ≥ 1", file=sys.stderr)
        return 2
    plans_dir = Path(args.plans)
    if not plans_dir.exists():
        print(f"Ошибка: каталог планов не найден: {plans_dir}", file=sys.stderr)
        return 2

    # --- линия (§5, многолинейная раскладка) ---
    lines = detect_lines(plans_dir)
    line = None
    if args.line:
        if not lines:
            print("Ошибка: плоская раскладка (§5.4, одна линия) — "
                  "--line не применяется", file=sys.stderr)
            return 2
        if args.line not in lines:
            print(f"Ошибка: линия {args.line} не найдена. Линии: {', '.join(lines)}",
                  file=sys.stderr)
            return 2
        line = args.line
    elif lines:
        print("Ошибка: многолинейная раскладка §5 — укажите линию: --line "
              + " | ".join(lines), file=sys.stderr)
        return 2

    tasks = pl.collect_tasks(plans_dir / line if line else plans_dir)

    detected, evidence = detect_scheme(plans_dir, line=line)
    base_semver = max(evidence.get("versions", []), key=version_key,
                      default="0.1.0")

    # --- режим: определение схемы ---
    if args.detect:
        payload = {"detected": detected, "evidence": evidence,
                   "recommendation": recommend_scheme()}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"Определённая схема: {detected}")
            print(f"История версий: {', '.join(evidence.get('versions', [])) or '—'}")
            if detected == "mixed":
                print("⚠ Смешанная история — рекомендуется миграция на одну схему (--switch).")
            print()
            print(payload["recommendation"])
        return 0

    # --- режим: миграция схемы ---
    if args.switch:
        target = args.switch
        if target not in ("semver", "calver", "evover"):
            print(f"Ошибка: неизвестная схема {target}", file=sys.stderr)
            return 2
        latest = max(evidence.get("versions", []), key=version_key, default=None)
        dates = [anchor]
        for _ in range(args.releases - 1):
            dates.append(next_slot_date(dates[-1], args.cadence))
        versions = slot_versions(target, dates, latest or "0.1.0", args.cadence)
        guard_ok = bool(versions) and (not latest or
                                       version_key(versions[0]) > version_key(latest))
        if args.json:
            print(json.dumps({
                "mode": "switch", "detected": detected, "target": target,
                "latest": latest, "guard_monotonic": guard_ok,
                "slots": [{"date": d.isoformat(), "version": v}
                          for d, v in zip(dates, versions)],
                "checklist": [
                    "миграционная записка в CHANGELOG линии",
                    "новые подрелизы — сразу в новой схеме; старые не переписывать (§1.4)",
                    "теги v<версия>; при необходимости псевдоним последнего старого тега",
                    "уведомить потребителей (шапки инстансов)",
                ],
            }, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(switch_markdown(detected, evidence, target,
                                             dates, versions, latest, guard_ok))
        return 0

    # --- режим: багфикс-релиз ---
    if args.bugfix:
        scheme = detected if args.scheme == "auto" else args.scheme
        if scheme == "mixed":
            print("Ошибка: схема смешанная — укажите явно: --scheme semver|calver|evover", file=sys.stderr)
            return 2
        target_version = next_bugfix_version(args.bugfix, scheme,
                                             odd_patch=(args.bugfix_policy == "oddpatch"))
        if not target_version:
            print(f"Ошибка: база {args.bugfix} не соответствует схеме {scheme}", file=sys.stderr)
            return 2
        items = {tid: t for tid, t in collect_open(tasks).items() if t["bugfix"]}
        if args.json:
            print(json.dumps({
                "mode": "bugfix", "scheme": scheme, "base": args.bugfix,
                "target_version": target_version, "anchor": anchor.isoformat(),
                "line": line,
                "tasks": [
                    {"id": tid, "name": t["name"], "status": t["status"],
                     "podreliz": t["podreliz"]}
                    for tid in sorted(items, key=task_sort_key)
                ],
            }, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(bugfix_markdown(args.bugfix, target_version, items, anchor))
        return 0

    # --- режим: релизный поезд ---
    scheme = detected if args.scheme == "auto" else args.scheme
    if scheme == "mixed":
        print("Ошибка: схема смешанная — укажите явно: --scheme semver|calver|evover "
              "(или выполните миграцию: release_plan.py --switch …)", file=sys.stderr)
        return 2
    if scheme == "unknown":
        scheme = "semver"

    open_map = collect_open(tasks)
    planned, free = split_predefined(open_map)
    predefined = bool(planned)
    if predefined:
        releases, tail = build_train_predefined(open_map, planned, free,
                                                args.cadence, anchor, args.capacity)
        versions = [r["version"] for r in releases]
    else:
        releases, tail, dates = build_train(open_map, args.cadence, anchor,
                                            args.releases, args.capacity)
        versions = slot_versions(scheme, dates, base_semver, args.cadence)
        for r, v in zip(releases, versions):
            r["version"] = v

    if args.json:
        print(json.dumps({
            "mode": "train", "cadence": args.cadence, "anchor": anchor.isoformat(),
            "capacity": args.capacity, "scheme": scheme,
            "versions": versions, "open_tasks": len(open_map),
            "line": line, "predefined": predefined,
            "releases": [
                {"slot": r["slot"], "date": r["date"], "version": r["version"],
                 "tasks": r["tasks"]}
                for r in releases
            ],
            "unassigned": tail,
        }, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(train_markdown(releases, tail, open_map,
                                        args.cadence, anchor, args.capacity,
                                        scheme, versions,
                                        line=line, predefined=predefined))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
