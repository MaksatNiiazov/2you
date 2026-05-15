from django.core.management.base import BaseCommand, CommandError

from core.models import Business
from accounts.services import seed_roles


class Command(BaseCommand):
    help = "Seed default roles and permissions for a business"

    def add_arguments(self, parser):
        parser.add_argument("business_id", type=int)

    def handle(self, *args, **options):
        business_id = options["business_id"]
        try:
            business = Business.objects.get(pk=business_id)
        except Business.DoesNotExist as exc:
            raise CommandError("Business not found") from exc

        seed_roles(business=business)
        self.stdout.write(self.style.SUCCESS("Seeded roles and permissions."))
