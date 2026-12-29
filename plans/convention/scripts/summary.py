#!/usr/bin/env python3
"""Сводка линии (направление 7, из DevOps/Kanban): генерируемый статус из планов.

Скрипт читает roadmap.md и патч-планы и строит сводку: прогресс эпиков и
подрелизов, долю ⏳-хвостов, возраст 🔎-вопросов, соблюдение WIP-лимитов (§15.4).
Результат — генерируемый файл (status/summary.md): он не является вторым
источником истины, потому что не редактируется руками, а пересчитывается —
как артефакт сборки.

Использование:
  summary.py [PLANS_DIR]                        # сводка в stdout
  summary.py plans -o status/summary.md         # записать генерируемый файл
  summary.py plans --strict                     # CI: код 1 при ⏳/WIP/зависших
Параметры: --stale-days N (по умолчанию 14), --wip-limit N (по умолчанию 2).
"""

import argparse
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import plan_lib as pl

HEADER = "<!-- Сгенерировано scripts/summary.py — не редактировать вручную. Источник: {source}. -->"


def find_roadmap(plans_dir):
    for path in pl.iter_markdown_files(plans_dir):
        if path.name.lower() == "roadmap.md":
            return path
    return None


def table_rows(roadmap_text, keyword):
    """Строки реестра с колонкой «ID» и заголовком, содержащим keyword.

    Требование колонки «ID» отсекает смежные таблицы (например «Истории»,
    чей первый заголовок — «Эпик»).
    """
    for table in pl.parse_tables(roadmap_text):
        if pl.is_task_table(table.header_cells) and any(
            keyword.casefold() in h.casefold() for h in table.header_cells
        ):
            return table.header_cells, table.rows
    return None, []


def parse_age(cell):
    m = re.search(r"\d+", cell)
    return int(m.group()) if m else None


def branch_for_task(task_id):
    """Ветка задачи (§2.4): dev/task/<ID> или fix/<ID> — если существует."""
    for prefix in ("dev/task/", "fix/"):
        branch = prefix + task_id
        r = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
            capture_output=True, text=True,
        )
        if r.returncode == 0:
            return branch
    return None


def branch_start(branch):
    """Дата первого коммита ветки (Q1: это старт задачи)."""
    r = subprocess.run(
        ["git", "log", "--reverse", "--format=%cs", branch],
        capture_output=True, text=True, check=False,
    )
    if r.returncode != 0:
        return None
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    return lines[0] if lines else None


def grep_start(task_id):
    """Fallback для слитых/удалённых веток: дата первого коммита с ID задачи."""
    r = subprocess.run(
        ["git", "log", "--reverse", "--fixed-strings", "--format=%cs",
         f"--grep={task_id}"],
        capture_output=True, text=True, check=False,
    )
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    return lines[0] if lines else None


def lead_time_rows(tasks):
    """Lead time (направление 7): [(id, ветка, старт, конец, дней)].

    Старт — первый коммит ветки задачи (если ветка жива) или первый коммит
    с ID задачи в сообщении (ветка слита/удалена, §2.4); конец — дата отчёта
    ✅ или сегодня. Задачи без следов в git в расчёт не попадают.
    """
    rows = []
    today = date.today().isoformat()
    for task_id, task in tasks.items():
        m = re.match(r"^E(\d+)\.(\d+)$", task_id, re.IGNORECASE)
        if m:
            key = (1, int(m.group(1)), int(m.group(2)))
        else:
            try:
                key = (0, *[int(x) for x in task_id.split(".")])
            except ValueError:
                key = (2, task_id)
        branch = branch_for_task(task_id)
        if not branch:
            start = grep_start(task_id)
            branch_label = "— (слита)"
        else:
            start = branch_start(branch)
            branch_label = f"`{branch}`"
        if not start:
            continue
        status_idx = pl.column_index(task["header"], "статус")
        rep_idx = pl.column_index(task["header"], "отч")
        status = task["cells"][status_idx].strip() if status_idx is not None else ""
        end = today
        if pl.STATUS_DONE in status and rep_idx is not None:
            cell = task["cells"][rep_idx].strip()
            if re.match(r"\d{4}-\d{2}-\d{2}$", cell):
                end = cell
        try:
            days = (date.fromisoformat(end) - date.fromisoformat(start)).days
        except ValueError:
            continue
        rows.append((key, task_id, branch_label, start, end, days))
    rows.sort(key=lambda r: r[0])
    return [(tid, label, start, end, days)
            for (_, tid, label, start, end, days) in rows]


def collect(plans_dir):
    """Собирает эпики, вопросы и задачи из планов."""
    epics, questions, questions_found = [], [], False
    roadmap = find_roadmap(plans_dir)
    if roadmap:
        text = roadmap.read_text(encoding="utf-8")
        header, rows = table_rows(text, "эпик")
        status_idx = pl.column_index(header, "статус") if header else None
        for _, cells in rows:
            epics.append({"id": cells[0].strip(), "status": cells[status_idx].strip()})
        header, rows = table_rows(text, "возраст")
        questions_found = header is not None
        age_idx = pl.column_index(header, "возраст") if header else None
        q_idx = pl.column_index(header, "вопрос") if header else None
        for _, cells in rows:
            age = parse_age(cells[age_idx]) if age_idx is not None else None
            questions.append({
                "id": cells[0].strip(),
                "text": cells[q_idx].strip() if q_idx is not None else "—",
                "age": age,
            })
    tasks = pl.collect_tasks(plans_dir)
    return epics, questions, questions_found, tasks


