#!/usr/bin/env python3
"""План-гейт plan-table-integrity: проверка таблиц планов конвенции.

Проверки (только стандартная библиотека, без зависимостей):
  TABLE-SHAPE  — таблица с неоднородным числом колонок;
  ID-DUPLICATE — дубликат ID задачи;
  DEP-MISSING  — ссылка «зависит от» на несуществующий ID;
  DEP-CYCLE    — цикл в графе зависимостей задач.

Использование:
  python3 plan_integrity.py <файл.md | каталог> [флаги]
Флаги:
  --json            — машинночитаемый вывод (findings + summary) для агентов и CI;
  --show-excluded   — аудит: какие файлы исключены реестром;
  --exclusions FILE — использовать указанный реестр исключений вместо
                      <target>/convention/exclusions.json.
Коды выхода: 0 — гейт пройден; 1 — есть нарушения; 2 — ошибка запуска.

Реестр исключений по умолчанию — `<target>/convention/exclusions.json`
(§11.4; защищён от update.sh). Разбор таблиц — общая библиотека plan_lib.py.
"""

import argparse
import fnmatch
import json
import re
import sys
from pathlib import Path

import plan_lib as pl

GATE_CODES = {
    "TABLE-SHAPE": "таблица с неоднородным числом колонок",
    "ID-DUPLICATE": "дубликат ID задачи",
    "DEP-MISSING": "ссылка «зависит от» на несуществующий ID",
    "DEP-CYCLE": "цикл в графе зависимостей задач",
}


def deps_of(cell: str):
    """ID задач из ячейки «зависит от» (через запятую, пробел или ;)."""
    refs = []
    for token in re.split(r"[,;\s]+", cell.strip()):
        token = token.strip("()[]")
        if pl.is_task_id(token):
            refs.append(token)
    return refs


def load_exclusions(target: Path, override: str | None):
    """Реестр исключений план-гейта (§11.4).

    По умолчанию — `<target>/convention/exclusions.json`; `--exclusions FILE`
    переопределяет. Формат: {"exclusions": [{"pattern": …, "reason": …}]}
    (или просто массив строк/объектов). Возвращает (паттерны, источник, ошибка).
    """
    candidate = Path(override) if override else target / "convention" / "exclusions.json"
    if not candidate.is_file():
        return [], None, None
    try:
        data = json.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], str(candidate), f"реестр не разобран ({exc}) — исключения не применяются"
    items = data.get("exclusions", data) if isinstance(data, dict) else data
    patterns = []
    for item in items or []:
        if isinstance(item, str):
            patterns.append(item)
        elif isinstance(item, dict) and item.get("pattern"):
            patterns.append(str(item["pattern"]))
    return patterns, str(candidate), None


def is_excluded(rel_posix: str, patterns):
    if not patterns:
        return False
    return any(
        fnmatch.fnmatch(rel_posix, p) or fnmatch.fnmatch(f"plans/{rel_posix}", p)
        for p in patterns
    )


def scan(target: Path, patterns):
    """Собирает нарушения и граф зависимостей по файлам вне исключений."""
    problems = []          # (file, line, code, message)
    all_ids = {}           # id -> (file, line)
    graph = {}             # id -> [(ref, file, line)]
    excluded_files = []
    scanned_files = 0

    for path in pl.iter_markdown_files(target):
        rel = path.relative_to(target) if target.is_dir() else path
        if is_excluded(rel.as_posix(), patterns):
            excluded_files.append(str(rel))
            continue
        scanned_files += 1
        text = path.read_text(encoding="utf-8")

        for table in pl.parse_tables(text):
            shape = len(table.header_cells)
            dep_index = pl.column_index(table.header_cells, "зависит")
            declares_ids = pl.is_task_table(table.header_cells)
            for line_no, cells in table.rows:
                if len(cells) != shape:
                    problems.append(
                        (str(rel), line_no, "TABLE-SHAPE",
                         f"колонок {len(cells)}, в заголовке {shape}")
                    )
                    continue
                if not declares_ids:
                    continue
                first = cells[0].strip()
                # ID может нести пометки переноса/статуса — тогда это не чистый ID.
                if pl.is_task_id(first):
                    if first in all_ids:
                        prev_file, prev_line = all_ids[first]
                        problems.append(
                            (str(rel), line_no, "ID-DUPLICATE",
                             f"ID {first} уже объявлен ({prev_file}:{prev_line})")
                        )
                    else:
                        all_ids[first] = (str(rel), line_no)
                    if dep_index is not None:
                        for token in deps_of(cells[dep_index]):
                            graph.setdefault(first, []).append((token, str(rel), line_no))
                elif pl.STATUS_SKIP_RE.search(first) and dep_index is not None:
                    # Перенесённая задача (⏳ ↪ N.N.N): зависимости читаем по ссылке.
                    new_id = next(
                        (t.strip("()[]") for t in first.split()
                         if pl.is_task_id(t.strip("()[]")) and t.strip("()[]") != first),
                        None,
                    )
                    if new_id:
                        for token in deps_of(cells[dep_index]):
                            graph.setdefault(new_id, []).append((token, str(rel), line_no))

    return problems, all_ids, graph, excluded_files, scanned_files


