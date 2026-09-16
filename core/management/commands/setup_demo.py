from django.core.management.base import BaseCommand, CommandError
from core.demo import initialize_demo


class Command(BaseCommand):
    help = "Create local demo data (DEBUG + SQLite only; DEMO_PASSWORD from .env)."

    def handle(self, *args, **options):
        try:
            created = initialize_demo()
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS("Демо создано. Логин: demo; пароль: DEMO_PASSWORD из .env." if created else "Демо уже существует."))
