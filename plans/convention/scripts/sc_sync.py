#!/usr/bin/env python3
"""Синхронизация планов с SourceCraft через CLI `src` (§11.7, скилл sourcecraft-sync).

Трекер — **зеркало**, не источник истины (§11.7/§12): источник — планы
(`plans/`); портальные задачи (issues), вехи (milestones) и релизы
создаются и синхронизируются по состоянию планов. Связи хранятся в карте
`<PLANS_DIR>/sc-map.json` (зеркало связей, защищено от update.sh — каталог
вне `plans/convention/`).

Использование (путь планов — флаг --plans, по умолчанию plans/):
  sc_sync.py detect                                 # окружение: auth, -R, карта
  sc_sync.py issues --create [--sync-status] [--link-milestone]
  sc_sync.py milestone <X.Y.Z> [--deadline ГГГГ-ММ-ДД]
  sc_sync.py release <X.Y.Z> [--notes FILE] [--draft]
  sc_sync.py check

Репозиторий `-R` определяется из git-remote `origin`
(`ssh://ssh.sourcecraft.dev/imbok/cosmos-ontology.git` → `imbok/cosmos-ontology`).
Синхронизация статусов (§11.7): ✅ → closed (+ обязательный комментарий-итог),
🚧 → inProgress, 🔎/⏳/📋 → open.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import plan_lib as pl

MAP_NAME = "sc-map.json"
DEFAULT_STATUS = "open"
STATUS_MAP = {"✅": "closed", "🚧": "inProgress"}


# --- git/окружение -----------------------------------------------------------

def git(args, cwd):
    r = subprocess.run(["git", *args], capture_output=True, text=True,
                       check=False, cwd=str(Path(cwd).resolve()))
    return r.stdout.strip() if r.returncode == 0 else ""


def repo_slug(plans_dir):
    url = git(["remote", "get-url", "origin"], plans_dir)
    if not url:
        return None
    url = re.sub(r"^(ssh://|https://|git@)", "", url)
    url = re.sub(r"^[^/]+[/:]", "", url)          # хост
    url = re.sub(r"\.git$", "", url)
    return url or None


def src(args, cwd):
    try:
        return subprocess.run(["src", *args], capture_output=True, text=True,
                              check=False, cwd=str(Path(cwd).resolve()))
    except FileNotFoundError:
        print("Ошибка: CLI `src` не найден в PATH (см. навык src-cli: `src auth login`).",
              file=sys.stderr)
        sys.exit(2)


def src_ok(args, cwd):
    r = src(args, cwd)
    if r.returncode != 0:
        return False, r.stderr.strip() or r.stdout.strip()
    return True, r.stdout.strip()


# --- Карта связей ------------------------------------------------------------

def map_path(plans_dir):
    return Path(plans_dir) / MAP_NAME


def load_map(plans_dir):
    p = map_path(plans_dir)
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data.setdefault("tasks", {})
            data.setdefault("milestones", {})
            data.setdefault("releases", {})
            return data
        except (OSError, ValueError) as exc:
            print(f"Предупреждение: {MAP_NAME} не разобран ({exc}) — начинаю новую карту",
                  file=sys.stderr)
    return {"repo": None, "tasks": {}, "milestones": {}, "releases": {}}


def save_map(plans_dir, data):
    p = map_path(plans_dir)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")


def task_name(task):
    idx = pl.column_index(task["header"], "задач")
    if idx is None:
        return "—"
    return task["cells"][idx].strip() or "—"


def task_sort_key(task_id):
    m = re.match(r"^E(\d+)\.(\d+)$", task_id, re.IGNORECASE)
    if m:
        return ("E", int(m.group(1)), int(m.group(2)))
    try:
        return ("N", *[int(x) for x in task_id.split(".")])
    except ValueError:
        return ("N", task_id)


def task_status(task):
    idx = pl.column_index(task["header"], "статус")
    cell = task["cells"][idx].strip() if idx is not None else ""
    return pl.status_primary(cell) or "—"


def issue_url(repo, slug):
    host = "https://sourcecraft.dev"
    return f"{host}/{repo}/issue/{slug}"


# --- Команды -----------------------------------------------------------------

def cmd_detect(args):
    auth_rc = src(["auth", "status"], args.plans)
    repo = repo_slug(args.plans) or repo_slug(args.plans.parent)
    print(f"src auth: {'авторизован' if auth_rc.returncode == 0 else 'НЕ авторизован (src auth login)'}")
    print(f"репозиторий (-R): {repo or 'не определён (нет origin)'}")
    m = load_map(args.plans)
    print(f"карта связей: {map_path(args.plans)} "
          f"(задач — {len(m['tasks'])}, вех — {len(m['milestones'])}, релизов — {len(m['releases'])})")
    return 0 if (auth_rc.returncode == 0 and repo) else 1


def cmd_issues(args):
    tasks = pl.collect_tasks(args.plans)
    open_map = {}
    for tid, task in tasks.items():
        status = task_status(task)
        open_map[tid] = {
            "task": task, "name": task_name(task), "status": status,
            "podreliz": task.get("podreliz") or "—",
        }

    slug = repo_slug(args.plans)
    if not slug:
        print("Ошибка: не определён репозиторий (-R) — нет git remote origin.", file=sys.stderr)
        return 2
    data = load_map(args.plans)
    if data.get("repo") not in (None, slug):
        print(f"Предупреждение: карта привязана к {data['repo']}, сейчас — {slug} (переопределяю)")
    data["repo"] = slug

    created = synced = skipped = 0
    rows = []
    for tid in sorted(open_map, key=task_sort_key):
        t = open_map[tid]
        entry = data["tasks"].get(tid)
        issue_slug = (entry or {}).get("issue")

        # 1. Создание отсутствующих issues
        if entry is None:
            if not args.create:
                rows.append((tid, t["name"], t["status"], "—", "нет issue (--create)"))
                skipped += 1
                continue
            title = f"{tid}: {t['name']}"
            desc = (f"Задача плана `{tid}` (подрелиз {t['podreliz']}).\n\n"
                    f"Источник истины: `plans/` (конвенция планирования).\n"
                    f"Статус в плане: {t['status']} (§3).")
            ok, out = src_ok(["issue", "create", "-R", slug, "--title", title,
                              "--description", desc, "--status", "open",
                              "--json"], args.plans)
            if not ok:
                print(f"Ошибка создания issue для {tid}: {out}", file=sys.stderr)
                continue
            new_slug = ""
            try:
                new_slug = json.loads(out).get("slug") or ""
            except ValueError:
                pass
            if not new_slug:
                # fallback: ищем созданный issue по названию (свежие первыми)
                ok_l, lst = src_ok(["issue", "list", "-R", slug,
                                    "--json=slug,title", "--sort", "-created-at",
                                    "--limit", "10"], args.plans)
                if ok_l:
                    try:
                        for item in json.loads(lst):
                            if item.get("title") == title:
                                new_slug = item.get("slug") or ""
                                break
                    except ValueError:
                        pass
            if not new_slug:
                print(f"Не удалось определить slug созданного issue ({tid}) — "
                      f"повторите sc_sync.py issues --create", file=sys.stderr)
                continue
            entry = {"issue": new_slug, "url": issue_url(slug, new_slug),
                     "title": title, "created": date.today().isoformat()}
            data["tasks"][tid] = entry
            created += 1
            rows.append((tid, t["name"], t["status"], f"issue #{new_slug}",
                         "создан (зеркало §11.7)"))
            issue_slug = new_slug
        else:
            rows.append((tid, t["name"], t["status"], f"issue #{issue_slug}", "—"))

        # 2. Синхронизация статуса зеркала (✅ → closed + комментарий §11.7)
        if args.sync_status and issue_slug:
            desired = STATUS_MAP.get(t["status"], DEFAULT_STATUS)
            ok_cur, cur = src_ok(["issue", "get", issue_slug, "-R", slug,
                                  "--json=status"], args.plans)
            current = ""
            if ok_cur:
                try:
                    cur_json = json.loads(cur)
                    st = cur_json.get("status")
                    current = st.get("slug", "") if isinstance(st, dict) else str(st or "")
                except ValueError:
                    current = ""
            if current and current != desired:
                edit = ["issue", "edit", issue_slug, "-R", slug,
                        "--status", desired, "--silent"]
                if desired == "closed":
                    body = (f"Закрыто задачей `{tid}` (подрелиз {t['podreliz']}) — "
                            f"план `plans/` (§11.7: итоги — в отчёте задачи). Дата: "
                            f"{date.today().isoformat()}.")
                    src(["issue", "add-comment", issue_slug, "-R", slug,
                         "--body", body, "--silent"], args.plans)
                ok_edit, err = src_ok(edit, args.plans)
                if ok_edit:
                    synced += 1
                    rows[-1] = rows[-1][:4] + (f"статус issue: {current} → {desired}",)
                else:
                    print(f"Ошибка смены статуса issue {issue_slug}: {err}", file=sys.stderr)

        # 3. Привязка к вехе подрелиза
        if args.link_milestone and issue_slug:
            ms = data["milestones"].get(t["podreliz"])
            if ms and ms.get("slug") and ms.get("linked") is not True:
                ok_m, err = src_ok(["issue", "edit", issue_slug, "-R", slug,
                                    "--milestone", ms["slug"], "--silent"], args.plans)
                if ok_m:
                    ms.setdefault("tasks", []).append(tid)
                    ms["linked"] = ms.get("linked", True)
                    rows[-1] = rows[-1][:4] + (f"связана с вехой {ms['slug']}",)

    if args.json:
        print(json.dumps({"repo": slug, "created": created, "status_synced": synced,
                          "no_issue": skipped,
                          "tasks": [{"id": r[0], "status": r[2], "issue": r[3],
                                     "note": r[4]} for r in rows]},
                         ensure_ascii=False, indent=2))
    else:
        for tid, name, status, issue, note in rows:
            print(f"{tid:<10} {status:<8} {issue:<14} {note}")
        print(f"\nИтого: создано {created}, синхронизировано статусов {synced}, "
              f"без issue — {skipped} (карта: {MAP_NAME}).")
    save_map(args.plans, data)
    return 0


def cmd_milestone(args):
    slug_repo = repo_slug(args.plans)
    if not slug_repo:
        print("Ошибка: не определён репозиторий (-R).", file=sys.stderr)
        return 2
    if not re.match(r"^\d+\.\d+\.\d+$", args.podreliz):
        print(f"Ошибка: подрелиз {args.podreliz} не вида X.Y.Z", file=sys.stderr)
        return 2
    data = load_map(args.plans)
    entry = data["milestones"].get(args.podreliz)
    if entry and entry.get("slug"):
        print(f"Веха подрелиза {args.podreliz} уже на портале: {entry['slug']}")
        return 0

    title = args.title or f"Релиз v{args.podreliz}"
    slug = "v" + args.podreliz.replace(".", "-")
    create = ["milestone", "create", "-R", slug_repo, "--name", title,
              "--slug", slug, "--silent"]
    if args.deadline:
        attempt = create + ["--deadline", args.deadline]
        ok, err = src_ok(attempt, args.plans)
        if not ok and "deadline" in err.lower():
            # часть версий src не поддерживает --deadline — дедлайн остаётся
            # в карте (plans/sc-map.json) и в roadmap линии (§15.2)
            ok, err = src_ok(create, args.plans)
    else:
        ok, err = src_ok(create, args.plans)
    if not ok and "already exist" not in err:
        print(f"Ошибка создания вехи: {err}", file=sys.stderr)
        return 1
    data["milestones"][args.podreliz] = {
        "slug": slug, "title": title, "deadline": args.deadline or "",
    }
    save_map(args.plans, data)
    print(f"Веха {title} создана на портале (slug: {slug}) — "
          f"свяжите задачи: sc_sync.py issues --link-milestone")
    return 0


def cmd_release(args):
    slug_repo = repo_slug(args.plans)
    if not slug_repo:
        print("Ошибка: не определён репозиторий (-R).", file=sys.stderr)
        return 2
    if not re.match(r"^\d+\.\d+\.\d+$", args.podreliz):
        print(f"Ошибка: подрелиз {args.podreliz} не вида X.Y.Z", file=sys.stderr)
        return 2
    tag = f"v{args.podreliz}"
    # тег должен существовать на origin (создаёт release-ship, §15.2)
    ok, err = src_ok(["repo", "list-tags", "-R", slug_repo], args.plans)
    if ok and tag not in err.split():
        print(f"Тег {tag} не найден на портале — выпустите подрелиз "
              f"(release-ship: release_ship.py plans {args.podreliz} --tag).", file=sys.stderr)
        return 1

    notes = args.notes
    if not notes and (Path(args.plans) / f"{args.podreliz}-release-notes.md").is_file():
        notes = str(Path(args.plans) / f"{args.podreliz}-release-notes.md")
    create = ["release", "create", "-R", slug_repo, "--tag", tag,
              "--title", f"Релиз {args.podreliz}"]
    if notes:
        create += ["--release-notes", Path(notes).read_text(encoding="utf-8")]
    if not args.draft:
        create += ["--publish"]
    ok, out = src_ok(create, args.plans)
    if not ok:
        print(f"Ошибка создания релиза: {out}", file=sys.stderr)
        return 1
    data = load_map(args.plans)
    data["releases"][tag] = {
        "title": f"Релиз {args.podreliz}", "created": date.today().isoformat(),
        "notes": notes or "",
    }
    save_map(args.plans, data)
    print(f"Релиз {tag} создан на портале SourceCraft"
          f"{'' if not args.draft else ' (черновик)'}")
    return 0


def cmd_check(args):
    tasks = pl.collect_tasks(args.plans)
    data = load_map(args.plans)
    problems = []
    mapped = 0
    for tid in sorted(tasks, key=task_sort_key):
        entry = data["tasks"].get(tid)
        if entry:
            mapped += 1
        else:
            problems.append(f"задача {tid} — без issue на портале (sc_sync.py issues --create)")
    for tid, entry in data["tasks"].items():
        if tid not in tasks:
            problems.append(f"issue #{entry.get('issue')} привязан к {tid}, "
                            f"которой нет в планах (задача переименована/удалена?)")
    for podreliz, ms in data["milestones"].items():
        linked = ms.get("tasks", [])
        orphans = [tid for tid in linked if tid not in tasks]
        if orphans:
            problems.append(f"веха {ms.get('slug')} содержит закрытые задачи: {', '.join(orphans)}")
    if problems:
        print(f"Зеркало SourceCraft: проблем — {len(problems)}")
        for p in problems:
            print(f"  - {p}")
        return 1
    print(f"Зеркало SourceCraft согласовано: задач {mapped}, "
          f"вех {len(data['milestones'])}, релизов {len(data['releases'])}.")
    return 0


def main(argv=None):
    # Путь планов: флаг --plans (после подкоманды); по умолчанию plans/.
    parser = argparse.ArgumentParser(
        description="Синхронизация планов с SourceCraft через CLI src (§11.7).")
    parser.add_argument("--plans", default="plans", dest="plans",
                        help="каталог планов (по умолчанию plans/)")

    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("detect", help="окружение: auth, -R, карта")
    p.set_defaults(func=cmd_detect)

    p = sub.add_parser("issues",
                       help="задачи планов → issues портала (--create/--sync-status/--link-milestone)")
    p.add_argument("--create", action="store_true", help="создавать отсутствующие issues")
    p.add_argument("--sync-status", action="store_true",
                   help="синхронизировать статусы (✅→closed + комментарий §11.7)")
    p.add_argument("--link-milestone", action="store_true",
                   help="привязать issues к вехам подрелизов")
    p.add_argument("--json", action="store_true", help="машинночитаемый вывод")
    p.set_defaults(func=cmd_issues)

    p = sub.add_parser("milestone", help="веха подрелиза (milestone)")
    p.add_argument("podreliz")
    p.add_argument("--deadline", default=None, help="ГГГГ-ММ-ДД")
    p.add_argument("--title", default=None)
    p.set_defaults(func=cmd_milestone)

    p = sub.add_parser("release", help="релиз портала по тегу vX.Y.Z")
    p.add_argument("podreliz")
    p.add_argument("--notes", default=None, help="файл release notes")
    p.add_argument("--draft", action="store_true", help="создать черновик релиза")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_release)

    p = sub.add_parser("check", help="целостность зеркала")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    args.plans = Path(getattr(args, "plans_pos", None)
                      or getattr(args, "plans", None)
                      or ("plans" if Path("plans").exists() else "."))
    if not Path(args.plans).exists():
        print(f"Ошибка: каталог планов не найден: {args.plans}", file=sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
