"""Daily electricity + salary due reminders. Wire from cron — do not spam.

Example: 7 8 * * *  cd /opt/stockflow && .venv/bin/python manage.py expense_reminders
"""

from django.core.management.base import BaseCommand

from core.expense import run_expense_reminders


class Command(BaseCommand):
    help = "Push in-app (and ntfy) reminders for electricity bills and salary due dates."

    def handle(self, *args, **options):
        stats = run_expense_reminders()
        self.stdout.write(
            f"expense reminders: electricity={stats['electricity']} salary={stats['salary']}"
        )
