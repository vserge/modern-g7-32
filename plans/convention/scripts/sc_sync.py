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
  sc_sync.py milestones [--create] [--sync-state] [--link]     # массовая сверка
  sc_sync.py release <X.Y.Z> [--notes FILE] [--draft]
  sc_sync.py releases [--draft]                     # достройка релизов по тегам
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
# Ведущий статус в ячейке «Задача» (2-колоночные таблицы, §14) — uims-portal #453
LEADING_STATUS_RE = re.compile(
    r"^\s*(" + "|".join(re.escape(s) for s in pl.STATUSES) + r")")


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
    """Канонический порядок ID (см. ``plan_lib.task_sort_key``)."""
    return pl.task_sort_key(task_id)


def task_status(task):
    idx = pl.column_index(task["header"], "статус")
    cell = task["cells"][idx].strip() if idx is not None else ""
    status = pl.status_primary(cell)
    if status:
        return status
    # 2-колоночные таблицы (§14, «| ID | Задача |», uims-portal #453): колонки
    # «Статус» нет — ведущий эмодзи статуса стоит в колонке «Задача»; без
    # fallbacka --sync-status возвращает «—» и ✅-задачи не закрываются.
    # Эмодзи распознаётся только в начале ячейки — упоминание статуса внутри
    # названия («приём 📋 …») статусом не считается.
    name_idx = pl.column_index(task["header"], "задач")
    if name_idx is not None:
        m = LEADING_STATUS_RE.match(task["cells"][name_idx])
        if m:
            return m.group(1)
    return "—"


def issue_url(repo, slug):
    host = "https://sourcecraft.dev"
    return f"{host}/{repo}/issue/{slug}"


# --- Подрелизы из планов (источник истины) ------------------------------------

DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
ROADMAP_ROW_RE = re.compile(r"^\s*\|\s*(\d+(?:\.\d+){1,2})\s*\|")


def plans_subreleases(plans_dir):
    """Подрелизы планов: выпуски и дедлайны (patch-plan «Выпуск:», roadmap),
    задачи — по секциям размещения (§5).

    → {ver: {"released": "ГГГГ-ММ-ДД"|None, "deadline": str, "tasks": [ID]}}
      в каноническом порядке версий (plan_lib.seg_key)."""
    from summary import task_podreliz  # функции summary импорт-безопасны

    subs = {}

    def entry(ver):
        return subs.setdefault(ver, {"released": None, "deadline": "", "tasks": []})

    # patch-plan: заголовки секций «## Подрелиз X.Y.Z …» + «- Выпуск: …»
    pp = Path(plans_dir) / "patch-plan.md"
    if pp.is_file():
        current = None
        for line in pp.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("#"):
                h = pl.PODRELIZ_HEADING_RE.match(s)
                current = entry(h.group(2)) if h else None
                continue
            if current is not None and current["released"] is None \
                    and s.startswith("- Выпуск"):
                # дата должна идти сразу за «Выпуск:» — «— (запланирован: …)»
                # выпуском не является
                m = re.search(r"Выпуск:\s*(\d{4}-\d{2}-\d{2})", s)
                if m:
                    current["released"] = m.group(1)
    # roadmap: колонка «План» — дедлайн (только «чистая» дата ГГГГ-ММ-ДД),
    # колонка «Выпуск» — дата выпуска строки «… (тег vX.Y.Z)»
    rm = Path(plans_dir) / "roadmap.md"
    if rm.is_file():
        for line in rm.read_text(encoding="utf-8").splitlines():
            row = ROADMAP_ROW_RE.match(line)
            if not row:
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            e = entry(row.group(1))
            if len(cells) >= 3 and re.match(r"^\d{4}-\d{2}-\d{2}$", cells[2]) \
                    and not e["deadline"]:
                e["deadline"] = cells[2]
            if len(cells) >= 4 and f"тег v{row.group(1)}" in cells[3] \
                    and e["released"] is None:
                m = DATE_RE.search(cells[3])
                if m:
                    e["released"] = m.group(0)
    # задачи по секциям размещения (§5)
    tasks = pl.collect_tasks(plans_dir)
    for tid, task in tasks.items():
        ver = task_podreliz(task, tid)
        if ver in subs:
            subs[ver]["tasks"].append(tid)
    return {v: subs[v] for v in
            sorted(subs, key=lambda x: [pl.seg_key(s) for s in x.split(".")])}


