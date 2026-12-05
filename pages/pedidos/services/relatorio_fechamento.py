"""Relatório de Fechamento: agrega tentativas por data, aplica config/exceções e RF ENTRADA.

Modo opcional ``custo_operacional`` acrescenta SAÍDAs (agregadas), rateio de custos fixos
(FilialConfig, base 30 dias) e saldo no resumo — sem alterar o padrão Leroy Merlin.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

import logging

from django.db import DatabaseError
from django.db.models import Count, Sum
from django.db.utils import OperationalError, ProgrammingError

from pages.filial.models import FilialConfig
from pages.financeiro.models import (
    RegistroFinanceiro,
    RegistroFinanceiroStatus,
    RegistroFinanceiroTipo,
)

logger = logging.getLogger(__name__)
from pages.logistica_config.models import ConfiguracaoLogistica
from pages.logistica_config.services.excecoes_resolucao import (
    carregar_contexto_excecoes_intervalo,
    resolver_reservados_para_data,
)
from pages.pedidos.models import TentativaEntrega

PERIODO_MAXIMO_DIAS = 365
DIAS_BASE_CUSTO_FIXO = 30

_DIAS_SEMANA_PT = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)


def formatar_data_coluna_fechamento(d: date) -> str:
    """Ex.: terça-feira, 12/05/2026 (weekday alinhado a `date.weekday()`, segunda=0)."""
    return f"{_DIAS_SEMANA_PT[d.weekday()]}, {d.strftime('%d/%m/%Y')}"


def formatar_inteiro_pt_br(n: int) -> str:
    """Agrupa milhares com ponto (ex.: 11111 -> '11.111')."""
    neg = n < 0
    x = abs(int(n))
    s = str(x)
    partes = []
    while len(s) > 3:
        partes.append(s[-3:])
        s = s[:-3]
    partes.append(s)
    corpo = ".".join(reversed(partes))
    return ("-" if neg else "") + corpo


def formatar_decimal_pt_br(valor: Decimal, casas_decimais: int = 2) -> str:
    """Formato monetário pt-BR: milhar com ponto, decimais com vírgula (ex.: 11.111,11)."""
    q = valor.quantize(Decimal(10) ** -casas_decimais)
    neg = q < 0
    q = abs(q)
    texto = format(q, f".{casas_decimais}f")
    parte_int, parte_frac = texto.split(".")
    # parte_int sem sinal; evita duplo '-' em negativos
    ip_num = int(parte_int)
    ip_fmt = formatar_inteiro_pt_br(ip_num)
    return ("-" if neg else "") + ip_fmt + "," + parte_frac


def parse_inteiro_pt_br(texto) -> int | None:
    """Converte inteiro formatado pt-BR (ex.: '11.111') para int."""
    if texto is None or texto == "":
        return None
    s = str(texto).strip().replace(".", "")
    if not s or s == "-":
        return None
    return int(s)


def parse_decimal_pt_br(texto) -> Decimal | None:
    """Converte decimal formatado pt-BR (ex.: '11.111,11') para Decimal."""
    if texto is None or texto == "":
        return None
    s = str(texto).strip()
    if not s:
        return None
    neg = s.startswith("-")
    s = s.lstrip("-").replace(".", "").replace(",", ".")
    if not s:
        return None
    d = Decimal(s)
    return -d if neg else d


def _item_expresso_linha_payload(item: dict) -> dict:
    """Monta o dict de exibição a partir do item em rf_por_data (só obs + valor formatado)."""
    raw_valor = item.get("valor", "0")
    return {
        "observacao": (item.get("observacao") or ""),
        "valor": formatar_decimal_pt_br(Decimal(str(raw_valor))),
    }


def validar_periodo(data_ini: date, data_fim: date, max_dias: int | None = None) -> str | None:
    limite = PERIODO_MAXIMO_DIAS if max_dias is None else max_dias
    if data_ini > data_fim:
        return "A data inicial não pode ser maior que a data final."
    if (data_fim - data_ini).days > limite:
        return f"O período máximo é de {limite} dias."
    return None


def _qs_rf_periodo(filial, data_ini: date, data_fim: date, tipo: str):
    """RF da filial no intervalo, excluindo cancelados (nunca entram no fechamento)."""
    return RegistroFinanceiro.objects.filter(
        filial=filial,
        tipo=tipo,
        data_emissao__range=(data_ini, data_fim),
    ).exclude(status=RegistroFinanceiroStatus.CANCELADO)


def _carregar_entradas_por_data(filial, data_ini: date, data_fim: date) -> dict[date, list[dict]]:
    """ENTRADAs detalhadas (obs + valor) para a coluna Expresso."""
    por_data: dict[date, list[dict]] = defaultdict(list)
    for r in (
        _qs_rf_periodo(filial, data_ini, data_fim, RegistroFinanceiroTipo.ENTRADA)
        .order_by("data_emissao", "id")
        .values("data_emissao", "observacao", "valor")
    ):
        vd = r["valor"]
        if not isinstance(vd, Decimal):
            vd = Decimal(str(vd))
        por_data[r["data_emissao"]].append(
            {
                "observacao": (r["observacao"] or ""),
                "valor": str(vd),
            }
        )
    return por_data


def _agregar_saidas_por_data(filial, data_ini: date, data_fim: date) -> dict[date, tuple[int, Decimal]]:
    """SAÍDAs agregadas no DB (qtd + soma) — evita carregar obs de cada título."""
    por_data: dict[date, tuple[int, Decimal]] = {}
    for row in (
        _qs_rf_periodo(filial, data_ini, data_fim, RegistroFinanceiroTipo.SAIDA)
        .values("data_emissao")
        .annotate(qtd=Count("id"), total=Sum("valor"))
        .order_by("data_emissao")
    ):
        total = row["total"] or Decimal("0")
        if not isinstance(total, Decimal):
            total = Decimal(str(total))
        por_data[row["data_emissao"]] = (int(row["qtd"] or 0), total.quantize(Decimal("0.01")))
    return por_data


def montar_relatorio_fechamento(
    filial,
    data_ini: date,
    data_fim: date,
    *,
    custo_operacional: bool = False,
) -> tuple[dict | None, str | None]:
    cfg = ConfiguracaoLogistica.objects.filter(filial=filial).first()
    if not cfg:
        return None, (
            "Não existe configuração de logística para a filial ativa. "
            "Cadastre-a em Logística > Cadastro > Configuração de Logística antes de emitir o relatório."
        )

    agg_rows = (
        TentativaEntrega.objects.filter(
            pedido__filial=filial,
            pedido__expresso=False,
            data_tentativa__range=(data_ini, data_fim),
        )
        .values("data_tentativa")
        .annotate(qtd_pedidos=Count("pedido_id", distinct=True))
        .order_by("data_tentativa")
    )
    qtd_por_data = {row["data_tentativa"]: int(row["qtd_pedidos"]) for row in agg_rows}

    exce_individual, periodos_excecao = carregar_contexto_excecoes_intervalo(cfg, data_ini, data_fim)

    rf_entrada_por_data = _carregar_entradas_por_data(filial, data_ini, data_fim)
    rf_saida_por_data: dict[date, tuple[int, Decimal]] = {}
    if custo_operacional:
        rf_saida_por_data = _agregar_saidas_por_data(filial, data_ini, data_fim)

    datas = set(qtd_por_data.keys()) | set(rf_entrada_por_data.keys())
    if custo_operacional:
        datas |= set(rf_saida_por_data.keys())

    v_unit_l = cfg.valor_unitario_ligeiro
    v_unit_p = cfg.valor_unitario_pesado

    tot_qtd = 0
    tot_l_q = 0
    tot_l_v = Decimal("0")
    tot_p_q = 0
    tot_p_v = Decimal("0")
    tot_res = 0
    tot_expresso_v = Decimal("0")
    tot_exc = 0
    tot_saidas_q = 0
    tot_saidas_v = Decimal("0")

    linhas = []
    for d in sorted(datas):
        qtd = qtd_por_data.get(d, 0)
        tem_tentativa = d in qtd_por_data

        if tem_tentativa:
            qty_l, qty_p = resolver_reservados_para_data(d, cfg, exce_individual, periodos_excecao)
            valor_l = (Decimal(qty_l) * v_unit_l).quantize(Decimal("0.01"))
            valor_p = (Decimal(qty_p) * v_unit_p).quantize(Decimal("0.01"))
            ped_reservados = int(cfg.pedidos_ligeiro) * int(qty_l) + int(cfg.pedidos_pesado) * int(qty_p)
            ped_excedentes = max(0, int(qtd) - ped_reservados)
        else:
            # Dia só com RF: não inventar receita contratual ligeiro/pesado.
            qty_l = qty_p = 0
            valor_l = valor_p = Decimal("0")
            ped_reservados = ped_excedentes = 0

        expresso_raw = rf_entrada_por_data.get(d, [])
        expresso_v_dia = Decimal("0")
        for ex_item in expresso_raw:
            expresso_v_dia += Decimal(str(ex_item.get("valor", "0")))
        tot_expresso_v += expresso_v_dia

        tot_qtd += int(qtd)
        tot_l_q += int(qty_l)
        tot_l_v += valor_l
        tot_p_q += int(qty_p)
        tot_p_v += valor_p
        tot_res += ped_reservados
        tot_exc += ped_excedentes

        expresso_fmt = [_item_expresso_linha_payload(x) for x in expresso_raw]

        linha = {
            "data": formatar_data_coluna_fechamento(d),
            "qtd_pedidos": formatar_inteiro_pt_br(int(qtd)),
            "ligeiro_quantidade": formatar_inteiro_pt_br(int(qty_l)),
            "ligeiro_valor": formatar_decimal_pt_br(valor_l),
            "pesado_quantidade": formatar_inteiro_pt_br(int(qty_p)),
            "pesado_valor": formatar_decimal_pt_br(valor_p),
            "pedidos_reservados": formatar_inteiro_pt_br(ped_reservados),
            "pedidos_excedentes": formatar_inteiro_pt_br(ped_excedentes),
            "expresso": expresso_fmt,
        }

        if custo_operacional:
            exc_v_dia = (Decimal(ped_excedentes) * cfg.valor_excedente).quantize(Decimal("0.01"))
            entradas_v = (valor_l + valor_p + exc_v_dia + expresso_v_dia).quantize(Decimal("0.01"))
            saidas_q, saidas_v = rf_saida_por_data.get(d, (0, Decimal("0")))
            saldo_dia = (entradas_v - saidas_v).quantize(Decimal("0.01"))

            tot_saidas_q += saidas_q
            tot_saidas_v += saidas_v

            # Ordem: Entradas (antes de Saídas) … Saldo no fim (sem custo fixo).
            linha["entradas_valor"] = formatar_decimal_pt_br(entradas_v)
            linha["saidas_quantidade"] = formatar_inteiro_pt_br(saidas_q)
            linha["saidas_valor"] = formatar_decimal_pt_br(saidas_v)
            linha["saldo_dia"] = formatar_decimal_pt_br(saldo_dia)

        linhas.append(linha)

    tot_exc_valor = (Decimal(tot_exc) * cfg.valor_excedente).quantize(Decimal("0.01"))

    valor_total_consolidado = (tot_l_v + tot_p_v + tot_exc_valor + tot_expresso_v).quantize(Decimal("0.01"))
    periodo_texto = f"{data_ini.strftime('%d/%m/%Y')} a {data_fim.strftime('%d/%m/%Y')}"

    totais = {
        "qtd_pedidos": formatar_inteiro_pt_br(tot_qtd),
        "ligeiro_quantidade": formatar_inteiro_pt_br(tot_l_q),
        "ligeiro_valor": formatar_decimal_pt_br(tot_l_v),
        "pesado_quantidade": formatar_inteiro_pt_br(tot_p_q),
        "pesado_valor": formatar_decimal_pt_br(tot_p_v),
        "pedidos_reservados": formatar_inteiro_pt_br(tot_res),
        "pedidos_excedentes": formatar_inteiro_pt_br(tot_exc),
        "pedidos_excedentes_valor": formatar_decimal_pt_br(tot_exc_valor),
        "expresso_valor": formatar_decimal_pt_br(tot_expresso_v),
    }

    payload = {
        "linhas": linhas,
        "totais": totais,
        "periodo_texto": periodo_texto,
        "valor_total_consolidado": formatar_decimal_pt_br(valor_total_consolidado),
        "periodo_maximo_dias": PERIODO_MAXIMO_DIAS,
        "custo_operacional": bool(custo_operacional),
    }

    if custo_operacional:
        # Rodapé alinhado à receita consolidada (evita deriva de arredondamento
        # entre soma diária de excedentes e o total global).
        saldo_linhas = (valor_total_consolidado - tot_saidas_v).quantize(Decimal("0.01"))
        totais["entradas_valor"] = formatar_decimal_pt_br(valor_total_consolidado)
        totais["saidas_quantidade"] = formatar_inteiro_pt_br(tot_saidas_q)
        totais["saidas_valor"] = formatar_decimal_pt_br(tot_saidas_v)
        totais["saldo_dia"] = formatar_decimal_pt_br(saldo_linhas)

        dias_periodo = (data_fim - data_ini).days + 1
        try:
            custos_mensais = FilialConfig.objects.filter(filial=filial).values_list(
                "custos_fixos_mensais", flat=True
            ).first()
        except (ProgrammingError, OperationalError, DatabaseError) as exc:
            logger.error(
                "Fechamento: falha ao ler custos_fixos_mensais (migration pendente?): %s",
                exc,
                exc_info=True,
            )
            return None, (
                "Banco desatualizado: falta a migration de custos fixos mensais "
                "(filial.0014_filialconfig_custos_fixos_mensais). "
                "Execute `python manage.py migrate` no Heroku e tente de novo."
            )
        if custos_mensais is None:
            custos_mensais = Decimal("0")
        elif not isinstance(custos_mensais, Decimal):
            custos_mensais = Decimal(str(custos_mensais))

        custos_rateados = (
            custos_mensais * Decimal(dias_periodo) / Decimal(DIAS_BASE_CUSTO_FIXO)
        ).quantize(Decimal("0.01"))

        if valor_total_consolidado > 0:
            pct = (custos_rateados / valor_total_consolidado * Decimal("100")).quantize(Decimal("0.01"))
            pct_fmt = formatar_decimal_pt_br(pct)
        else:
            pct_fmt = None

        saldo = (valor_total_consolidado - tot_saidas_v - custos_rateados).quantize(Decimal("0.01"))

        payload["resumo_operacional"] = {
            "receita": formatar_decimal_pt_br(valor_total_consolidado),
            "saidas_quantidade": formatar_inteiro_pt_br(tot_saidas_q),
            "saidas_valor": formatar_decimal_pt_br(tot_saidas_v),
            "custos_fixos_mensais": formatar_decimal_pt_br(custos_mensais),
            "custos_fixos_rateados": formatar_decimal_pt_br(custos_rateados),
            "custos_fixos_percentual": pct_fmt,
            "saldo": formatar_decimal_pt_br(saldo),
            "dias_periodo": dias_periodo,
            "dias_base_custo_fixo": DIAS_BASE_CUSTO_FIXO,
        }

    return payload, None


_RF_SEP = " | "
_RF_SEP_OBS_VALOR = " — "
_FMT_DECIMAL_XLSX = "#,##0.00"


def _celula_int_xlsx(valor_fmt):
    n = parse_inteiro_pt_br(valor_fmt)
    return n if n is not None else None


def _celula_decimal_xlsx(valor_fmt):
    d = parse_decimal_pt_br(valor_fmt)
    return float(d) if d is not None else None


def _formatar_lancamento_expresso_export(item: dict) -> str:
    obs = (item.get("observacao") or "").strip()
    val = item.get("valor")
    val_s = str(val) if val not in (None, "") else ""
    if obs:
        return f"{obs}{_RF_SEP_OBS_VALOR}{val_s}"
    return val_s


def _juntar_lista_expresso_export(lista) -> str:
    if not lista:
        return ""
    partes = [_formatar_lancamento_expresso_export(x) for x in lista]
    return _RF_SEP.join(p for p in partes if p)


def gerar_xlsx_relatorio_fechamento(payload: dict) -> bytes:
    """Gera workbook .xlsx com colunas numéricas para quantidades e valores."""
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Fechamento"

    custo_op = bool(payload.get("custo_operacional"))
    periodo = payload.get("periodo_texto") or ""
    valor_total = payload.get("valor_total_consolidado") or ""
    resumo_op = payload.get("resumo_operacional") or {}

    if periodo:
        if custo_op and resumo_op:
            pct = resumo_op.get("custos_fixos_percentual")
            pct_txt = f"{pct}%" if pct is not None else "—"
            ws.append([
                f"Período: {periodo} — Receita: {resumo_op.get('receita') or valor_total} "
                f"— Saídas: {resumo_op.get('saidas_valor') or '0,00'} "
                f"— Custos fixos: {resumo_op.get('custos_fixos_rateados') or '0,00'} ({pct_txt}) "
                f"— Saldo: {resumo_op.get('saldo') or '0,00'}"
            ])
        else:
            ws.append([f"Período: {periodo} — {valor_total}"])
        ws["A1"].font = Font(bold=True)
        ws.append([])

    cabecalhos = [
        "Data",
        "Pedidos",
        "Ligeiro Qtd",
        "Ligeiro Valor",
        "Pesado Qtd",
        "Pesado Valor",
        "Reservados",
        "Excedentes",
        "Excedentes Valor",
        "Expresso (Obs. / Valor)",
    ]
    if custo_op:
        cabecalhos.extend(["Entradas", "Saídas Qtd", "Saídas Valor", "Saldo"])
    ws.append(cabecalhos)
    header_row = ws.max_row
    for cell in ws[header_row]:
        cell.font = Font(bold=True)

    # 4 ligeiro valor, 6 pesado valor, 9 excedentes valor (rodapé), 10 expresso valor (rodapé)
    colunas_decimais = {4, 6, 9, 10}
    if custo_op:
        colunas_decimais.update({11, 13, 14})  # entradas, saídas valor, saldo dia

    for linha in payload.get("linhas") or []:
        row_idx = ws.max_row + 1
        valores = [
            linha.get("data") or "",
            _celula_int_xlsx(linha.get("qtd_pedidos")),
            _celula_int_xlsx(linha.get("ligeiro_quantidade")),
            _celula_decimal_xlsx(linha.get("ligeiro_valor")),
            _celula_int_xlsx(linha.get("pesado_quantidade")),
            _celula_decimal_xlsx(linha.get("pesado_valor")),
            _celula_int_xlsx(linha.get("pedidos_reservados")),
            _celula_int_xlsx(linha.get("pedidos_excedentes")),
            None,
            _juntar_lista_expresso_export(linha.get("expresso")),
        ]
        if custo_op:
            valores.extend([
                _celula_decimal_xlsx(linha.get("entradas_valor")),
                _celula_int_xlsx(linha.get("saidas_quantidade")),
                _celula_decimal_xlsx(linha.get("saidas_valor")),
                _celula_decimal_xlsx(linha.get("saldo_dia")),
            ])
        ws.append(valores)
        for col in colunas_decimais:
            cell = ws.cell(row=row_idx, column=col)
            if isinstance(cell.value, (int, float)):
                cell.number_format = _FMT_DECIMAL_XLSX

    totais = payload.get("totais")
    if totais:
        row_idx = ws.max_row + 1
        valores = [
            "Totais",
            _celula_int_xlsx(totais.get("qtd_pedidos")),
            _celula_int_xlsx(totais.get("ligeiro_quantidade")),
            _celula_decimal_xlsx(totais.get("ligeiro_valor")),
            _celula_int_xlsx(totais.get("pesado_quantidade")),
            _celula_decimal_xlsx(totais.get("pesado_valor")),
            _celula_int_xlsx(totais.get("pedidos_reservados")),
            _celula_int_xlsx(totais.get("pedidos_excedentes")),
            _celula_decimal_xlsx(totais.get("pedidos_excedentes_valor")),
            _celula_decimal_xlsx(totais.get("expresso_valor")),
        ]
        if custo_op:
            valores.extend([
                _celula_decimal_xlsx(totais.get("entradas_valor")),
                _celula_int_xlsx(totais.get("saidas_quantidade")),
                _celula_decimal_xlsx(totais.get("saidas_valor")),
                _celula_decimal_xlsx(totais.get("saldo_dia")),
            ])
        ws.append(valores)
        for cell in ws[row_idx]:
            cell.font = Font(bold=True)
        for col in colunas_decimais:
            cell = ws.cell(row=row_idx, column=col)
            if isinstance(cell.value, (int, float)):
                cell.number_format = _FMT_DECIMAL_XLSX

    for col in ws.columns:
        max_len = 0
        letter = col[0].column_letter
        for cell in col:
            if cell.value is not None:
                max_len = max(max_len, len(str(cell.value)))
        ws.column_dimensions[letter].width = min(max(max_len + 2, 10), 48)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
