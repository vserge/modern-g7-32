#!/usr/bin/env python3
"""Рендер ЧТЗ (частного технического задания) из планов канона (E10.4, REQ-3).

Источники: plans/reqs.md (REQ-реестр, фильтр по эпику) + задачи планов
с тегами REQ-<n>. Конвейер: plan_lib → data.json → wrapper.typ
→ `typst compile` → artifacts/specs/<epic>/ЧТЗ-<epic>.pdf (+ .typ, meta.json).

Требует CLI `typst` (≥ 0.12; шрифты с кириллицей — встроенные).
Шаблон организации/проекта: --template <путь.typ> (сигнатура chtz(data)).

Использование:
  spec_render.py --epic E10 [--plans plans] [--template templates/typst/chtz-base.typ]
                 [--out artifacts/specs] [--org ИМЯ] [--product НАЗВАНИЕ]
  spec_render.py --epic E10 --check      # код 0 — ЧТЗ актуален, 1 — устарел
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan_lib as pl

REQ_RE = re.compile(r"REQ-\d+")
DEFAULT_TEMPLATE = "templates/typst/chtz-base.typ"


def load_reqs(plans_dir):
    """REQ-реестр: [(id, text, source, priority, epic, status)] + bytes для hash."""
    p = Path(plans_dir) / "reqs.md"
    if not p.is_file():
        print("plans/reqs.md не найден — реестр требований отсутствует (E10.2).",
              file=sys.stderr)
        sys.exit(2)
    raw = p.read_bytes()
    reqs = []
    for table in pl.parse_tables(p.read_text(encoding="utf-8")):
        for _line_no, cells in table.rows:
            if cells and REQ_RE.fullmatch(cells[0].strip()):
                pad = (cells + ["—"] * 6)[:6]
                reqs.append({"id": pad[0].strip(), "text": pad[1].strip(),
                             "source": pad[2].strip(), "priority": pad[3].strip(),
                             "epic": pad[4].strip(), "status": pad[5].strip()})
    return reqs, raw


def collect(plans_dir, epic):
    """Данные ЧТЗ эпика + hash источников (реестр + строки задач с тегами)."""
    reqs_all, reqs_bytes = load_reqs(plans_dir)
    reqs = [r for r in reqs_all if r["epic"] == epic]
    if not reqs:
        print(f"В реестре нет требований эпика {epic}.", file=sys.stderr)
        sys.exit(2)
    req_ids = {r["id"] for r in reqs}

    tasks = pl.collect_tasks(plans_dir)
    stages, trace, hash_parts = {}, [], [reqs_bytes]
    for tid, task in sorted(tasks.items(),
                            key=lambda kv: pl.task_sort_key(kv[0])):
        si = pl.column_index(task["header"], "статус")
        status_cell = task["cells"][si] if si is not None else ""
        if pl.TRANSFER_MARK in status_cell:
            continue  # ⏳-запись о переносе — в ЧТЗ не входит (§9.6)
        ni = pl.column_index(task["header"], "задач")
        name = task["cells"][ni].strip() if ni is not None else ""
        hits = sorted(set(REQ_RE.findall(name)) & req_ids)
        if not hits:
            continue
        hash_parts.append(f"{tid}\x1f{name}\x1f{status_cell}".encode("utf-8"))
        pod = task.get("podreliz") or tid.rsplit(".", 1)[0]
        st = pl.status_primary(status_cell) or "—"
        clean = re.sub(r"\s*\((?:REQ-[\d, ]+|↪ из [^)]+)\)\s*", " ", name).strip()
        stages.setdefault(pod, []).append(
            {"id": tid, "name": clean, "status": st})
        for rid in hits:
            trace.append({"req": rid, "tasks": tid, "podreliz": pod})

    # REQ без тегов задач — всё равно попадают в требования (раздел 2),
    # но в трассировку не включены (видно по пустой ячейке).
    trace_rows = [{**t} for t in trace]
    for r in reqs:
        if not any(t["req"] == r["id"] for t in trace_rows):
            trace_rows.append({"req": r["id"], "tasks": "—",
                               "podreliz": r.get("epic", "—")})
    order = {r["id"]: i for i, r in enumerate(reqs)}
    trace_rows.sort(key=lambda t: order.get(t["req"], 999))

    data = {
        "doc": {},
        "purpose": "",
        "requirements": reqs,
        "stages": [{"podreliz": p, "tasks": stages[p]}
                   for p in sorted(stages,
                                   key=lambda x: [pl.seg_key(s) for s in x.split(".")])],
        "acceptance": [
            "Приёмка по критериям приёмки задач эпика (plans/acceptance/)",
            "REQ ✅ verified владельцем; ЧТЗ актуален (--check по hash источников)",
        ],
        "trace": trace_rows,
    }
    src_hash = hashlib.sha256(b"\x1e".join(hash_parts)).hexdigest()
    return data, src_hash


def render(data, src_hash, template, out_dir, epic, org, product):
    out = Path(out_dir) / epic
    out.mkdir(parents=True, exist_ok=True)
    data["doc"] = {"title": f"ЧТЗ-{epic} — частное техническое задание",
                   "designation": f"ПК-ЧТЗ-{epic}",
                   "product": product,
                   "org": org, "date": date.today().isoformat(),
                   "rev": date.today().strftime("%y.%m")}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        shutil.copy(template, tmp / "template.typ")
        (tmp / "data.json").write_bytes(
            json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
        (tmp / "wrapper.typ").write_text(
            '#import "template.typ": chtz\n#chtz(json("data.json"))\n',
            encoding="utf-8")
        try:
            r = subprocess.run(["typst", "compile", "wrapper.typ", "out.pdf"],
                               cwd=tmp, capture_output=True, text=True)
        except FileNotFoundError:
            print("CLI `typst` не найден в PATH (https://typst.app).", file=sys.stderr)
            sys.exit(2)
        if r.returncode != 0:
            print(f"typst compile failed:\n{r.stderr}", file=sys.stderr)
            sys.exit(1)
        shutil.copy(tmp / "out.pdf", out / f"ЧТЗ-{epic}.pdf")
        shutil.copy(tmp / "wrapper.typ", out / f"ЧТЗ-{epic}.typ")
    (out / "render.meta.json").write_text(json.dumps(
        {"epic": epic, "src_hash": src_hash,
         "template": str(template), "org": org, "date": date.today().isoformat()},
        ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"ЧТЗ {epic}: {out / f'ЧТЗ-{epic}.pdf'}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Рендер ЧТЗ из планов (E10.4).")
    ap.add_argument("--epic", required=True, help="эпик, по REQ которого строится ЧТЗ")
    ap.add_argument("--plans", default="plans")
    ap.add_argument("--template", default=DEFAULT_TEMPLATE,
                    help="шаблон организации/проекта (сигнатура chtz(data))")
    ap.add_argument("--out", default="artifacts/specs")
    ap.add_argument("--org", default="—")
    ap.add_argument("--product", default=None, help="наименование модуля/подсистемы")
    ap.add_argument("--check", action="store_true",
                    help="не рендерить: код 0 — ЧТЗ актуален, 1 — устарел")
    args = ap.parse_args(argv)

    data, src_hash = collect(args.plans, args.epic)
    product = args.product or f"Эпик {args.epic} (по реестру требований reqs.md)"
    meta = Path(args.out) / args.epic / "render.meta.json"

    if args.check:
        if not meta.is_file():
            print("ЧТЗ не рендерился (render.meta.json нет) — устарел.")
            return 1
        stored = json.loads(meta.read_text(encoding="utf-8"))
        fresh = stored.get("src_hash") == src_hash
        print(f"ЧТЗ {args.epic}: {'актуален' if fresh else 'УСТАРЕЛ (перерендерьте)'}")
        return 0 if fresh else 1

    render(data, src_hash, args.template, args.out, args.epic, args.org, product)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
