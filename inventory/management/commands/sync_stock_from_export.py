from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from core.models import Store
from inventory.import_services import STOCK_COLUMN_LABELS, preview_stock_sync, sync_stock_from_export


class Command(BaseCommand):
    help = "Synchronize a full stock export directly, recording every stock movement."

    def add_arguments(self, parser):
        parser.add_argument("csv_path", help="UTF-8 CSV converted from the full stock export.")
        parser.add_argument("--store-id", type=int, help="Target store ID; defaults to the first active store.")
        parser.add_argument("--actor", default="2you", help="Active username recorded in the audit log.")
        parser.add_argument("--source-sha256", default="", help="SHA-256 of the original workbook.")
        parser.add_argument("--source-label", default="", help="Original workbook name for the audit trail.")
        parser.add_argument(
            "--stock-column",
            choices=tuple(STOCK_COLUMN_LABELS),
            default="stock_gs",
            help="Source column for target stock (default: stock_gs).",
        )
        parser.add_argument(
            "--archive-zero-stock",
            action="store_true",
            help="Deactivate variants and products whose imported stock is zero, preserving their history.",
        )
        parser.add_argument("--dry-run", action="store_true", help="Show the reconciliation without writing anything.")

    def handle(self, *args, **options):
        csv_path = Path(options["csv_path"]).expanduser()
        if not csv_path.is_file():
            raise CommandError(f"CSV file not found: {csv_path}")
        stores = Store.objects.filter(is_active=True).select_related("business", "warehouse")
        store = stores.filter(pk=options["store_id"]).first() if options.get("store_id") else stores.order_by("pk").first()
        if not store:
            raise CommandError("Не найден активный магазин.")
        try:
            summary = preview_stock_sync(
                csv_path=csv_path,
                store=store,
                source_sha256=options["source_sha256"],
                stock_column=options["stock_column"],
            )
        except (OSError, UnicodeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(f"Магазин: {store.name} (ID {store.pk})")
        self.stdout.write(f"Файл: {options['source_label'] or csv_path.name}")
        self.stdout.write(
            f"Колонка количества: {STOCK_COLUMN_LABELS[options['stock_column']]}; отрицательные строки считаются нулём."
        )
        self.stdout.write(f"Строк исходного файла: {summary['row_counts'].get('source_rows', 0)}; точных повторов удалено: {summary['exact_duplicates']}")
        self.stdout.write(f"Текущих вариантов: {summary['existing_variants']}; совпало по штрихкоду: {summary['mapped_by_barcode']}; "
                          f"по названию, атрибутам и артикулу: {summary['mapped_by_attributes']}")
        self.stdout.write(f"Отсутствующих в отчёте вариантов с нулевым целевым остатком: {summary['zeroed_absent_variants']}")
        self.stdout.write(f"Новых вариантов: {summary['new_variants']}; новых карточек: {summary['new_product_families']}; "
                          f"новых единиц: {summary['new_units']}")
        self.stdout.write(f"Сумма положительных остатков источника: {summary['source_positive_units']}; "
                          f"целевой итог: {summary['target_total']}; текущий итог: {summary['current_total']}")
        self.stdout.write(f"Повторных штрихкодов разрешено по атрибутам: {summary['duplicate_barcode_groups']}; "
                          f"внутренних штрихкодов: {summary['generated_barcodes']}")
        if options["archive_zero_stock"]:
            self.stdout.write(
                f"Будет скрыто вариантов без остатка: {summary['variants_to_deactivate']} (история сохраняется)."
            )
        self.stdout.write(f"SHA-256 исходного файла: {summary['source_hash']}")
        self.stdout.write(f"SHA-256 CSV: {summary['csv_hash']}")

        if summary["unresolved"]:
            self.stdout.write(self.style.ERROR("Неоднозначности — синхронизация остановлена:"))
            for entry in summary["unresolved"]:
                rows = ", ".join(map(str, entry.get("rows", [])))
                title = entry.get("title") or entry.get("family") or ""
                self.stdout.write(
                    f"- {entry.get('kind')}: строки {rows or '—'}; штрихкод {entry.get('barcode') or '—'}; "
                    f"{title}; {entry['action']}"
                )
            raise CommandError("Есть неразрешённые строки; база не изменена.")
        self.stdout.write("Штрихкоды и все количества сопоставлены; целевой итог совпадает с источником.")

        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("Dry run завершён; база и остатки не изменены."))
            return

        try:
            actor = get_user_model().objects.get(username=options["actor"], is_active=True)
            result = sync_stock_from_export(
                csv_path=csv_path,
                store=store,
                actor=actor,
                source_sha256=options["source_sha256"],
                source_label=options["source_label"],
                stock_column=options["stock_column"],
                archive_zero_stock=options["archive_zero_stock"],
            )
        except get_user_model().DoesNotExist as exc:
            raise CommandError(f"Активный пользователь не найден: {options['actor']}") from exc
        except Exception as exc:
            raise CommandError(f"Синхронизация отменена; изменения откатились: {exc}") from exc

        self.stdout.write(self.style.SUCCESS("Остатки синхронизированы напрямую."))
        self.stdout.write(f"Вариантов: {result['variant_count']}; создано карточек: {result['created_products']}; "
                          f"создано вариантов: {result['created_variants']}")
        self.stdout.write(f"Остаток: {result['before_total']} → {result['after_total']}; "
                          f"записано движений: {result['movement_count']}")
        if options["archive_zero_stock"]:
            self.stdout.write(
                f"Скрыто вариантов: {result['deactivated_variants']}; "
                f"карточек: {result['deactivated_products']} (история сохранена)."
            )
        self.stdout.write(f"Audit: stock.import_sync; источник SHA-256: {result['source_hash']}")
