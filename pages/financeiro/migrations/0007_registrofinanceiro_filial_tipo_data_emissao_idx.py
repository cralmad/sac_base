from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("financeiro", "0006_remove_registrofinanceiro_origem"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="registrofinanceiro",
            index=models.Index(
                fields=["filial", "tipo", "data_emissao"],
                name="rf_filial_tipo_emissao_idx",
            ),
        ),
    ]
