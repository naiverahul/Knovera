from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand

ROLES = ["Owner", "Office", "Gate"]


class Command(BaseCommand):
    help = "Create the Owner / Office / Gate groups."

    def handle(self, *args, **options):
        for name in ROLES:
            group, created = Group.objects.get_or_create(name=name)
            self.stdout.write(f"{name}: {'created' if created else 'exists'}")
        self.stdout.write("Assign users to groups in Admin → Users. Superusers count as Owner.")
