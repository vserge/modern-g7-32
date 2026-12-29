#!/usr/bin/env python3
"""Общая библиотека разбора планов конвенции.

Используется plan.py, branch.py, summary.py и план-гейтом plan_integrity.py.
Только стандартная библиотека Python 3. Форматы заданы каноном:

- ID задач ``<подрелиз>.<n>`` — три и более числовых сегмента (§9.6);
- статусы 🔎 / 🚧 / ⏳ / ✅ (§3);
- ID задач объявляет только таблица с первой колонкой «ID»;
- секции подрелизов — заголовки «## Подрелиз <X.y> или <X.Y.Z> …»;
- колонка «зависит от» — формализованный граф зависимостей (v3.3).
"""

import re
from pathlib import Path
from typing import NamedTuple

# --- Идентификаторы ---------------------------------------------------------

# ID задачи вне эпика: <подрелиз>.<n>, например 1.0.2 или 1.1.11 (§9.6, легаси).
# Подрелиз сам двух- или трёхсегментный, поэтому ID — три и более числовых сегмента.
ID_RE = re.compile(r"^\d+(\.\d+){2,}$")
# ID задачи эпика: E<n>.<k> (v4.0) — привязан к эпику, не меняется при переносе.
EPIC_TASK_RE = re.compile(r"^E\d+\.\d+$", re.IGNORECASE)
# ID багфикс-задачи: <X.Y.Z>.b<n> / <X.Y.Z>.v<n> (§2.3, ADR-0034).
BUGFIX_TASK_RE = re.compile(r"^\d+\.\d+\.\d+\.[bv]\d+$", re.IGNORECASE)
# Подрелиз: X.y или X.Y.Z (версионная раскладка uims-portal: 1.0.0/2.0.0/3.0.0).
PODRELIZ_RE = re.compile(r"^\d+\.\d+(\.\d+)?$")
# ID эпика: E<n>.
EPIC_ID_RE = re.compile(r"^E\d+$", re.IGNORECASE)


def is_task_id(value: str) -> bool:
    """ID задачи по §9.6/§2.3: <подрелиз>.<n> (легаси), E<n>.<k> (эпик, v4.0)
    или <X.Y.Z>.b<n> / <X.Y.Z>.v<n> (багфикс-серия)."""
    return bool(ID_RE.match(value)
                or EPIC_TASK_RE.match(value)
                or BUGFIX_TASK_RE.match(value))

# --- Статусы (§3) -----------------------------------------------------------

STATUS_OPEN_QUESTION = "🔎"  # открытый вопрос
STATUS_IN_PROGRESS = "🚧"    # в работе
STATUS_TRANSFERRED = "⏳"    # перенесено в следующий подрелиз
STATUS_DONE = "✅"           # закрыто
STATUSES = (STATUS_OPEN_QUESTION, STATUS_IN_PROGRESS, STATUS_TRANSFERRED, STATUS_DONE)

# --- Разметка таблиц и планов ------------------------------------------------

ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
SEPARATOR_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")
# Пайп с экранированием `\|` (например `<X.Y.Z>.<b\|v><n>` в таблице §14)
# ячейку не разделяет.
CELL_SPLIT_RE = re.compile(r"\s*(?<!\\)\|\s*")
DEP_HEADER_RE = re.compile(r"зависит", re.IGNORECASE)
PODRELIZ_HEADING_RE = re.compile(r"^(#{2,3})\s+Подрелиз\s+(\d+(?:\.\d+){1,2})\s*(.*)$")
TRANSFER_MARK = "↪"
# ID может нести пометку переноса/статуса — тогда это не чистый ID.
STATUS_SKIP_RE = re.compile(r"[⏳↪]")


class Table(NamedTuple):
    """Таблица Markdown: строка заголовка и строки тела (1-базные номера строк)."""

    header_line: int
    header_cells: list
    rows: list


def split_cells(line: str):
    """Разбивает строку таблицы на ячейки, отбрасывая пустые края."""
    cells = CELL_SPLIT_RE.split(line.strip())
    if cells and cells[0] == "":
        cells = cells[1:]
    if cells and cells[-1] == "":
        cells = cells[:-1]
    return cells


