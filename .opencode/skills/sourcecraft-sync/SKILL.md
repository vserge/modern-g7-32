---
name: sourcecraft-sync
description: >
  Синхронизация планов с платформой SourceCraft через CLI `src` (§11.7):
  автоматическое создание задач портала (issues) из планов при планировании
  (`--create`), синхронизация статусов зеркала (✅ → closed + обязательный
  комментарий-итог, 🚧 → inProgress), вехи (milestones) подрелизов с
  дедлайнами при планировании, релизы портала (SourceCraft release) по тегам
  после release-ship, связывание задач ↔ вех ↔ релизов ↔ PR. Карта связей —
  `plans/sc-map.json` (зеркало, не источник истины; защищено от update.sh).
  Применять по запросам «создай issue», «синхронизируй планы с
  SourceCraft», «создай веху на портале», «создай релиз на портале»,
  «свяжи задачу и issue», «SourceCraft», «src». Работает совместно с навыком
  src-cli (auth, -R, --json).
---

# SourceCraft-синхронизация планов

Правило §11.7/§12: **трекер — зеркало, не источник истины**. Источник — планы
(`plans/`); портал получает зеркальные задачи (issues), вехи (milestones) и
релизы. Связи хранит карта `plans/sc-map.json` (вне `plans/convention/` —
не перезаписывается `update.sh`).

## Step 0 — окружение

```bash
src auth status                                   # авторизация (src-cli)
sc_sync.py plans detect                           # -R из origin + состояние карты
```

Репозиторий `-R` определяется из `origin` автоматически
(`ssh://…/imbok/cosmos-ontology.git` → `imbok/cosmos-ontology`).

## Step 1 — задачи планов → issues портала

```bash
# после plan.py add / правок планов:
sc_sync.py plans issues --create                  # создать отсутствующие issues
sc_sync.py plans issues --create --sync-status    # + статусы зеркала
sc_sync.py plans issues --create --sync-status --link-milestone --json
```

- новые задачи планов → issues «`ID`: название» (описание: подрелиз, статус §3,
  ссылка на источник — `plans/`);
- статусы зеркала (§3 → SourceCraft): ✅ → `closed` (+ **обязательный
  комментарий-итог** §11.7), 🚧 → `inProgress`, 🔎/⏳/📋 → `open`;
- карта: `ID → issue` (+ URL).

## Step 2 — вехи подрелизов (при планировании)

```bash
sc_sync.py plans milestone 1.2.0 --deadline 2027-01-12
sc_sync.py plans issues --create --sync-status --link-milestone
```

Веха = подрелиз линии (§15.1/§15.2): имя «Релиз v1.2.0», slug `v1-2-0`,
дедлайн — дата выпуска слота релизного поезда (SKILL `release-train`,
Step 2). Задачи подрелиза привязываются к вехе (`issue edit --milestone`).

## Step 3 — релиз портала (после release-ship)

```bash
release_ship.py plans 1.2.0 --ship --tag          # контроль + тег v1.2.0 (SKILL release-ship)
sc_sync.py plans release 1.2.0 --notes plans/status/v1.2.0-release-notes.md
```

Создаёт SourceCraft release по тегу `v1.2.0` (release notes из файла;
`--draft` — черновик) и записывает в карту. Без тега — отказ с подсказкой.

## Step 4 — целостность зеркала

```bash
sc_sync.py plans check                            # код 0 — согласовано
```

Отчёт: задачи без issues, issues-сироты (задача переименована/удалена),
вехи с закрытыми задачами.

## Правила (не нарушать)

- Планы — источник истины; портал обновляется **по планам**, не наоборот
  (изменения на портале без плана = расхождение зеркала, `check` это покажет).
- Закрытие issue с привязанной задачей — только с комментарий-итогом (§11.7).
- `src` — с `--json` (экономия токенов); разбор — без jq, средствами скрипта.
- Карта `sc-map.json` — не второй источник истины: удаляема и пересоздаваема
  (`issues --create` восстановит связи по названиям).
