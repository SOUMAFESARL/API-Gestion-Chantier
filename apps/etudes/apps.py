from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class EtudesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.etudes"
    verbose_name = _("Espace Études et Circuit de Validation")