def sorted_versions(versions):
    return sorted(versions, key=lambda v: [pl.seg_key(s) for s in v.split(".")])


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
        # ⏳-запись о переносе (§9.6) — зеркало следует за преемником (4.6.3.b2)
        if t["status"] == pl.STATUS_TRANSFERRED and entry is None:
            continue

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

        # 3. Привязка к вехе подрелиза — каждой задачи (учёт по списку
        #    ms["tasks"], а не по флагу «linked»: раньше после первой задачи
        #    флаг блокировал привязку остальных задач подрелиза)
        if args.link_milestone and issue_slug:
            ms = data["milestones"].get(t["podreliz"])
            if ms and ms.get("slug") and tid not in ms.get("tasks", []):
                ok_m, err = src_ok(["issue", "edit", issue_slug, "-R", slug,
                                    "--milestone", ms["slug"], "--silent"], args.plans)
                if ok_m:
                    ms.setdefault("tasks", []).append(tid)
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


def cmd_milestones(args):
    """Массовая сверка вех портала с подрелизами планов (§11.7, §15.1–15.2).

    --create      — создать отсутствующие вехи (дедлайн — «чистая» дата roadmap);
    --sync-state  — статус вехи по выпуску подрелиза: выпущен → closed, иначе open;
    --link        — привязать к вехам ВСЕ задачи подрелизов (issues из карты)."""
    slug_repo = repo_slug(args.plans)
    if not slug_repo:
        print("Ошибка: не определён репозиторий (-R).", file=sys.stderr)
        return 2
    subs = plans_subreleases(args.plans)
    data = load_map(args.plans)
    data["repo"] = data.get("repo") or slug_repo
    created = state_n = linked_n = 0
    rows = []

    if args.create:
        for ver, sub in subs.items():
            if data["milestones"].get(ver, {}).get("slug"):
                continue
            title = f"Релиз v{ver}"
            slug = "v" + ver.replace(".", "-")
            create = ["milestone", "create", "-R", slug_repo, "--name", title,
                      "--slug", slug, "--silent"]
            deadline = sub["deadline"]
            ok, err = src_ok(create + (["--deadline", deadline] if deadline else []),
                             args.plans)
            if not ok and deadline and "deadline" in err.lower():
                # часть версий src не поддерживает --deadline — дедлайн остаётся
                # в карте (plans/sc-map.json) и в roadmap линии (§15.2)
                ok, err = src_ok(create, args.plans)
            if not ok and "already exist" not in err.lower():
                print(f"Ошибка создания вехи {ver}: {err}", file=sys.stderr)
                continue
            data["milestones"][ver] = {"slug": slug, "title": title,
                                       "deadline": deadline, "tasks": []}
            created += 1
            rows.append((ver, slug, "создана" + (f" (дедлайн {deadline})" if deadline else "")))

    if args.sync_state:
        ok_l, lst = src_ok(["milestone", "list", "-R", slug_repo, "--json"],
                           args.plans)
        portal = {}
        if ok_l:
            try:
                for m in json.loads(lst):
                    if m.get("slug"):
                        portal[m["slug"]] = m.get("status") or "open"
            except ValueError:
                portal = {}
        for ver in sorted_versions(data["milestones"]):
            ms = data["milestones"][ver]
            sub = subs.get(ver) or {}
            want = "closed" if sub.get("released") else "open"
            cur = portal.get(ms.get("slug", ""))
            if cur and cur != want:
                ok_u, err = src_ok(["milestone", "update", ms["slug"], "-R",
                                    slug_repo, "--status", want, "--silent"],
                                   args.plans)
                if not ok_u:
                    print(f"Ошибка смены статуса вехи {ms['slug']}: {err}",
                          file=sys.stderr)
                    continue
                state_n += 1
                ms["state"] = want
                rows.append((ver, ms["slug"], f"веха: {cur} → {want}"))
            else:
                ms["state"] = cur or want

    if args.link:
        for ver in sorted_versions(data["milestones"]):
            ms = data["milestones"][ver]
            for tid in (subs.get(ver) or {}).get("tasks", []):
                entry = data["tasks"].get(tid)
                if not entry or tid in ms.get("tasks", []):
                    continue
                ok_m, err = src_ok(["issue", "edit", entry["issue"], "-R",
                                    slug_repo, "--milestone", ms["slug"],
                                    "--silent"], args.plans)
                if not ok_m:
                    print(f"Ошибка привязки {tid} к вехе {ms['slug']}: {err}",
                          file=sys.stderr)
                    continue
                ms.setdefault("tasks", []).append(tid)
                linked_n += 1
                rows.append((ver, ms["slug"], f"привязана задача {tid}"))

    save_map(args.plans, data)
    if args.json:
        print(json.dumps({"repo": slug_repo, "created": created,
                          "state_synced": state_n, "linked": linked_n,
                          "rows": [list(r) for r in rows]},
                         ensure_ascii=False, indent=2))
    else:
        for ver, slug, note in rows:
            print(f"{ver:<8} {slug:<10} {note}")
        print(f"\nИтого: вех создано {created}, статусов изменено {state_n}, "
              f"задач привязано {linked_n} (карта: {MAP_NAME}).")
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
    # замечание: тег должен быть запушен на origin ДО этой команды
    data = load_map(args.plans)
    data["releases"][tag] = {
        "title": f"Релиз {args.podreliz}", "created": date.today().isoformat(),
        "notes": notes or "",
    }
    save_map(args.plans, data)
    print(f"Релиз {tag} создан на портале SourceCraft"
          f"{'' if not args.draft else ' (черновик)'}")
    return 0


