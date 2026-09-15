"""Azure chat token ledger. Source of truth for daily budgets."""

from django.conf import settings
from django.db import models
from django.utils import timezone


class ChatUsage(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_usages",
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    usage_date = models.DateField(db_index=True)
    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    request_id = models.UUIDField(db_index=True)
    deployment = models.CharField(max_length=80, blank=True)
    ok = models.BooleanField(default=True)
    error_code = models.CharField(max_length=40, blank=True)
    tools = models.JSONField(default=list, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "usage_date"]),
            models.Index(fields=["usage_date"]),
        ]

    def __str__(self):
        return f"{self.user_id} {self.usage_date} {self.prompt_tokens}+{self.completion_tokens}"