def find_cycles(graph):
    """DEP-CYCLE: итеративный DFS с раскраской (глубокие графы — без RecursionError)."""
    problems = []
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {node: WHITE for node in graph}

    for root in graph:
        if color.get(root, WHITE) != WHITE:
            continue
        color[root] = GRAY
        stack = [(root, iter(graph.get(root, [])))]
        chain = [root]
        while stack:
            node, edges = stack[-1]
            pushed = False
            for ref, rel, line_no in edges:
                if ref not in graph:
                    continue
                state = color.get(ref, WHITE)
                if state == GRAY:
                    cycle = chain[chain.index(ref):] + [ref]
                    problems.append(
                        (rel, line_no, "DEP-CYCLE",
                         "цикл зависимостей: " + " → ".join(cycle))
                    )
                    continue
                if state == WHITE:
                    color[ref] = GRAY
                    stack.append((ref, iter(graph.get(ref, []))))
                    chain.append(ref)
                    pushed = True
                    break
            if not pushed:
                color[node] = BLACK
                stack.pop()
                chain.pop()
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="План-гейт plan-table-integrity (canon scripts).")
    parser.add_argument("target", help="файл.md или каталог планов")
    parser.add_argument("--json", action="store_true",
                        help="машинночитаемый вывод (findings + summary)")
    parser.add_argument("--show-excluded", action="store_true",
                        help="аудит: показать файлы, исключённые реестром")
    parser.add_argument("--exclusions", default=None,
                        help="файл реестра исключений вместо <target>/convention/exclusions.json")
    args = parser.parse_args(argv)

    target = Path(args.target)
    if not target.exists():
        print(f"Путь не найден: {target}", file=sys.stderr)
        return 2

    patterns, exclusions_source, exclusions_error = load_exclusions(target, args.exclusions)
    if exclusions_error:
        print(f"Предупреждение: {exclusions_error}", file=sys.stderr)

    problems, all_ids, graph, excluded_files, scanned_files = scan(target, patterns)
    problems += find_cycles(graph)
    problems.sort(key=lambda p: (p[0], p[1]))

    if args.json:
        payload = {
            "gate": "plan-table-integrity",
            "target": str(target),
            "passed": not problems,
            "violations": len(problems),
            "findings": [
                {"file": str(rel), "line": line_no, "code": code, "message": message}
                for rel, line_no, code, message in problems
            ],
            "summary": {
                "tasks": len(all_ids),
                "scanned_files": scanned_files,
                "excluded_files": len(excluded_files),
                "exclusions_source": exclusions_source,
            },
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if args.show_excluded and excluded_files:
            payload["excluded"] = excluded_files
            print(json.dumps({"excluded": excluded_files}, ensure_ascii=False, indent=2),
                  file=sys.stderr)
        return 1 if problems else 0

    for rel, line_no, code, message in problems:
        print(f"{rel}:{line_no}: {code}: {message}")
    if problems:
        print(f"План-гейт не пройден: нарушений — {len(problems)}.")
    else:
        scanned_note = (f", файлов просканировано — {scanned_files}"
                        if target.is_dir() else "")
        print("План-гейт пройден: таблицы корректны, ID уникальны, "
              f"зависимости замкнуты{scanned_note}.")
    if args.show_excluded:
        if excluded_files:
            print("Исключены реестром (не сканировались):")
            for name in excluded_files:
                print(f"  - {name}")
        elif exclusions_source:
            print("Реестр исключений пуст — ни один файл не исключён.")
        else:
            print(f"Реестр исключений не найден (ожидался {target}/convention/exclusions.json).")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
