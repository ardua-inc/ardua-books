from django.apps import AppConfig

class AccountingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounting"
    verbose_name = "Accounting"

    def ready(self):
        # Refuse writes dated in a closed period (accounting.period_lock).
        from accounting.period_lock import connect_signals

        connect_signals()