def cmd_releases(args):
    """Достройка релизов портала по выпущенным подрелизам планов (§11.7, §15.2).

    Источник — планы: подрелиз с датой выпуска («Выпуск:» в patch-plan или
    «… (тег vX.Y.Z)» в roadmap) должен иметь релиз портала по тегу v<версия>.
    Идемпотентно: существующие (карта/портал) — пропускаются, записи портала
    без карты — заносятся в карту; выпущенный без тега — проблема (release-ship
    неполон: release_ship.py plans X.Y.Z --tag)."""
    slug_repo = repo_slug(args.plans)
    if not slug_repo:
        print("Ошибка: не определён репозиторий (-R).", file=sys.stderr)
        return 2
    subs = plans_subreleases(args.plans)
    data = load_map(args.plans)
    data["repo"] = data.get("repo") or slug_repo

    tags, portal_rels = set(), set()
    ok_t, tags_out = src_ok(["repo", "list-tags", "-R", slug_repo, "--json"],
                            args.plans)
    if ok_t:
        try:
            tags = {t.get("name") for t in json.loads(tags_out) if t.get("name")}
        except ValueError:
            tags = set()
    ok_r, rels_out = src_ok(["release", "list", "-R", slug_repo, "--json"],
                            args.plans)
    if ok_r:
        try:
            for r in json.loads(rels_out):
                tag_name = r.get("tag") or r.get("tag_name") or r.get("name")
                if tag_name:
                    portal_rels.add(tag_name)
        except ValueError:
            portal_rels = set()

    created = healed = problems = 0
    rows = []
    for ver, sub in subs.items():
        if not sub.get("released"):
            continue
        tag = f"v{ver}"
        if tags and tag not in tags:
            rows.append((tag, "ВЫПУЩЕН В ПЛАНАХ, тега нет на портале — "
                              "release-ship неполон (--tag)"))
            problems += 1
            continue
        if tag in data["releases"] or tag in portal_rels:
            if tag in portal_rels and tag not in data["releases"]:
                data["releases"][tag] = {"title": f"Релиз {ver}",
                                         "created": date.today().isoformat(),
                                         "notes": ""}
                healed += 1
                rows.append((tag, "записан в карту (был на портале без карты)"))
            continue
        notes = None
        cand = Path(args.plans) / f"{ver}-release-notes.md"
        if cand.is_file():
            notes = str(cand)
        create = ["release", "create", "-R", slug_repo, "--tag", tag,
                  "--title", f"Релиз {ver}"]
        if notes:
            create += ["--release-notes", Path(notes).read_text(encoding="utf-8")]
        if not args.draft:
            create += ["--publish"]
        ok, out = src_ok(create, args.plans)
        if not ok:
            print(f"Ошибка создания релиза {tag}: {out}", file=sys.stderr)
            problems += 1
            continue
        data["releases"][tag] = {"title": f"Релиз {ver}",
                                 "created": date.today().isoformat(),
                                 "notes": notes or ""}
        created += 1
        rows.append((tag, "создан (зеркало планов §11.7/§15.2)"
                          + (f", notes: {notes}" if notes else "")))

    save_map(args.plans, data)
    if args.json:
        print(json.dumps({"repo": slug_repo, "created": created,
                          "healed": healed, "problems": problems,
                          "rows": [list(r) for r in rows]},
                         ensure_ascii=False, indent=2))
    else:
        for tag, note in rows:
            print(f"{tag:<10} {note}")
        print(f"\nИтого: релизов создано {created}, в карту занесено {healed}, "
              f"проблем {problems} (карта: {MAP_NAME}).")
    return 0 if not problems else 1