def task_podreliz(task, task_id):
    """Подрелиз задачи: секция размещения (v4.0) или префикс ID (легаси)."""
    if task.get("podreliz"):
        return task["podreliz"]
    return task_id.rsplit(".", 1)[0]


def status_counts(tasks, podreliz=None):
    counts = {s: 0 for s in pl.STATUSES}
    total = 0
    for task_id, task in tasks.items():
        if podreliz is not None and task_podreliz(task, task_id) != podreliz:
            continue
        status_idx = pl.column_index(task["header"], "статус")
        cell = task["cells"][status_idx] if status_idx is not None else ""
        counts[pl.status_primary(cell) or "—"] += 1
        total += 1
    return counts, total


def build_summary(plans_dir, stale_days, wip_limit):
    epics, questions, questions_found, tasks = collect(plans_dir)
    lines = [HEADER.format(source=str(plans_dir)), "", f"# Сводка линии — {date.today().isoformat()}", ""]

    # Эпики и WIP-лимит
    lines += ["## Эпики", ""]
    if epics:
        lines.append("| ID | Статус |")
        lines.append("|---|---|")
        for epic in epics:
            lines.append(f"| {epic['id']} | {epic['status'] or '—'} |")
        wip = sum(1 for e in epics if pl.STATUS_IN_PROGRESS in e["status"])
        lines.append("")
        mark = "" if wip <= wip_limit else f" ⚠ превышен WIP-лимит §15.4 (≤{wip_limit})"
        lines.append(f"WIP: эпиков в 🚧 — {wip}{mark}")
    else:
        lines.append("Таблица эпиков не найдена (roadmap.md).")
    lines.append("")

    # Подрелизы
    # Подрелизы: секция размещения (v4.0) или префикс ID (легаси).
    podrelizes = sorted({task_podreliz(tasks[tid], tid) for tid in tasks},
                        key=lambda p: [int(x) for x in p.split(".")])
    lines += ["## Подрелизы", "", "| Подрелиз | Задач | ✅ | 🚧 | ⏳ | 🔎 | Готово |", "|---|---|---|---|---|---|---|"]
    total_tasks = transferred = 0
    for podreliz in podrelizes:
        counts, total = status_counts(tasks, podreliz)
        total_tasks += total
        transferred += counts[pl.STATUS_TRANSFERRED]
        done = counts[pl.STATUS_DONE]
        pct = f"{round(100 * done / total)}%" if total else "—"
        lines.append(
            f"| {podreliz} | {total} | {counts[pl.STATUS_DONE]} | {counts[pl.STATUS_IN_PROGRESS]} "
            f"| {counts[pl.STATUS_TRANSFERRED]} | {counts[pl.STATUS_OPEN_QUESTION]} | {pct} |"
        )
    tail_share = f"{round(100 * transferred / total_tasks)}%" if total_tasks else "—"
    lines += ["", f"Задач всего: {total_tasks}; доля ⏳-хвостов (переносов): {tail_share}."]

    # Поток: вопросы
    lines += ["", "## Поток", ""]
    stale = [q for q in questions if q["age"] is not None and q["age"] > stale_days]
    if questions or questions_found:
        lines.append(f"Открытые 🔎-вопросы: {len(questions)}; старше {stale_days} дней: {len(stale)}.")
        for q in stale:
            lines.append(f"- ⚠ {q['id']} ({q['age']} дн.): {q['text']} — эскалация владельцу (§15.5)")
    else:
        lines.append("Таблица открытых вопросов не найдена.")
    # Lead time (v3.4): по веткам задач, если они есть.
    lead = lead_time_rows(tasks)
    if lead:
        lines += ["## Lead time", "", "| ID | Ветка | Старт | Конец | Дней |", "|---|---|---|---|---|"]
        done_days = []
        for task_id, branch_label, start, end, days in lead:
            lines.append(f"| {task_id} | {branch_label} | {start} | {end} | {days} |")
            task = tasks[task_id]
            status_idx = pl.column_index(task["header"], "статус")
            if status_idx is not None and pl.STATUS_DONE in task["cells"][status_idx]:
                done_days.append(days)
        if done_days:
            avg = round(sum(done_days) / len(done_days))
            lines += ["", f"Средний lead time закрытых задач: {avg} дн."]
        lines += ["", "Определение (Q1): старт — первый коммит ветки задачи "
                  "(`dev/task/<ID>` / `fix/<ID>`), конец — дата отчёта ✅ или сегодня."]

    violations = bool(stale) or any("⚠" in ln for ln in lines)
    return "\n".join(lines) + "\n", violations


def main(argv):
    parser = argparse.ArgumentParser(
        description="Генерируемая сводка линии из планов конвенции (направление 7)."
    )
    parser.add_argument("plans", nargs="?", default="plans", help="каталог планов")
    parser.add_argument("-o", "--output", default=None, help="записать сводку в файл")
    parser.add_argument("--stale-days", type=int, default=14, help="порог зависших 🔎-вопросов")
    parser.add_argument("--wip-limit", type=int, default=2, help="WIP-лимит эпиков в 🚧 (§15.4)")
    parser.add_argument("--strict", action="store_true", help="код возврата 1 при нарушениях (CI)")
    args = parser.parse_args(argv)

    plans_dir = Path(args.plans)
    if not plans_dir.exists():
        print(f"Ошибка: каталог планов не найден: {plans_dir}", file=sys.stderr)
        return 2

    summary, violations = build_summary(plans_dir, args.stale_days, args.wip_limit)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(summary, encoding="utf-8")
        print(f"Сводка записана: {out}")
    else:
        sys.stdout.write(summary)
    if args.strict and violations:
        print("Строгий режим: есть нарушения потока (⏳/WIP/зависшие вопросы).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
