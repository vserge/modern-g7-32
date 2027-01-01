#!/usr/bin/env python3
"""Управление задачами патч-планов конвенции.

Автоматизирует правки таблиц в репозитории-потребителе, сохраняя принцип
«артефакты — текст в git»: скрипт редактирует те же таблицы, что проверяет
план-гейт plan-table-integrity, и после каждой мутации запускает гейт.

Использование (планы по умолчанию — plans/, как в репозитории-потребителе):
  plan.py next-id <подрелиз | эпик> [--plans DIR]
  plan.py add <подрелиз | эпик> "<название>" [--into X.Y.Z] [--depends ID,ID]
              [--status СТАТУС] [--plans DIR]
  plan.py status <ID> <СТАТУС> [--force] [--plans DIR]
  plan.py report <ID> [--date ГГГГ-ММ-ДД] [--plans DIR]
  plan.py transfer <ID> <новый-подрелиз> [--plans DIR]
  plan.py show [--podreliz X.Y.Z] [--plans DIR]

ID задач (§9.6): задачи эпика — E<n>.<k> (ID сохраняется при переносе,
подрелиз — секция размещения, укажите --into); задачи вне эпиков —
<подрелиз>.<n> (легаси-схема). Обе схемы валидны одновременно.
Статусы (§3): 🔎 открытый вопрос, 🚧 в работе, ⏳ перенесено, ✅ закрыто.
При ✅ в пустую колонку «Отчёт» автоматически ставится сегодняшняя дата.

Примеры:
  plan.py add 2.0 "Синхронизация после восстановления сети" --depends 1.1.2
  plan.py add E5 --into 4.0.0 "Дизайн схемы миграции"
  plan.py status 1.1.1 🚧
  plan.py transfer 1.0.2 1.1          # легаси: ⏳ ↪ <новый ID>
  plan.py transfer E5.1 4.0.0         # v4.0: строка перемещается, ID сохранён
"""

import argparse
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import plan_lib as pl


def fail(message, code=1):
    print(f"Ошибка: {message}", file=sys.stderr)
    sys.exit(code)


def load_lines(path):
    return path.read_text(encoding="utf-8").splitlines()