def cmd_check(args):
    tasks = pl.collect_tasks(args.plans)
    data = load_map(args.plans)
    problems = []
    mapped = 0
    for tid in sorted(tasks, key=task_sort_key):
        entry = data["tasks"].get(tid)
        if entry:
            mapped += 1
        elif task_status(tasks[tid]) == pl.STATUS_TRANSFERRED:
            pass  # перенесённая задача — issue следует за преемником (4.6.3.b2)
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

    # Сверка вех и релизов с подрелизами планов (§11.7: планы — источник)
    subs = plans_subreleases(args.plans)
    for ver, sub in subs.items():
        if sub["released"] and f"v{ver}" not in data["releases"]:
            problems.append(f"подрелиз {ver} выпущен ({sub['released']}), релиза нет "
                            f"в зеркале (sc_sync.py releases)")
        if ver not in data["milestones"]:
            problems.append(f"подрелиз {ver} — вехи нет в зеркале "
                            f"(sc_sync.py milestones --create)")
    for tag in data["releases"]:
        ver = tag[1:] if tag.startswith("v") else tag
        if ver in subs and not subs[ver]["released"]:
            problems.append(f"релиз {tag} есть в зеркале, но подрелиз {ver} "
                            f"не помечен выпущенным в планах (patch-plan/roadmap)")
    for ver in sorted_versions(data["milestones"]):
        ms = data["milestones"][ver]
        sub = subs.get(ver) or {}
        if sub.get("released") and ms.get("state") != "closed":
            problems.append(f"веха {ms.get('slug')}: подрелиз {ver} выпущен — "
                            f"веху следует закрыть (sc_sync.py milestones --sync-state)")
        linked_now = set(ms.get("tasks", []))
        missing = []
        for tid in sub.get("tasks", []):
            if tid in linked_now:
                continue
            si = pl.column_index(tasks[tid]["header"], "статус")
            cell = tasks[tid]["cells"][si] if si is not None else ""
            if pl.TRANSFER_MARK in cell:
                continue  # ⏳-запись о переносе — веха у преемника (4.6.3.b2)
            missing.append(tid)
        if missing:
            problems.append(f"веха {ms.get('slug')}: не привязаны задачи: "
                            f"{', '.join(missing)} (sc_sync.py milestones --link)")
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

    p = sub.add_parser("milestones",
                       help="массовая сверка вех с подрелизами планов (--create/--sync-state/--link)")
    p.add_argument("--create", action="store_true",
                   help="создать отсутствующие вехи (дедлайн — «чистая» дата roadmap)")
    p.add_argument("--sync-state", action="store_true",
                   help="статус вехи по выпуску подрелиза: выпущен → closed, иначе open")
    p.add_argument("--link", action="store_true",
                   help="привязать к вехам все задачи подрелизов (issues из карты)")
    p.add_argument("--json", action="store_true", help="машинночитаемый вывод")
    p.set_defaults(func=cmd_milestones)

    p = sub.add_parser("releases",
                       help="достройка релизов портала по тегам выпущенных подрелизов")
    p.add_argument("--draft", action="store_true", help="создавать черновики (без --publish)")
    p.add_argument("--json", action="store_true", help="машинночитаемый вывод")
    p.set_defaults(func=cmd_releases)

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
