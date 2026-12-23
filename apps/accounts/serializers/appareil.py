from rest_framework import serializers

from apps.accounts.models import Appareil


class AppareilSerializer(serializers.ModelSerializer):
    type_appareil_display = serializers.CharField(
        source="get_type_appareil_display",
        read_only=True,
    )
    est_appareil_courant = serializers.SerializerMethodField()

    class Meta:
        model = Appareil
        fields = [
            "id",
            "utilisateur",
            "type_appareil",
            "type_appareil_display",
            "nom_appareil",
            "navigateur",
            "systeme_exploitation",
            "adresse_ip",
            "est_appareil_courant",
            "jeton_push",
            "identifiant_materiel",
            "derniere_activite",
            "revoque_le",
            "cree_le",
            "modifie_le",
        ]
        read_only_fields = [
            "id",
            "utilisateur",
            "type_appareil_display",
            "nom_appareil",
            "navigateur",
            "systeme_exploitation",
            "adresse_ip",
            "est_appareil_courant",
            "derniere_activite",
            "revoque_le",
            "cree_le",
            "modifie_le",
        ]

    def get_est_appareil_courant(self, obj: Appareil) -> bool:
        if hasattr(obj, "est_appareil_courant"):
            return bool(obj.est_appareil_courant)
        sid = self.context.get("session_courante_id", "")
        return bool(sid and obj.session_id and obj.session_id == sid)
