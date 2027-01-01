#!/usr/bin/env python3
"""Ветки из единиц планирования (§2.4): имена, создание, валидация, каденс.

Схема имён («одна единица — один вид ветки»):
  линия            dev/v<N>
  эпик             dev/epic/<E-ID>
  задача           dev/task/<подрелиз>.<n>
  багфикс (§2.3)   fix/<подрелиз>.<n>; задачи багфикс-подрелиза —
                   fix/<X.Y.Z>.<b|v><n> (ID <X.Y.Z>.b<n>, §2.3)

Использование (планы по умолчанию — plans/):
  branch.py name <ID> [--fix] [--plans DIR]     # имя ветки без создания
  branch.py create <ID> [--fix] [--base BRANCH] [--switch] [--plans DIR]
  branch.py validate [--strict] [--allow REGEX]...   # гейт имён веток для CI
  branch.py epics [--stale-days N]              # каденс слияния эпик-веток

Аргумент <ID>: задача 1.1.1, подрелиз 1.1 (→ линия dev/v1) или эпик E14.
"""

import argparse
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import plan_lib as pl

# Разрешённые схемы имён веток (§2.4 + типовые служебные).
DEFAULT_ALLOWED = [
    r"main",
    r"master",
    r"develop",
    r"dev/v\d+",
    r"dev/v\d+-bugfix",
    r"dev/epic/[A-Za-z0-9._-]+",
    r"dev/task/\d+(\.\d+)+",
    r"dev/task/E\d+\.\d+",
    r"fix/\d+(\.\d+)+",
    r"fix/E\d+\.\d+",
    r"fix/[A-Za-z0-9._-]+",
    r"hotfix/.+",
    r"release/.+",
]


def fail(message, code=1):
    print(f"Ошибка: {message}", file=sys.stderr)
    sys.exit(code)


def git(*args):
    try:
        result = subprocess.run(
            ["git", *args], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        fail("git не найден в PATH")
    if result.returncode != 0:
        fail(f"git {' '.join(args[:2])}…: {result.stderr.strip()}")
    return result.stdout.strip()


def branch_name(target, plans_dir, fix=False):
    """Имя ветки по единице планирования (§2.4)."""
    if pl.EPIC_ID_RE.match(target):
        return f"dev/epic/{target}"
    if pl.PODRELIZ_RE.match(target):  # подрелиз X.y → его линия dev/v<X>
        return f"dev/v{target.split('.')[0]}"
    tasks = pl.collect_tasks(plans_dir)
    if pl.BUGFIX_TASK_RE.match(target):  # <X.Y.Z>.b<n> / .v<n> — багфикс (§2.3)
        if target not in tasks:
            fail(f"багфикс-задача {target} не найдена в планах")
        return f"fix/{target}"  # багфикс-задача — fix/<ID> (§2.4)
    if pl.ID_RE.match(target) or pl.EPIC_TASK_RE.match(target):
        if target not in tasks:
            fail(f"задача {target} не найдена в планах; создайте её: plan.py add …")
        return f"fix/{target}" if fix else f"dev/task/{target}"
    fail(f"{target} не является задачей (X.y.n), подрелизом (X.y, X.Y.Z) или эпиком (E<n>)")


def default_base(target):
    """Базовая ветка: линия задачи; для эпика — не выводится, требует --base."""
    if pl.ID_RE.match(target) or pl.PODRELIZ_RE.match(target):
        return f"dev/v{target.split('.')[0]}"
    return None


def branch_exists(name):
    return subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"],
        capture_output=True,
    ).returncode == 0


def cmd_name(args):
    print(branch_name(args.target, args.plans, fix=args.fix))
    return 0


def cmd_create(args):
    name = branch_name(args.target, args.plans, fix=args.fix)
    if branch_exists(name):
        fail(f"ветка {name} уже существует")
    base = args.base or default_base(args.target)
    if base is None:
        fail("для эпик-ветки укажите базу явно: --base dev/v<N> (линия эпика)")
    if not branch_exists(base):
        fail(f"базовая ветка {base} не существует; создайте линию или укажите --base")
    git("branch", name, base)
    print(f"Создана ветка {name} от {base}")
    if args.switch:
        git("checkout", name)
        print(f"Переключено на {name}")
    print(f"Возьмите задачу в работу: plan.py status {args.target} 🚧")
    return 0


def cmd_validate(args):
    allowed = DEFAULT_ALLOWED + list(args.allow or [])
    branches = git("branch", "--format=%(refname:short)").splitlines()
    violations = []
    for name in branches:
        name = name.strip()
        if not any(re.fullmatch(pattern, name) for pattern in allowed):
            violations.append(name)
    if violations:
        print("Ветки вне схемы §2.4:")
        for name in violations:
            print(f"  {name}")
        print("Ожидаемые схемы: " + "; ".join(allowed))
        if args.strict:
            return 1
    else:
        print(f"Все ветки ({len(branches)}) соответствуют схеме §2.4.")
    return 0


def cmd_epics(args):
    branches = [b.strip() for b in git("branch", "--format=%(refname:short)").splitlines()]
    epics = [b for b in branches if b.startswith("dev/epic/")]
    if not epics:
        print("Эпик-ветки (dev/epic/*) не найдены.")
        return 0
    today = date.today()
    stale_found = False
    print(f"{'ветка':<30} {'последний коммит':<18} возраст")
    for name in epics:
        last = git("log", "-1", "--format=%cs", name)
        days = (today - date.fromisoformat(last)).days if last else "—"
        mark = ""
        if isinstance(days, int) and days > args.stale_days:
            mark = "  ⚠ дрейф от линии (каденс слияния §2.4: мерж минимум раз в подрелиз)"
            stale_found = True
        print(f"{name:<30} {last:<18} {days} дн.{mark}")
    if stale_found:
        print("Совет: ведите эпик в ветке линии под feature flag (§2.4, v3.3) "
              "или смержите частичный MR.")
    return 0


def main(argv):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--plans", default=None, help="каталог планов (по умолчанию plans/)")

    parser = argparse.ArgumentParser(
        description="Ветки из единиц планирования конвенции (§2.4).",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("name", parents=[common], help="имя ветки для задачи/эпика/линии")
    p.add_argument("target")
    p.add_argument("--fix", action="store_true", help="багфикс: fix/<ID> вместо dev/task/<ID>")
    p.set_defaults(func=cmd_name)

    p = sub.add_parser("create", parents=[common], help="создать ветку от линии")
    p.add_argument("target")
    p.add_argument("--fix", action="store_true", help="багфикс: fix/<ID>")
    p.add_argument("--base", default=None, help="базовая ветка (по умолчанию dev/v<N>)")
    p.add_argument("--switch", action="store_true", help="переключиться на новую ветку")
    p.set_defaults(func=cmd_create)

    p = sub.add_parser("validate", parents=[common], help="проверить имена всех локальных веток")
    p.add_argument("--strict", action="store_true", help="код возврата 1 при нарушениях (CI)")
    p.add_argument("--allow", action="append", help="дополнительный regex разрешённой ветки")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("epics", parents=[common], help="эпик-ветки и возраст последнего коммита")
    p.add_argument("--stale-days", type=int, default=30, help="порог дрейфа, дней")
    p.set_defaults(func=cmd_epics)

    args = parser.parse_args(argv)
    args.plans = Path(args.plans or "plans")
    if args.func in (cmd_name, cmd_create) and not args.plans.exists():
        fail(f"каталог планов не найден: {args.plans}")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
