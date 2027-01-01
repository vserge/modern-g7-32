#!/usr/bin/env python3
"""SingularityApp-адаптер: зеркало планов в личном планировщике (4.9.0.1).

§11.7-паттерн «трекер — зеркало»: источник — планы (`plans/`); SingularityApp
получает открытые задачи линии (личный канбан «Сегодня», системные колонки
P-TODAY: Новые/В работе/Готово). Связи — карта `plans/sc-singularity-map.json`
(не секрет; токен в `.env`/окружении — в git не попадает).

Использование:
  singularity_sync.py detect                                   # токен + карта
  singularity_sync.py init                                     # колонки → карта
  singularity_sync.py sync [--create] [--sync-status] [--all] [--podreliz X]
  singularity_sync.py check

Токен (REST API v2, личный кабинет → «Доступ к API»): env `SINGULARITY_TOKEN`
→ `.env` (SINGULARITY_TOKEN=…) → `~/.singularity_token`. Передача: заголовок
`Authorization: Bearer`. API: https://api.singularity-app.com/v2/api (Swagger).
Ограничения API (v2): без вебхуков/событий (sync — poll-only), без
повторяющихся задач, совместные проекты не возвращаются.
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan_lib as pl

API = "https://api.singularity-app.com"
MAP_NAME = "sc-singularity-map.json"
PROJECT_SYS = "P-TODAY"
COLUMNS = {"planned": "KS-P-TODAY-TODO", "in_progress": "KS-P-TODAY-IN-PROGRESS",
           "done": "KS-P-TODAY-DONE"}
DEFAULT_STATUS = "planned"


# --- токен -------------------------------------------------------------------

def load_token():
    tok = os.environ.get("SINGULARITY_TOKEN")
    if tok:
        return tok.strip()
    for p in (Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env",
              Path.home() / ".singularity_token"):
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("SINGULARITY_TOKEN="):
                    return line.split("=", 1)[1].strip()
            if p.name == ".singularity_token":
                return p.read_text(encoding="utf-8").strip()
    return None


# --- API ---------------------------------------------------------------------

def api(token, method, path, body=None):
    req = urllib.request.Request(
        API + path,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"},
        method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode("utf-8")
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        return e.code, (e.read().decode("utf-8")[:300] if e.fp else "")


# --- карта -------------------------------------------------------------------

def map_path(plans_dir):
    return Path(plans_dir) / MAP_NAME


def load_map(plans_dir):
    p = map_path(plans_dir)
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except ValueError as exc:
            print(f"Предупреждение: карта не разобрана ({exc}) — новая карта",
                  file=sys.stderr)
            data = {}
    else:
        data = {}
    data.setdefault("tasks", {})
    data.setdefault("columns", {})
    return data


def save_map(plans_dir, data):
    map_path(plans_dir).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# --- задачи планов -----------------------------------------------------------

def task_name(task):
    idx = pl.column_index(task["header"], "задач")
    return task["cells"][idx].strip() if idx is not None else "—"


def task_status(task):
    idx = pl.column_index(task["header"], "статус")
    cell = task["cells"][idx].strip() if idx is not None else ""
    return pl.status_primary(cell) or "—"


def target_column(status):
    if status in ("✅", "❌"):
        return "done"
    if status == "🚧":
        return "in_progress"
    return DEFAULT_STATUS


def collect_scope(plans_dir, all_flag, podreliz):
    """Задачи для синхронизации: открытые (📋/🔎/🚧); ✅ — только уже
    заведённые (перевод в «Готово»); ⏳-записи переносов пропускаются (§9.6)."""
    tasks = pl.collect_tasks(plans_dir)
    scope = {}
    for tid, task in sorted(tasks.items(), key=lambda kv: pl.task_sort_key(kv[0])):
        st = task_status(task)
        if pl.TRANSFER_MARK in (task["cells"][pl.column_index(task["header"], "статус")]
                                if pl.column_index(task["header"], "статус") is not None else ""):
            continue
        if podreliz and (task.get("podreliz") or tid.rsplit(".", 1)[0]) != podreliz:
            continue
        if st in ("📋", "🔎", "🚧") or all_flag:
            scope[tid] = task
        # ✅ обрабатываются только если уже в карте — перевод в «Готово» (sync)
    return scope, tasks


# --- команды -----------------------------------------------------------------

def cmd_detect(args):
    tok = load_token()
    print("токен:", "найден (env/.env/~)" if tok else "НЕ найден "
          "(env SINGULARITY_TOKEN / .env / ~/.singularity_token)")
    if not tok:
        return 1
    code, body = api(tok, "GET", "/v2/task?maxCount=1")
    print(f"API: GET /v2/task → HTTP {code} ({'валиден' if code == 200 else 'не принят'})")
    m = load_map(args.plans)
    print(f"карта: {map_path(args.plans)} (задач — {len(m['tasks'])}, "
          f"колонки — {'заданы' if m['columns'] else 'не инициализированы (init)'})")
    return 0 if code == 200 else 1


def cmd_init(args):
    tok = load_token()
    if not tok:
        print("Ошибка: токен не найден (env SINGULARITY_TOKEN / .env / ~/.singularity_token).",
              file=sys.stderr)
        return 1
    code, body = api(tok, "GET", "/v2/kanban-status")
    if code != 200:
        print(f"Ошибка GET /v2/kanban-status: {code} {body}", file=sys.stderr)
        return 1
    cols = {ks.get("id"): ks for ks in body.get("kanbanStatuses", [])}
    found = {key: cid for key, cid in COLUMNS.items() if cid in cols}
    missing = set(COLUMNS) - set(found)
    if missing:
        print(f"Системные колонки не найдены: {', '.join(sorted(missing))}",
              file=sys.stderr)
        return 1
    m = load_map(args.plans)
    m["columns"] = found
    save_map(args.plans, m)
    print(f"Колонки системного канбана «Сегодня» ({PROJECT_SYS}) в карте:")
    for key, cid in found.items():
        print(f"  {key:<12} {cid} «{cols[cid].get('name')}»")
    return 0


def cmd_sync(args):
    tok = load_token()
    if not tok:
        print("Ошибка: токен не найден.", file=sys.stderr)
        return 2
    m = load_map(args.plans)
    m["tasks"] = m.get("tasks", {})
    if not m.get("columns"):
        print("Колонки не инициализированы — выполните singularity_sync.py init.",
              file=sys.stderr)
        return 1
    scope, tasks = collect_scope(args.plans, args.all, args.podreliz)
    today = date.today().isoformat()
    created = moved = patched = skipped = 0
    rows = []

    for tid, task in scope.items():
        st = task_status(task)
        name = task_name(task)
        entry = m["tasks"].get(tid)
        col = target_column(st)

        # 1. Создание (открытые задачи; ✅ не заводим задним числом)
        if entry is None:
            if not args.create:
                rows.append((tid, st, "—", "нет в SA (--create)"))
                skipped += 1
                continue
            if st == "✅":
                continue  # закрытые исторические — не зеркало
            short = re.sub(r"\s+", " ", name)[:120]
            pod = task.get("podreliz") or tid.rsplit(".", 1)[0]
            body = {"title": f"{tid}: {short}",
                    "note": f"Задача плана {tid} (подрелиз {pod}). Статус §3.1: {st}. "
                            f"Источник истины: plans/ (§11.7 — трекер зеркало).",
                    "priority": 0 if st == "🚧" else 1,
                    "start": f"{today}T00:00:00.000Z"}
            code, out = api(tok, "POST", "/v2/task", body)
            sa_id = (out or {}).get("id") if code in (200, 201) else ""
            if not sa_id:
                print(f"Ошибка создания SA-задачи для {tid}: HTTP {code} {out}",
                      file=sys.stderr)
                continue
            entry = {"sa_id": sa_id, "title": f"{tid}: {short}", "col": None,
                     "created": today}
            m["tasks"][tid] = entry
            created += 1
            rows.append((tid, st, f"создана ({col})", sa_id))
        else:
            # 2. Смена названия → PATCH title
            short = re.sub(r"\s+", " ", name)[:120]
            new_title = f"{tid}: {short}"
            if entry.get("title") != new_title:
                code, out = api(tok, "PATCH", f"/v2/task/{entry['sa_id']}",
                                {"title": new_title})
                if code in (200, 204):
                    entry["title"] = new_title
                    patched += 1
                    rows.append((tid, st, entry["sa_id"], "название обновлено (PATCH)"))

        # 3. Статус → канбан-колонка
        if args.sync_status and entry and entry.get("col") != col:
            code, out = api(tok, "POST", "/v2/kanban-task-status",
                            {"taskId": entry["sa_id"], "statusId": m["columns"][col]})
            if code in (200, 201, 204):
                entry["col"] = col
                moved += 1
                rows.append((tid, entry["sa_id"], f"колонка: {col}", ""))
            else:
                print(f"Ошибка перемещения {tid} → {col}: HTTP {code} {out}",
                      file=sys.stderr)

    save_map(args.plans, m)
    if args.json:
        print(json.dumps({"created": created, "moved": moved, "patched": patched,
                          "skipped": skipped,
                          "rows": [list(r) for r in rows]}, ensure_ascii=False, indent=2))
    else:
        for tid, st, note, extra in rows:
            print(f"{tid:<10} {st:<8} {note} {extra}")
        print(f"\nИтого: создано {created}, перемещено {moved}, обновлено {patched} "
              f"(карта: {MAP_NAME}).")
    return 0


def cmd_check(args):
    tasks = pl.collect_tasks(args.plans)
    m = load_map(args.plans)
    problems = []
    mapped = 0
    for tid in sorted(tasks, key=pl.task_sort_key):
        st = task_status(tasks[tid])
        si = pl.column_index(tasks[tid]["header"], "статус")
        cell = tasks[tid]["cells"][si] if si is not None else ""
        if pl.TRANSFER_MARK in cell:
            continue  # ⏳-запись о переносе — зеркалится преемником (§9.6)
        if pl.STATUS_DONE not in st:
            if tid in m["tasks"]:
                mapped += 1
            else:
                problems.append(f"открытая задача {tid} — нет в SingularityApp "
                                f"(singularity_sync.py sync --create)")
    for tid, entry in m["tasks"].items():
        if tid not in tasks:
            problems.append(f"SA-задача {entry.get('sa_id')} привязана к {tid}, "
                            f"которой нет в планах (задача переименована/удалена?)")
        elif pl.STATUS_DONE in task_status(tasks[tid]) and entry.get("col") != "done":
            problems.append(f"{tid} закрыта (✅), но в SA не в «Готово» "
                            f"(sync --sync-status)")
    if problems:
        print(f"Зеркало SingularityApp: проблем — {len(problems)}")
        for p in problems:
            print(f"  - {p}")
        return 1
    print(f"Зеркало SingularityApp согласовано: открытых задач в SA — {mapped}, "
          f"карта: {len(m['tasks'])} связей.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="SingularityApp-адаптер: зеркало планов (4.9.0.1, §11.7).")
    ap.add_argument("--plans", default="plans", dest="plans")
    sub = ap.add_subparsers(required=True)
    p = sub.add_parser("detect", help="токен + API + состояние карты")
    p.set_defaults(func=cmd_detect)
    p = sub.add_parser("init", help="системные канбан-колонки «Сегодня» → карта")
    p.set_defaults(func=cmd_init)
    p = sub.add_parser("sync", help="создание SA-задач и статусы (канбан «Сегодня»)")
    p.add_argument("--create", action="store_true",
                   help="создавать SA-задачи для открытых задач планов")
    p.add_argument("--sync-status", action="store_true",
                   help="перемещать по канбану (📋/🔎→Новые, 🚧→В работе, ✅→Готово)")
    p.add_argument("--all", action="store_true",
                   help="включая ✅-задачи (по умолчанию — только открытые)")
    p.add_argument("--podreliz", default=None, help="фильтр по подрелизу X.Y.Z")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_sync)
    p = sub.add_parser("check", help="целостность зеркала (планы ↔ SingularityApp)")
    p.set_defaults(func=cmd_check)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
