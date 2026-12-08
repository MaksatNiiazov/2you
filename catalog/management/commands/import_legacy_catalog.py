from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from catalog.import_services import import_legacy_catalog, preview_legacy_catalog, write_legacy_review_csv
from core.models import Store


class Command(BaseCommand):
    help = "Import in-stock products from a UTF-8 CSV export of the legacy catalog."

    def add_arguments(self, parser):
        parser.add_argument("csv_path", help="CSV path (for old .xls files, save/convert as UTF-8 CSV first).")
        parser.add_argument("--store-id", type=int, help="Target store ID; defaults to the first active store.")
        parser.add_argument("--actor", default="admin", help="Username recorded in the audit log.")
        parser.add_argument("--dry-run", action="store_true", help="Analyze and print the proposed import without writing data.")
        parser.add_argument("--replace-existing", action="store_true", help="Deactivate the current catalog and zero its stock before import.")
        parser.add_argument("--review-csv", help="Write a row-by-row product/color/size mapping for review.")

    def handle(self, *args, **options):
        csv_path = Path(options["csv_path"]).expanduser()
        if not csv_path.is_file():
            raise CommandError(f"CSV file not found: {csv_path}")
        try:
            preview = preview_legacy_catalog(csv_path)
        except (OSError, UnicodeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        if options.get("review_csv"):
            review_path = Path(options["review_csv"]).expanduser()
            try:
                write_legacy_review_csv(csv_path, review_path)
            except (OSError, UnicodeError, ValueError) as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(f"Mapping written to: {review_path}")

        self.stdout.write("Источник: {}".format(csv_path.name))
        self.stdout.write(f"Строк исходного файла: {preview.source_row_count}")
        self.stdout.write(f"Строк с положительным остатком: {preview.positive_stock_rows}")
        self.stdout.write(f"Будет импортировано строк после удаления точных дублей: {preview.row_count}")
        self.stdout.write(f"Собранных карточек товаров: {preview.family_count}")
        self.stdout.write(f"Цветовых сочетаний: {preview.colors}; принтов: {preview.prints}; размеров: {preview.sizes}")
        self.stdout.write(f"Суммарный остаток ВСЕ: {preview.positive_stock_total}")
        self.stdout.write(f"Пропущено строк без положительного остатка: {preview.zero_or_negative_rows_skipped}")
        self.stdout.write(f"Из них с отрицательным остатком: {preview.negative_stock_rows_skipped}")
        self.stdout.write(f"Повторных артикулов: {preview.repeated_article_count}; конфликтов одинаковых цвет-размер: {preview.collision_count}")
        self.stdout.write(f"Строк с отсутствующим штрих-кодом: {preview.missing_barcode}; повторяющихся штрих-кодов: {preview.duplicate_barcode_rows}")
        self.stdout.write(f"Строк без цены продажи: {preview.missing_sell_price}")
        self.stdout.write(f"SHA-256: {preview.source_hash}")

        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("Dry run завершён; база не изменена."))
            return

        if not options["replace_existing"]:
            raise CommandError("Для этой загрузки требуется --replace-existing, чтобы скрыть тестовый каталог.")
        try:
            store_query = Store.objects.filter(is_active=True).select_related("business", "warehouse")
            store = store_query.get(pk=options["store_id"]) if options.get("store_id") else store_query.order_by("pk").first()
            if not store:
                raise CommandError("Не найден активный магазин.")
            actor = get_user_model().objects.get(username=options["actor"], is_active=True)
            result = import_legacy_catalog(
                csv_path=csv_path, store=store, actor=actor, replace_existing=True,
            )
        except get_user_model().DoesNotExist as exc:
            raise CommandError(f"Активный пользователь не найден: {options['actor']}") from exc
        except Exception as exc:
            raise CommandError(f"Импорт отменён: {exc}") from exc

        self.stdout.write(self.style.SUCCESS("Импорт завершён."))
        for key, value in result.items():
            self.stdout.write(f"{key}: {value}")
