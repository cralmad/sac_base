from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("filial", "0013_filialconfig_sms_padrao_avaliacao"),
    ]

    operations = [
        migrations.AddField(
            model_name="filialconfig",
            name="custos_fixos_mensais",
            field=models.DecimalField(
                decimal_places=2,
                default=Decimal("0"),
                help_text=(
                    "Custos fixos mensais da operação. Base sempre de 30 dias para rateio "
                    "no Relatório de Fechamento (custo_fixo × dias_do_período / 30)."
                ),
                max_digits=12,
            ),
        ),
    ]