def save_lines(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def row_line(header_cells, values):
    return "| " + " | ".join(values) + " |"


def build_row(header_cells, task_id, name, status, deps, report="—"):
    """Собирает строку таблицы по колонкам заголовка."""
    values = []
    deps_text = ", ".join(deps) if deps else "—"
    for i, header in enumerate(header_cells):
        h = header.strip().casefold()
        if i == 0:
            values.append(task_id)
        elif "задач" in h:
            values.append(name)
        elif "статус" in h:
            values.append(status)
        elif "зависит" in h:
            values.append(deps_text)
        elif "отч" in h:
            values.append(report)
        else:
            values.append("—")
    return row_line(header_cells, values)


def find_podreliz_table(plans_dir, podreliz):
    """(path, lines, header_cells, line_после_которой_вставлять) для секции подрелиза."""
    found_section = False
    for path in pl.iter_markdown_files(plans_dir):
        text = path.read_text(encoding="utf-8")
        headings = {line_no: pid for line_no, pid, _ in pl.parse_podreliz_headings(text)}
        if podreliz in headings.values():
            found_section = True
        section_lines = sorted(ln for ln, pid in headings.items() if pid == podreliz)
        if not section_lines:
            continue
        for table in pl.parse_tables(text):
            if not pl.is_task_table(table.header_cells):
                continue
            above = [ln for ln in section_lines if ln < table.header_line]
            if not above:
                continue
            last_ln = table.rows[-1][0] if table.rows else table.header_line + 1
            # last_ln — 1-based номер последней строки таблицы; для пустой
            # таблицы — строка разделителя. lines.insert(last_ln, …) вставляет
            # элемент ПОСЛЕ строки с этим номером (индекс last_ln в 0-based
            # списке стоит сразу за ней), т.е. новой задачи оказываются
            # последней строкой таблицы.
            return path, load_lines(path), table.header_cells, last_ln
    if found_section:
        fail(f"в секции подрелиза {podreliz} нет таблицы задач (см. templates/patch-plan.md)")
    known = sorted(
        {pid for p in pl.iter_markdown_files(plans_dir)
         for _, pid, _ in pl.parse_podreliz_headings(p.read_text(encoding="utf-8"))}
    )
    fail(f"секция подрелиза {podreliz} не найдена; есть: {', '.join(known) or 'ни одной'}")


def next_id(plans_dir, target):
    """Следующий ID: E<n>.<k> для эпика, <подрелиз>.<n> для подрелиза (§9.6)."""
    tasks = pl.collect_tasks(plans_dir)
    prefix = f"{target}."
    top = 0
    for task_id in tasks:
        if task_id.upper().startswith(prefix.upper()):
            tail = task_id[len(prefix):]
            if tail.isdigit():
                top = max(top, int(tail))
    return f"{prefix}{top + 1}"


def get_task(plans_dir, task_id):
    tasks = pl.collect_tasks(plans_dir)
    if task_id not in tasks:
        fail(f"задача {task_id} не найдена в планах; создайте её: plan.py add …")
    return tasks[task_id]


def rewrite_task(task):
    lines = load_lines(task["path"])
    lines[task["line"] - 1] = row_line(task["header"], task["cells"])
    save_lines(task["path"], lines)


def append_row(path, lines, header_cells, insert_after, values):
    lines.insert(insert_after, row_line(header_cells, values))
    save_lines(path, lines)


def run_gate(plans_dir):
    gate = Path(__file__).resolve().parent / "plan_integrity.py"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run(
        [sys.executable, str(gate), str(plans_dir)], env=env
    )
    return result.returncode


# --- Команды ----------------------------------------------------------------

def cmd_next_id(args):
    if not (pl.EPIC_ID_RE.match(args.target) or pl.PODRELIZ_RE.match(args.target)):
        fail(f"{args.target} не является подрелизом (X.y, X.Y.Z) или эпиком (E<n>)")
    print(next_id(args.plans, args.target))


def cmd_add(args):
    deps = [d.strip() for d in args.depends.split(",") if d.strip()] if args.depends else []
    existing = pl.collect_tasks(args.plans)
    for dep in deps:
        if dep not in existing:
            fail(f"зависимость {dep} не существует в планах")
    status = args.status or pl.STATUS_OPEN_QUESTION
    if status not in pl.STATUSES:
        fail("статус должен быть одним из: " + ", ".join(pl.STATUSES))
    if pl.EPIC_ID_RE.match(args.target):
        # Задача эпика: ID E<n>.<k>, размещается в секции подрелиза --into (§9.6, v4.0).
        if not args.into:
            fail("для задачи эпика укажите подрелиз размещения: --into X.Y[.Z]")
        if not pl.PODRELIZ_RE.match(args.into):
            fail(f"подрелиз размещения {args.into} не вида X.y или X.Y.Z")
        section, task_id, note = args.into, next_id(args.plans, args.target), " (эпик)"
    elif pl.PODRELIZ_RE.match(args.target):
        section, task_id, note = args.target, next_id(args.plans, args.target), ""
    else:
        fail(f"{args.target} не является подрелизом (X.y, X.Y.Z) или эпиком (E<n>)")
    path, lines, header, insert_after = find_podreliz_table(args.plans, section)
    lines.insert(insert_after, build_row(header, task_id, args.name, status, deps))
    save_lines(path, lines)
    print(f"Добавлена задача {task_id}{note}: {args.name} → подрелиз {section}")
    return run_gate(args.plans)


def cmd_status(args):
    if args.status not in pl.STATUSES:
        fail("статус должен быть одним из: " + ", ".join(pl.STATUSES))
    tasks = pl.collect_tasks(args.plans)
    task = tasks.get(args.id)
    if task is None:
        fail(f"задача {args.id} не найдена в планах; создайте её: plan.py add …")
    idx = pl.column_index(task["header"], "статус")
    if idx is None:
        fail("в таблице задачи нет колонки «Статус»")
    current = task["cells"][idx].strip()
    if pl.TRANSFER_MARK in current and not args.force:
        fail(f"задача {args.id} помечена переносом («{current}»); "
             f"используйте plan.py transfer или --force")
    acc_dir = Path(args.plans) / "acceptance"
    acc_file = acc_dir / f"{args.id}.md"

    def acceptance_or_fail():
        # Проверяемая постановка (4.9.0, E11.3): при принятом процессе
        # (есть каталог plans/acceptance/) переход в 🚧 требует файла приёмки.
        if not acc_dir.is_dir() or acc_file.is_file():
            return
        fail(f"нет файла приёмки plans/acceptance/{args.id}.md — проверяемая "
             f"постановка: критерии приёмки (A1…) согласуйте с владельцем до 🚧 "
             f"(шаблон templates/acceptance.md)")

    def acceptance_quality_or_fail():
        if not acc_file.is_file():
            return
        txt = acc_file.read_text(encoding="utf-8")
        if "Критерии приёмки" not in txt or "Согласование" not in txt                 or not re.search(r"\bA\d+\b", txt):
            fail(f"файл приёмки {acc_file} неполный: нужны секции "
                 f"«Критерии приёмки» (A1…), «Согласование»")

    def report_covers_criteria_or_fail():
        # 🚧 → ✅: отчёт должен содержать «Проверку» по каждому критерию (A-n).
        if not acc_file.is_file():
            return  # легаси-задача (без приёмки) — не блокируется
        rep = Path(args.plans) / "status" / f"{args.id}.md"
        rtxt = rep.read_text(encoding="utf-8") if rep.is_file() else ""
        accs = sorted(set(re.findall(r"\bA\d+\b",
                                     acc_file.read_text(encoding="utf-8"))))
        if "Проверка" not in rtxt or any(a not in rtxt for a in accs):
            fail(f"в отчёте plans/status/{args.id}.md нет секции «Проверка» "
                 f"с результатами по критериям приёмки ({' '.join(accs)}) "
                 f"— проверяемая постановка (4.9.0, E11.3)")

    if args.status == pl.STATUS_IN_PROGRESS:
        acceptance_or_fail()
        acceptance_quality_or_fail()
        # DoR-lite (направление 8): зависимости должны быть закрыты до 🚧.
        for ref in pl.task_deps(task):
            dep = tasks.get(ref)
            dep_status = ""
            if dep:
                si = pl.column_index(dep["header"], "статус")
                dep_status = dep["cells"][si].strip() if si is not None else ""
            if not dep or pl.STATUS_DONE not in dep_status:
                print(f"DoR-lite ⚠ зависимость {ref} не закрыта "
                      f"({dep_status or 'нет в планах'}) — постановка и критерий "
                      f"задачи проверяемы агентом Plan")
    if args.status == pl.STATUS_DONE:
        report_covers_criteria_or_fail()
    task["cells"][idx] = args.status
    if args.status == pl.STATUS_DONE:
        rep = pl.column_index(task["header"], "отч")
        if rep is not None and task["cells"][rep].strip() in ("", "—"):
            task["cells"][rep] = date.today().isoformat()
    rewrite_task(task)
    print(f"Задача {args.id}: {current or '—'} → {args.status}")
    return run_gate(args.plans)


def cmd_report(args):
    task = get_task(args.plans, args.id)
    rep = pl.column_index(task["header"], "отч")
    if rep is None:
        fail("в таблице задачи нет колонки «Отчёт»")
    task["cells"][rep] = args.date or date.today().isoformat()
    rewrite_task(task)
    print(f"Отчёт задачи {args.id}: {task['cells'][rep]}")
    return run_gate(args.plans)


def transfer_epic_task(args, task):
    """v4.0: ID задачи эпика сохраняется; строка перемещается в секцию
    целевого подрелиза (§9.6)."""
    current = task.get("podreliz") or "—"
    if args.target == current:
        fail(f"задача {args.id} уже в подрелизе {current}")
    status_idx = pl.column_index(task["header"], "статус")
    if status_idx is None:
        fail("в таблице задачи нет колонки «Статус»")
    if pl.TRANSFER_MARK in task["cells"][status_idx]:
        fail(f"задача {args.id} уже помечена переносом («{task['cells'][status_idx]}»)")

    target_path, target_lines, target_header, insert_after = find_podreliz_table(
        args.plans, args.target
    )
    # Вырезаем строку из исходной секции.
    lines = load_lines(task["path"])
    moved = lines[task["line"] - 1]
    del lines[task["line"] - 1]
    save_lines(task["path"], lines)
    # Вставляем в целевую секцию (позиция сместилась, если секции в одном файле).
    if task["path"] == target_path and insert_after > task["line"] - 1:
        insert_after -= 1
    target_lines = load_lines(target_path)
    # Пометка переноса в колонке «Задача»; ID, статус и зависимости сохраняются.
    cells = pl.split_cells(moved)
    name_idx = pl.column_index(task["header"], "задач")
    if name_idx is not None and name_idx < len(cells):
        cells[name_idx] = f"{cells[name_idx].strip()} ({pl.TRANSFER_MARK} из {current})"
    target_lines.insert(insert_after, row_line(None, cells))
    save_lines(target_path, target_lines)
    print(f"Задача {args.id} перемещена в подрелиз {args.target} (ID сохранён, §9.6)")

    # Таблица «Переносы» в roadmap.md (заголовок с «Перенос»).
    roadmap = Path(args.plans) / "roadmap.md"
    if roadmap.exists():
        text = roadmap.read_text(encoding="utf-8")
        for table in pl.parse_tables(text):
            headers = [h.casefold() for h in table.header_cells]
            if any("перенос" in h for h in headers):
                lines = load_lines(roadmap)
                values = ["—"] * len(table.header_cells)
                values[0] = args.id
                if len(values) > 1:
                    values[1] = f"{current} → {args.target}"
                lines.insert(
                    table.rows[-1][0] if table.rows else table.header_line + 1,
                    row_line(table.header_cells, values),
                )
                save_lines(roadmap, lines)
                print(f"Перенос добавлен в {roadmap.name} (укажите причину в таблице)")
                break
        else:
            print("Замечание: таблица «Переносы» в roadmap.md не найдена — "
                  "добавьте запись переноса вручную.")
    return run_gate(args.plans)


def cmd_transfer(args):
    task = get_task(args.plans, args.id)
    if not pl.PODRELIZ_RE.match(args.target):
        fail(f"подрелиз {args.target} не вида X.y или X.Y.Z")
    if pl.EPIC_TASK_RE.match(args.id):
        return transfer_epic_task(args, task)
    current_podreliz = args.id.rsplit(".", 1)[0]
    if args.target == current_podreliz:
        fail(f"задача {args.id} уже в подрелизе {current_podreliz}")
    status_idx = pl.column_index(task["header"], "статус")
    if status_idx is None:
        fail("в таблице задачи нет колонки «Статус»")
    if pl.TRANSFER_MARK in task["cells"][status_idx]:
        fail(f"задача {args.id} уже перенесена («{task['cells'][status_idx]}»)")

    target_path, target_lines, target_header, insert_after = find_podreliz_table(
        args.plans, args.target
    )
    new_id = next_id(args.plans, args.target)

    # Старая строка остаётся записью о задаче со статусом переноса (§9.6).
    old_status = task["cells"][status_idx].strip() or "—"
    task["cells"][status_idx] = f"{pl.STATUS_TRANSFERRED} {pl.TRANSFER_MARK} {new_id}"
    rewrite_task(task)

    # Новая строка в целевом подрелизе наследует название, статус и зависимости.
    # Внимание: rewrite_task уже изменил файл — target_lines (загружен до
    # rewrite) устарел; перезагрузка, иначе append_row затирает метку ⏳
    # при переносе внутри одного файла (4.6.3.b2).
    target_lines = load_lines(target_path)
    name_idx = pl.column_index(task["header"], "задач")
    name = task["cells"][name_idx].strip() if name_idx is not None else "—"
    dep_idx = pl.column_index(task["header"], "зависит")
    deps = task["cells"][dep_idx].strip() if dep_idx is not None else "—"
    new_status = pl.clean_status(old_status) or pl.STATUS_OPEN_QUESTION
    values = []
    for i, header in enumerate(target_header):
        h = header.strip().casefold()
        if i == 0:
            values.append(new_id)
        elif "задач" in h:
            values.append(f"{name} ({pl.TRANSFER_MARK} из {args.id})")
        elif "статус" in h:
            values.append(new_status)
        elif "зависит" in h:
            values.append(deps or "—")
        else:
            values.append("—")
    append_row(target_path, target_lines, target_header, insert_after, values)
    print(f"Задача {args.id} перенесена в {args.target} как {new_id} "
          f"(старая строка помечена «⏳ {pl.TRANSFER_MARK} {new_id}»)")

    # Таблица «Переносы» в roadmap.md, если заведена.
    roadmap = Path(args.plans) / "roadmap.md"
    if roadmap.exists():
        text = roadmap.read_text(encoding="utf-8")
        for table in pl.parse_tables(text):
            headers = [h.casefold() for h in table.header_cells]
            if any("старый" in h for h in headers):
                lines = load_lines(roadmap)
                values = ["—"] * len(table.header_cells)
                values[0], values[1] = args.id, new_id
                lines.insert(
                    table.rows[-1][0] if table.rows else table.header_line + 1,
                    row_line(table.header_cells, values),
                )
                save_lines(roadmap, lines)
                print(f"Перенос добавлен в {roadmap.name} (укажите причину в таблице)")
                break
    return run_gate(args.plans)


def task_sort_key(task_id):
    """Сортировка: задачи эпиков ``E<n>.<k>`` первыми, затем числовые и
    легаси-ID. Легаси-ID с нечисловыми сегментами (§5.7: `etap-5.b1`) не
    роняют сортировку — см. ``plan_lib.task_sort_key``."""
    return pl.task_sort_key(task_id)


def cmd_show(args):
    tasks = pl.collect_tasks(args.plans)
    if not tasks:
        print("Задачи в планах не найдены.")
        return 0
    width = max(len(t) for t in tasks)
    for task_id in sorted(tasks, key=task_sort_key):
        if args.podreliz:
            sec = tasks[task_id].get("podreliz")
            if sec != args.podreliz and not task_id.startswith(f"{args.podreliz}."):
                continue
        task = tasks[task_id]
        cells = task["cells"]
        status_idx = pl.column_index(task["header"], "статус")
        name_idx = pl.column_index(task["header"], "задач")
        dep_idx = pl.column_index(task["header"], "зависит")
        status = cells[status_idx].strip() if status_idx is not None else "—"
        name = cells[name_idx].strip() if name_idx is not None else "—"
        deps = cells[dep_idx].strip() if dep_idx is not None else "—"
        rel = task["path"].name
        print(f"{task_id:<{width}}  {status:<12} {deps:<12} {name}  [{rel}]")
    return 0


def main(argv):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--plans", default=None, help="каталог планов (по умолчанию plans/)")

    parser = argparse.ArgumentParser(
        description="Управление задачами патч-планов конвенции (canon scripts).",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("next-id", parents=[common], help="следующий свободный ID (подрелиз или эпик)")
    p.add_argument("target")
    p.set_defaults(func=cmd_next_id)

    p = sub.add_parser("add", parents=[common], help="добавить задачу (подрелиз или эпик --into)")
    p.add_argument("target")
    p.add_argument("name")
    p.add_argument("--into", default=None, help="подрелиз размещения для задачи эпика (X.Y[.Z])")
    p.add_argument("--depends", default="", help="ID зависимостей через запятую")
    p.add_argument("--status", default=None, help="статус (по умолчанию 🔎)")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("status", parents=[common], help="сменить статус задачи")
    p.add_argument("id")
    p.add_argument("status")
    p.add_argument("--force", action="store_true", help="разрешить правку строки с ↪")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("report", parents=[common], help="поставить дату отчёта задачи")
    p.add_argument("id")
    p.add_argument("--date", default=None, help="ГГГГ-ММ-ДД (по умолчанию сегодня)")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("transfer", parents=[common], help="перенести задачу в другой подрелиз (↪, §9.6)")
    p.add_argument("id")
    p.add_argument("target")
    p.set_defaults(func=cmd_transfer)

    p = sub.add_parser("show", parents=[common], help="показать задачи планов")
    p.add_argument("--podreliz", default=None)
    p.set_defaults(func=cmd_show)

    args = parser.parse_args(argv)
    args.plans = Path(args.plans or "plans")
    if not args.plans.exists():
        fail(f"каталог планов не найден: {args.plans}")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
