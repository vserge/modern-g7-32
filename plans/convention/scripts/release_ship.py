#!/usr/bin/env python3
"""Выпуск подрелиза и контроль его целостности (§15.2, §9.4 DoD, §7.1).

Проверки (`--check`, по умолчанию) — «правило трёх ссылок» и согласованность:
  REL-OPEN-TASKS     — в подрелизе есть незакрытые задачи (🔎/📋/🚧; ⏳-хвост
                       без ↪ — блокер; «⏳ ↪ ID» — запись о переносе §9.6,
                       закрыта: DoD §9.4 — «все задачи ✅/❌/↪») (4.7.0.8);
  REL-REPORT-MISSING — для ✅-задачи нет отчёта в status/ (файл или текст с ID);
  REL-COMMIT-MISSING — для ✅-задачи нет коммита с ID (git log --grep);
  REL-CHANGELOG      — в CHANGELOG репозитория нет раздела версии;
  REL-VERSION        — VERSION репозитория не совпадает с версией подрелиза;
  REL-SECTION        — не заполнены поля секции (Фиксация состава §15.2, Выпуск, Выкат);
  REL-FREEZE         — дата фиксации состава позже даты выпуска (§15.2);
  REL-SCHEME         — версия не соответствует схеме версионирования линии (§15.6);
  REL-MONOTONIC      — версия не больше предыдущей (guard монотонности);
  REL-GATE           — план-гейт планов не пройден.
  REL-HEADER         — шапка canon/convention.md («Версия канона») ≠ VERSION
                       (4.8.0.3: отставание шапки — 4.7.2.b1)

Выпуск (`--ship`): проставить дату выпуска в секцию подрелиза; требует нуля
нарушений-блокеров. `--tag`: создать аннотированный тег `v<версия>` на HEAD
(релизные notes — `--notes FILE`). `--json` — машинночитаемый отчёт для
агентов и CI.

Использование:
  release_ship.py [PLANS_DIR] <X.Y.Z> [--check] [--ship] [--tag] [--notes FILE]
                  [--scheme auto|semver|calver|evover] [--json]
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import plan_lib as pl

try:
    import release_plan as rp  # схема версионирования + guard монотонности (§15.6)
except ImportError:  # скрипты лежат в одном каталоге
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import release_plan as rp

BLOCKING = {"🔎", "📋", "🚧", "⏳"}
SECTION_FIELDS = ("Выпуск", "Фиксация состава", "Выкат")


def fail(msg, code=2):
    print(f"Ошибка: {msg}", file=sys.stderr)
    sys.exit(code)


def git(args, plans_dir):
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True,
                              check=False, cwd=Path(plans_dir).resolve())
    except FileNotFoundError:
        return None


def find_repo_root(plans_dir):
    p = Path(plans_dir).resolve()
    for cand in [p, *p.parents]:
        if (cand / ".git").exists():
            return cand
    return p


def podreliz_context(plans_dir, podreliz):
    """Секция подрелиза: файл, заголовки, таблица задач, поля (Выпуск/Фиксация/Выкат)."""
    for path in pl.iter_markdown_files(plans_dir):
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        headings = {ln: pid for ln, pid, _ in pl.parse_podreliz_headings(text)}
        if podreliz not in headings.values():
            continue
        section_lines = sorted(ln for ln, pid in headings.items() if pid == podreliz)
        # первая таблица задач внутри секции
        table = None
        for t in pl.parse_tables(text):
            if not pl.is_task_table(t.header_cells):
                continue
            above = [h for h in section_lines if h < t.header_line]
            if above:
                table = t
                break
        # поля секции: между заголовком секции и следующим заголовком
        sec_start = min(section_lines)
        next_heads = [ln for ln in headings if ln > sec_start]
        sec_end = min(next_heads) if next_heads else len(lines) + 1
        fields = {}
        for ln, line in enumerate(lines, start=1):
            if not (min(section_lines) < ln < sec_end):
                continue
            m = re.match(r"^\s*-\s*(Выпуск|Фиксация состава|Выкат)\s*:\s*(.+?)\s*$", line)
            if m:
                fields[m.group(1)] = {"line": ln, "value": m.group(2)}
        return {
            "path": path, "lines": lines, "section_lines": sorted(section_lines),
            "table": table, "fields": fields,
            "headings": headings, "text": text,
        }
    return None


def report_exists(plans_dir, repo_root, task_id):
    """Третья ссылка ✅-задачи (§7.1/§3): файл каталога `status/**` с ID
    в имени или тексте; для плоской раскладки (репозиторий канона) —
    запись в `CHANGELOG.md` корня с ID задачи."""
    root = Path(repo_root)
    plans = root / "plans"
    base = plans if plans.is_dir() else root
    for f in base.rglob("*.md"):
        rel_parts = f.relative_to(root).parts
        if "status" not in rel_parts:
            continue
        if task_id in f.name:
            return str(f.relative_to(root))
        try:
            if task_id in f.read_text(encoding="utf-8"):
                return str(f.relative_to(root))
        except OSError:
            continue
    changelog = root / "CHANGELOG.md"
    if changelog.is_file() and task_id in changelog.read_text(encoding="utf-8"):
        return "CHANGELOG.md"
    return None


def task_name(task, default="—"):
    """Название задачи из колонки «Задача»."""
    idx = pl.column_index(task["header"], "задач")
    if idx is None:
        return default
    return task["cells"][idx].strip() or default


def commit_exists(plans_dir, task_id):
    r = git(["log", "--fixed-strings", "--format=%h", f"--grep={task_id}"], plans_dir)
    if r is None or r.returncode != 0:
        return None
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    return lines[0] if lines else None


def run_checks(plans_dir, repo_root, podreliz, section, tasks, scheme, prev_version):
    findings = []   # (code, file/loc, message); blocking codes — REL-OPEN/REPORT/COMMIT/FREEZE/MONOTONIC/GATE
    warnings = []
    pod_tasks = {tid: t for tid, t in tasks.items()
                 if t.get("podreliz") == podreliz}
    info = {"tasks_total": len(pod_tasks)}

    # 1. Незакрытые задачи (DoD §9.4: все задачи ✅/❌/↪)
    for tid, t in sorted(pod_tasks.items(), key=lambda kv: task_sort_key(kv[0])):
        status_idx = pl.column_index(t["header"], "статус")
        status = t["cells"][status_idx].strip() if status_idx is not None else ""
        bad = [m for m in BLOCKING if m in status]
        if bad and pl.TRANSFER_MARK not in status:
            loc = f"{t['path'].name}:{t['line']}"
            findings.append(("REL-OPEN-TASKS", loc,
                             f"{tid} не закрыта (статус «{status}»)"))
        elif bad:
            pass  # «⏳ ↪ ID» — запись о переносе (§9.6), работа ушла с преемником (4.7.0.8)
        elif pl.STATUS_DONE in status:
            info.setdefault("done", []).append(tid)
            rep = report_exists(plans_dir, repo_root, tid)
            if not rep:
                findings.append(("REL-REPORT-MISSING", str(t["path"].name),
                                 f"для ✅ {tid} нет отчёта в status/ (правило трёх ссылок, §7.1)"))
            else:
                info.setdefault("reports", {})[tid] = rep
            cm = commit_exists(plans_dir, tid)
            if not cm:
                findings.append(("REL-COMMIT-MISSING", str(t["path"].name),
                                 f"для ✅ {tid} нет коммита с ID (git log --grep)"))
            else:
                info.setdefault("commits", {})[tid] = cm
    info["open_count"] = sum(1 for f in findings if f[0] == "REL-OPEN-TASKS")

    # 2. Поля секции (§15.2)
    fields = section.get("fields", {}) if section else {}
    for name in SECTION_FIELDS:
        f = fields.get(name)
        value = f["value"] if f else ""
        if not value or value.startswith("—"):
            if name == "Фиксация состава":
                findings.append(("REL-FREEZE", f"{section['path'].name}",
                                 "не заполнена дата фиксации состава (§15.2)"))
            elif name == "Выпуск":
                warnings.append(f"дата выпуска не проставлена (заполнится при --ship)")
            else:
                warnings.append(f"поле «{name}» секции подрелиза не заполнено")
        else:
            info[f"field_{name}"] = value
    # даты: фиксация не позже выпуска
    dates = {}
    for name in ("Фиксация состава", "Выпуск"):
        v = info.get(f"field_{name}", "")
        m = re.match(r"\d{4}-\d{2}-\d{2}", v or "")
        if m:
            dates[name] = date.fromisoformat(m.group())
    if {"Фиксация состава", "Выпуск"} <= dates.keys() \
            and dates["Фиксация состава"] > dates["Выпуск"]:
        findings.append(("REL-FREEZE", str(section["path"].name),
                         "дата фиксации состава позже даты выпуска (§15.2)"))

    # 3. CHANGELOG
    cl = Path(repo_root) / "CHANGELOG.md"
    if cl.is_file():
        text = cl.read_text(encoding="utf-8")
        if not re.search(rf"^#+\s*\[?{re.escape(podreliz)}\]?", text, re.M):
            findings.append(("REL-CHANGELOG", "CHANGELOG.md",
                             f"нет раздела версии {podreliz}"))
    else:
        warnings.append("CHANGELOG.md не найден в корне репозитория")

    # 4. VERSION
    vf = Path(repo_root) / "VERSION"
    if vf.is_file():
        file_version = vf.read_text(encoding="utf-8").strip()
        if file_version != podreliz:
            findings.append(("REL-VERSION", "VERSION",
                             f"в VERSION {file_version}, выпускается {podreliz}"))
    else:
        warnings.append("VERSION не найден в корне репозитория")

    # 4a. ЧТЗ актуальность — предупреждение (4.8.1.b2; отложенное E10.5, REQ-4)
    reqs_md = plans_dir / "reqs.md"
    if reqs_md.is_file():
        spec = Path(__file__).resolve().parent / "spec_render.py"
        epics = set()
        for table in pl.parse_tables(reqs_md.read_text(encoding="utf-8")):
            epic_idx = pl.column_index(table.header_cells, "эпик")
            if epic_idx is None:
                continue
            for _ln, cells in table.rows:
                if cells and len(cells) > epic_idx and cells[epic_idx].strip():
                    epics.add(cells[epic_idx].strip())
        for e in sorted(epics):
            r = subprocess.run(
                [sys.executable, str(spec), "--epic", e, "--plans", str(plans_dir), "--check"],
                capture_output=True, text=True)
            if r.returncode != 0:
                warnings.append(
                    f"REL-ЧТЗ-STALE ({e}): {r.stdout.strip() or 'не рендерился'} "
                    f"— spec_render.py --epic {e}")

    # 4b. Шапка канона = версия выпуска (4.8.0.3 — сопровождающее 4.7.2)
    canon_conv = repo_root / "canon" / "convention.md"
    if canon_conv.is_file():
        hdr = re.search(r"Версия канона:\*\*\s*([0-9]+\.[0-9]+\.[0-9]+)",
                        canon_conv.read_text(encoding="utf-8"))
        if hdr and hdr.group(1) != podreliz:
            findings.append(("REL-HEADER", "canon/convention.md",
                             f"шапка «Версия канона» {hdr.group(1)} ≠ "
                             f"выпускается {podreliz}"))

    # 5. Схема и монотонность (§15.6)
    scheme_info = {"scheme": scheme}
    if scheme in ("semver", "calver", "evover") and not rp.looks_semver(podreliz) \
            and not rp.looks_calver(podreliz) and not re.match(r"^\d+\.\d+\.\d+$", podreliz):
        findings.append(("REL-SCHEME", plans_dir_name(plans_dir),
                         f"версия {podreliz} не соответствует схеме {scheme}"))
    history = []
    for tid2, t2 in tasks.items():
        p2 = t2.get("podreliz")
        if p2 and p2 != podreliz and re.match(r"^\d+\.\d+(\.\d+)?$", p2):
            history.append(p2)
    prev = [v for v in history if rp.version_key(v) < rp.version_key(podreliz)]
    if prev:
        prev_max = max(prev, key=rp.version_key)
        scheme_info["previous"] = prev_max
        if rp.version_key(podreliz) <= rp.version_key(prev_max):
            findings.append(("REL-MONOTONIC", plans_dir_name(plans_dir),
                             f"версия {podreliz} не больше предыдущей {prev_max}"))
    return findings, warnings, info


def plans_dir_name(plans_dir):
    return f"{Path(plans_dir).name}/"


def task_sort_key(task_id):
    """Канонический порядок ID (см. ``plan_lib.task_sort_key``)."""
    return pl.task_sort_key(task_id)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Выпуск подрелиза и контроль целостности (§15.2, §9.4, §7.1).")
    parser.add_argument("plans", nargs="?", default="plans", help="каталог планов")
    parser.add_argument("version", help="выпускаемый подрелиз (X.Y.Z)")
    parser.add_argument("--check", action="store_true",
                        help="только контроль целостности (по умолчанию)")
    parser.add_argument("--ship", action="store_true",
                        help="проставить дату выпуска (требует 0 блокеров)")
    parser.add_argument("--tag", action="store_true",
                        help="создать аннотированный тег v<версия> на HEAD")
    parser.add_argument("--tag-message", default=None, help="сообщение тега")
    parser.add_argument("--notes", metavar="FILE", default=None,
                        help="записать release notes в файл")
    parser.add_argument("--scheme", choices=("auto", "semver", "calver", "evover"),
                        default="auto", help="схема версионирования (§15.6, auto — определить)")
    parser.add_argument("--json", action="store_true",
                        help="машинночитаемый отчёт для агентов и CI")
    args = parser.parse_args(argv)

    plans_dir = Path(args.plans)
    if not plans_dir.exists():
        fail(f"каталог планов не найден: {plans_dir}")
    if not re.match(r"^\d+\.\d+\.\d+$", args.version):
        fail(f"подрелиз {args.version} не вида X.Y.Z")

    tasks = pl.collect_tasks(plans_dir)
    section = podreliz_context(plans_dir, args.version)
    if section is None:
        fail(f"секция подрелиза {args.version} не найдена в {plans_dir}")
    repo_root = find_repo_root(plans_dir)

    scheme = args.scheme
    if scheme == "auto":
        detected, _ = rp.detect_scheme(plans_dir)
        scheme = detected if detected in ("semver", "calver", "evover") else "semver"

    findings, warnings, info = run_checks(plans_dir, repo_root, args.version,
                                          section, tasks, scheme, None)

    # план-гейт (REL-GATE)
    gate_script = plans_dir / "convention" / "scripts" / "check.sh"
    if not gate_script.is_file():
        gate_script = Path(__file__).resolve().parent / "check.sh"
    gate_rc = 0
    if gate_script.is_file():
        r = subprocess.run(["bash", str(gate_script), str(plans_dir)],
                           capture_output=True, text=True)
        gate_rc = r.returncode
        if gate_rc:
            findings.append(("REL-GATE", f"plans/ (код {gate_rc})",
                             "план-гейт не пройден — см. нарушения выше в stderr"))

    blocking = [f for f in findings
                if f[0] in ("REL-OPEN-TASKS", "REL-REPORT-MISSING",
                            "REL-COMMIT-MISSING", "REL-FREEZE",
                            "REL-MONOTONIC", "REL-GATE", "REL-VERSION",
                            "REL-CHANGELOG", "REL-SCHEME")]

    release_date = date.today().isoformat()

    if args.json:
        print(json.dumps({
            "release": args.version, "plans": str(plans_dir), "scheme": scheme,
            "passed": not findings,
            "blocking": len(blocking), "warnings": len(warnings),
            "findings": [
                {"code": code, "location": loc, "message": message}
                for code, loc, message in findings
            ],
            "warnings": warnings,
            "info": info,
            "gate_exit_code": gate_rc,
        }, ensure_ascii=False, indent=2))
        return 1 if findings else 0

    for code, loc, message in findings:
        print(f"{loc}: {code}: {message}")
    for w in warnings:
        print(f"Предупреждение: {w}")

    if findings:
        print(f"\nВыпуск {args.version}: контроль целостности не пройден "
              f"({len(findings)} нарушений, из них блокирующих — {len(blocking)}).")
        return 1

    if args.ship:
        lines = section["lines"]
        f = section["fields"].get("Выпуск")
        if f:
            lines[f["line"] - 1] = re.sub(r"(- Выпуск:).*", rf"\1 {release_date}", lines[f["line"] - 1])
            section["path"].write_text("\n".join(lines) + "\n", encoding="utf-8")
            print(f"Дата выпуска проставлена: {release_date}")

    if args.notes:
        notes = [f"# Релиз {args.version} ({release_date})", "",
                 f"Схема версионирования: {scheme}", "",
                 "## Задачи подрелиза", "",
                 "| ID | Задача | Статус | Отчёт | Коммит |",
                 "|---|---|---|---|---|"]
        for tid in sorted(info.get("done", []), key=task_sort_key):
            notes.append(f"| {tid} | {task_name(tasks[tid])} | ✅ "
                         f"| {info.get('reports', {}).get(tid, '—')} "
                         f"| {info.get('commits', {}).get(tid, '—')} |")
        Path(args.notes).write_text("\n".join(notes) + "\n", encoding="utf-8")
        print(f"Release notes записаны: {args.notes}")

    if args.tag:
        tag = f"v{args.version}"
        message = args.tag_message or f"Релиз {args.version} ({release_date})"
        r = git(["tag", "-a", tag, "-m", message], plans_dir)
        if r is None or r.returncode != 0:
            fail(f"тег {tag} не создан: {r.stderr.strip() if r else ''}")
        print(f"Тег создан: {tag} (публикация: git push origin {tag})")

    if not (args.ship or args.tag or args.notes):
        print(f"\nВыпуск {args.version}: контроль целостности пройден ✓ "
              f"(задач ✅ — {len(info.get('done', []))}).")
        print("Выпуск: добавьте --ship (дата выпуска) и --tag (тег v%s)." % args.version)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
