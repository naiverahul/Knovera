"""Template context shared across chrome (unread notification count)."""


def notifications(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {"notif_unread": 0}
    # Gate users still see the count if they land on a page with chrome.
    from .models import AppNotification

    return {"notif_unread": AppNotification.objects.filter(is_read=False).count()}
