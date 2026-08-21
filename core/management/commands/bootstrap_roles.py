from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Legacy Owner / Office / Gate groups (migration 0030 copies them into UserAccess)."

    def handle(self, *args, **options):
        for name in ("Owner", "Office", "Gate"):
            group, created = Group.objects.get_or_create(name=name)
            self.stdout.write(f"{name}: {'created' if created else 'exists'}")
        self.stdout.write("New grants are set in Company → User Manager (features / reports / notifications).")
