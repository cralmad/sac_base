from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from pages.core.models import Pais


class Filial(models.Model):
    id = models.BigAutoField(primary_key=True)
    codigo = models.CharField(max_length=20, unique=True)
    nome = models.CharField(max_length=100, unique=True)
    pais_endereco = models.ForeignKey(
        Pais,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="filiais_endereco",
    )
    pais_atuacao = models.ForeignKey(
        Pais,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="filiais_atuacao",
    )
    is_matriz = models.BooleanField(default=False)
    ativa = models.BooleanField(default=True)
    numero = models.CharField(max_length=15, null=True, blank=True)
    sms_confirm = models.BooleanField(default=False)
    lat_deposito = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    lng_deposito = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)

    class Meta:
        db_table = "filial"
        ordering = ["nome"]
        constraints = [
            models.UniqueConstraint(
                fields=["is_matriz"],
                condition=Q(is_matriz=True),
                name="unique_matriz_true",
            )
        ]

    def clean(self):
        if not self.pk and not Filial.objects.exists() and not self.is_matriz:
            raise ValidationError({"is_matriz": "O primeiro cadastro de matriz/filial deve ser a matriz."})

        matriz_qs = Filial.objects.filter(is_matriz=True)
        if self.pk:
            matriz_qs = matriz_qs.exclude(pk=self.pk)

        if self.is_matriz and matriz_qs.exists():
            raise ValidationError({"is_matriz": "Já existe uma matriz cadastrada."})

        if not self.is_matriz and not self.pk and not Filial.objects.filter(is_matriz=True).exists() and Filial.objects.exists():
            raise ValidationError({"is_matriz": "A primeira unidade deve ser cadastrada como matriz."})

    def save(self, *args, **kwargs):
        self.codigo = (self.codigo or "").strip().upper()
        self.nome = (self.nome or "").strip().upper()
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.nome


class UsuarioFilial(models.Model):
    id = models.BigAutoField(primary_key=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="filiais_vinculadas",
    )
    filial = models.ForeignKey(
        Filial,
        on_delete=models.CASCADE,
        related_name="usuarios_vinculados",
    )
    pode_consultar = models.BooleanField(default=True)
    pode_escrever = models.BooleanField(default=False)
    ativo = models.BooleanField(default=True)

    class Meta:
        db_table = "usuario_filial"
        constraints = [
            models.UniqueConstraint(
                fields=["usuario", "filial"],
                name="unique_usuario_filial",
            )
        ]

    def __str__(self):
        return f"{self.usuario} - {self.filial}"


class FilialConfig(models.Model):
    id = models.BigAutoField(primary_key=True)
    filial = models.OneToOneField(
        Filial,
        on_delete=models.CASCADE,
        db_column="filial_id",
        related_name="config",
    )
    sms_padrao_1 = models.TextField(null=True, blank=True)
    sms_padrao_2 = models.TextField(null=True, blank=True)
    sms_auto = models.TimeField(
        null=True,
        blank=True,
        help_text="Horário (Lisboa) para envio automático de SMS. Formato 24h — ex.: 08:00. Deixe em branco para desativar.",
    )
    email_template_assunto = models.CharField(max_length=200, null=True, blank=True)
    email_template_corpo = models.TextField(null=True, blank=True)
    sms_padrao_avaliacao = models.TextField(
        null=True,
        blank=True,
        help_text="Template SMS da pesquisa de satisfação. Use {nome}, {pedido}, {filial} e {link_avaliacao}.",
    )
    email_auto = models.TimeField(
        null=True,
        blank=True,
        help_text="Horário (Lisboa) para envio automático diário de e-mails de avaliação.",
    )
    email_nome_remetente = models.CharField(max_length=120, null=True, blank=True)
    gsheets_spreadsheet_id = models.CharField(max_length=200, null=True, blank=True)
    gsheets_sheet_name = models.CharField(max_length=100, null=True, blank=True)
    gsheets_spreadsheet_id_2 = models.CharField(max_length=200, null=True, blank=True)
    gsheets_sheet_name_2 = models.CharField(max_length=100, null=True, blank=True)
    gmail_usuario = models.EmailField(
        max_length=254,
        null=True,
        blank=True,
        help_text="Conta Google Workspace cuja inbox é pesquisada (domain-wide delegation).",
    )
    custos_fixos_mensais = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text=(
            "Custos fixos mensais da operação. Base sempre de 30 dias para rateio "
            "no Relatório de Fechamento (custo_fixo × dias_do_período / 30)."
        ),
    )

    class Meta:
        db_table = "filial_config"

    def __str__(self):
        return f"Config - {self.filial}"
