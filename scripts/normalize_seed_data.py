"""Нормализация справочника ингредиентов в существующей БД (P1-01).

Исправляет выдуманные коэффициенты импорта и политику воды без ломающих
изменений контрактов:
- `density_g_per_ml=1` / `grams_per_piece=100` без пометки `synthetic`
  в `source_notes` получают явную пометку synthetic (коэффициенты не удаляются,
  чтобы не ломать уже утверждённые рецепты с расхождением единиц);
- «Вода водопроводная» получает `purchase_policy.kind="not_purchased"` с причиной
  «вода из крана» (04 §2, 02 §1).

По умолчанию — только показать, что будет изменено (dry-run). Запись — с флагом
`--apply`: перед записью создаётся резервная копия через SQLite Backup API,
на время операции берётся эксклюзивная application_lock (сервер должен быть
остановлен; иначе понятная ошибка).

Запуск:
    uv run python scripts/normalize_seed_data.py --database data/mp.db
    uv run python scripts/normalize_seed_data.py --database data/mp.db --apply
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from app.db.backup import backup_db
from app.db.maintenance import application_lock
from scripts.build_acceptance_seed import normalize_ingredient_document, synthetic_coefficients


def pending_changes(database: Path) -> list[tuple[int, str]]:
    """Строки (id, новый document_json), требующие изменения. Только чтение."""
    with sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True) as connection:
        rows = connection.execute(
            "select id, document_json from ingredients order by id"
        ).fetchall()
    changes: list[tuple[int, str]] = []
    for row_id, document_json in rows:
        document = json.loads(document_json)
        normalized = normalize_ingredient_document(document)
        if normalized == document:
            continue
        changes.append((row_id, json.dumps(normalized, ensure_ascii=False)))
        print(
            f"#{row_id} {normalized.get('name')}: "
            f"{', '.join(synthetic_coefficients(document)) or 'политика воды'}"
        )
    return changes


def apply_changes(database: Path, changes: list[tuple[int, str]], backup_dir: Path) -> None:
    """Записать изменения под эксклюзивной блокировкой и после резервной копии."""
    with application_lock(database):
        backup_db(database, backup_dir)
        with sqlite3.connect(database) as connection:
            connection.executemany(
                "update ingredients set document_json = ? where id = ?",
                [(payload, row_id) for row_id, payload in changes],
            )
            connection.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("data/mp.db"))
    parser.add_argument("--backup-dir", type=Path, default=Path("data/backups"))
    parser.add_argument("--apply", action="store_true", help="Записать изменения (иначе dry-run)")
    args = parser.parse_args()
    if not args.database.exists():
        raise SystemExit(f"База не найдена: {args.database}")
    changes = pending_changes(args.database)
    if args.apply and changes:
        apply_changes(args.database, changes, args.backup_dir)
    mode = "изменено" if args.apply else "к изменению (dry-run)"
    print(f"карточек {mode}: {len(changes)} -> {args.database}")


if __name__ == "__main__":
    main()