def iter_markdown_files(target: Path):
    """Все .md файла/каталога, кроме скрытых путей.

    Каталоги `status/` пропускаются: отчёты и генерируемые сводки
    (например `plans/status/summary.md`) — не планы и не источник истины.
    """
    if target.is_file():
        yield target
        return
    for path in sorted(target.rglob("*.md")):
        if any(p.startswith(".") or p == "status" for p in path.parts):
            continue
        yield path


def parse_tables(text: str):
    """Все таблицы документа (код-блоки пропускаются).

    Таблица регистрируется, если после строки заголовка встречался разделитель
    или набралось тело: заголовок без разделителя (например, прямо перед
    закрытием код-блока) таблицей не считается.
    """
    tables = []
    header = None      # (line_no, cells)
    rows = []
    sep_seen = False
    in_code = False

    def flush():
        nonlocal header, rows, sep_seen
        if header is not None and (sep_seen or rows):
            tables.append(Table(header[0], header[1], rows))
        header, rows, sep_seen = None, [], False

    for line_no, line in enumerate(text.splitlines(), start=1):
        if line.strip().startswith("```"):
            in_code = not in_code
            flush()
            continue
        if in_code:
            continue
        if ROW_RE.match(line):
            if SEPARATOR_RE.match(line):
                sep_seen = True
                continue
            cells = split_cells(line)
            if header is None:
                header = (line_no, cells)
            else:
                rows.append((line_no, cells))
        else:
            flush()
    flush()
    return tables


def is_task_table(header_cells) -> bool:
    """ID задач объявляет только таблица с первой колонкой строго «ID».

    Таблицы переносов («Старый ID»/«Новый ID») и прочие реестры — не объявления.
    """
    return bool(header_cells) and header_cells[0].strip().lower() == "id"


def column_index(header_cells, keyword: str):
    """Индекс первой колонки, чей заголовок содержит keyword (без регистра)."""
    keyword = keyword.casefold()
    for i, cell in enumerate(header_cells):
        if keyword in cell.casefold():
            return i
    return None


def parse_podreliz_headings(text: str):
    """Заголовки секций подрелизов: [(line_no, 'X.y', остаток_заголовка)]."""
    result = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        m = PODRELIZ_HEADING_RE.match(line)
        if m:
            result.append((line_no, m.group(2), m.group(3).strip()))
    return result


def collect_tasks(plans_dir: Path):
    """Все задачи планов: {id: {path, line, header, cells, podreliz}}.

    `podreliz` — секция (заголовок «Подрелиз …»), в которой находится строка;
    для задач эпика (E<n>.<k>) это единственный источник подрелиза (§9.6, v4.0).
    """
    tasks = {}
    for path in iter_markdown_files(plans_dir):
        text = path.read_text(encoding="utf-8")
        headings = {ln: pid for ln, pid, _ in parse_podreliz_headings(text)}
        for table in parse_tables(text):
            if not is_task_table(table.header_cells):
                continue
            above = [ln for ln in headings if ln < table.header_line]
            podreliz = headings[max(above)] if above else None
            for line_no, cells in table.rows:
                task_id = cells[0].strip()
                if is_task_id(task_id) and task_id not in tasks:
                    tasks[task_id] = {
                        "path": path,
                        "line": line_no,
                        "header": table.header_cells,
                        "cells": cells,
                        "podreliz": podreliz,
                    }
    return tasks


def task_deps(task: dict):
    """Список ID из колонки «зависит от» задачи (пустой, если колонки нет)."""
    idx = column_index(task["header"], "зависит")
    if idx is None:
        return []
    refs = []
    for token in re.split(r"[,;\s]+", task["cells"][idx].strip()):
        token = token.strip("()[]")
        if is_task_id(token):
            refs.append(token)
    return refs


def status_primary(status_cell: str):
    """Первый статус §3, найденный в ячейке (например «⏳ ↪ 2.0.1» → ⏳)."""
    for status in STATUSES:
        if status in status_cell:
            return status
    return None


def clean_status(status_cell: str):
    """Статус без пометки переноса: «🚧» остаётся, «⏳ ↪ 2.0.1» → None."""
    kept = [t for t in status_cell.split() if t in STATUSES and t != STATUS_TRANSFERRED]
    return " ".join(kept) or None
