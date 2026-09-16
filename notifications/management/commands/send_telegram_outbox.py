from django.core.management.base import BaseCommand, CommandError

from notifications.services import build_message, process_telegram_outbox


class Command(BaseCommand):
    help = "Send due Telegram outbox messages with bounded retries"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        if options["limit"] < 0:
            raise CommandError("--limit must be non-negative")
        try:
            count = process_telegram_outbox(limit=options["limit"])
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Processed {count} Telegram outbox messages")

    def _send_outbox(self, outbox, token):
        return process_telegram_outbox(limit=1, token=token, outbox_id=outbox.pk)
