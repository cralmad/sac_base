"""Relatório de Fechamento — agregação, exceções, RF ENTRADA/SAÍDA e custo operacional."""

import importlib.util
from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from pages.core.models import Pais
from pages.filial.models import Filial, FilialConfig
from pages.financeiro.models import (
    PlanoContas,
    RegistroFinanceiro,
    RegistroFinanceiroStatus,
    RegistroFinanceiroTipo,
)
from pages.logistica_config.models import (
    ConfiguracaoLogistica,
    DataExcecaoConfigLogistica,
    PeriodoExcecaoConfigLogistica,
)
from pages.pedidos.models import Pedido, TentativaEntrega
from pages.pedidos.services.relatorio_fechamento import (
    formatar_decimal_pt_br,
    gerar_xlsx_relatorio_fechamento,
    montar_relatorio_fechamento,
    parse_decimal_pt_br,
    parse_inteiro_pt_br,
    validar_periodo,
)


class RelatorioFechamentoFormatacaoTests(TestCase):
    def test_parse_inteiro_pt_br(self):
        self.assertEqual(parse_inteiro_pt_br("11.111"), 11111)
        self.assertEqual(parse_inteiro_pt_br("3"), 3)
        self.assertIsNone(parse_inteiro_pt_br(""))

    def test_parse_decimal_pt_br(self):
        self.assertEqual(parse_decimal_pt_br("11.111,11"), Decimal("11111.11"))
        self.assertEqual(parse_decimal_pt_br("6,00"), Decimal("6.00"))


class RelatorioFechamentoServiceTests(TestCase):
    d0 = date(2026, 6, 10)
    d1 = date(2026, 6, 11)

    @classmethod
    def setUpTestData(cls):
        cls.pais = Pais.objects.create(nome="PT-RF", sigla="PT", codigo_tel="+351")
        cls.filial = Filial.objects.create(
            codigo="RFCL",
            nome="FIL RF FECH",
            pais_atuacao=cls.pais,
            is_matriz=True,
        )
        cls.plano = PlanoContas.objects.filter(codigo="1.1.1.1").first()
        if not cls.plano:
            raise RuntimeError("PlanoContas seed 1.1.1.1 necessário para testes.")
        cls.plano_despesa = PlanoContas.objects.filter(codigo="2.1.1.1").first()
        if not cls.plano_despesa:
            raise RuntimeError("PlanoContas seed 2.1.1.1 necessário para testes.")

    def setUp(self):
        self.cfg = ConfiguracaoLogistica.objects.create(
            filial=self.filial,
            pedidos_pesado=2,
            pesado_reservado=3,
            valor_unitario_pesado=Decimal("10.00"),
            pedidos_ligeiro=5,
            ligeiro_reservado=1,
            valor_unitario_ligeiro=Decimal("4.00"),
            valor_excedente=Decimal("1.50"),
        )

    def _pedido(self, id_vonzu: int, expresso: bool = False) -> Pedido:
        now = timezone.now()
        return Pedido.objects.create(
            filial=self.filial,
            id_vonzu=id_vonzu,
            tipo="ENTREGA",
            criado=now,
            atualizacao=now,
            expresso=expresso,
        )

    def _tentativa(self, pedido: Pedido, dt: date) -> TentativaEntrega:
        return TentativaEntrega.objects.create(
            pedido=pedido,
            data_tentativa=dt,
            estado="created",
            periodo="MANHA",
        )

    def test_sem_config_retorna_erro(self):
        self.cfg.delete()
        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d1)
        self.assertIsNone(payload)
        self.assertIsNotNone(err)
        self.assertIn("configuração de logística", err.lower())

    def test_validar_periodo_maximo(self):
        self.assertIsNotNone(validar_periodo(self.d1, self.d0))
        self.assertIsNone(validar_periodo(date(2026, 1, 1), date(2026, 12, 31)))
        self.assertIsNone(validar_periodo(date(2026, 1, 1), date(2027, 1, 1)))
        self.assertIsNotNone(validar_periodo(date(2026, 1, 1), date(2027, 1, 2)))

    def test_formatar_decimal_milhares(self):
        self.assertEqual(formatar_decimal_pt_br(Decimal("11111.11")), "11.111,11")
        self.assertEqual(formatar_decimal_pt_br(Decimal("0")), "0,00")
        self.assertEqual(formatar_decimal_pt_br(Decimal("-5.5")), "-5,50")

    def test_agrega_distinct_e_ignora_expresso(self):
        p1 = self._pedido(50001, expresso=False)
        p2 = self._pedido(50002, expresso=False)
        self._pedido(50003, expresso=True)
        self._tentativa(p1, self.d0)
        self._tentativa(p2, self.d0)
        p_exp = Pedido.objects.get(id_vonzu=50003)
        self._tentativa(p_exp, self.d0)

        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        self.assertEqual(len(payload["linhas"]), 1)
        linha = payload["linhas"][0]
        self.assertEqual(linha["data"], "quarta-feira, 10/06/2026")
        self.assertEqual(linha["qtd_pedidos"], "2")
        self.assertEqual(linha["pedidos_excedentes"], "0")
        t = payload["totais"]
        self.assertEqual(t["qtd_pedidos"], "2")
        self.assertEqual(t["ligeiro_quantidade"], "1")
        self.assertEqual(t["ligeiro_valor"], "4,00")
        self.assertEqual(t["pesado_quantidade"], "3")
        self.assertEqual(t["pesado_valor"], "30,00")
        self.assertEqual(t["pedidos_reservados"], "11")
        self.assertEqual(t["pedidos_excedentes"], "0")
        self.assertEqual(t["pedidos_excedentes_valor"], "0,00")
        self.assertEqual(t["expresso_valor"], "0,00")
        self.assertEqual(payload["periodo_texto"], "10/06/2026 a 10/06/2026")
        self.assertEqual(payload["valor_total_consolidado"], "34,00")

    def test_excecao_substitui_reservados(self):
        DataExcecaoConfigLogistica.objects.create(
            configuracao=self.cfg,
            data=self.d0,
            pesado_reservado=9,
            ligeiro_reservado=7,
        )
        p = self._pedido(50010)
        self._tentativa(p, self.d0)

        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        linha = payload["linhas"][0]
        self.assertEqual(linha["ligeiro_quantidade"], "7")
        self.assertEqual(linha["pesado_quantidade"], "9")
        self.assertEqual(linha["ligeiro_valor"], "28,00")
        self.assertEqual(linha["pesado_valor"], "90,00")
        self.assertEqual(linha["pedidos_reservados"], "53")
        self.assertEqual(linha["pedidos_excedentes"], "0")
        t = payload["totais"]
        self.assertEqual(t["ligeiro_quantidade"], "7")
        self.assertEqual(t["pesado_quantidade"], "9")
        self.assertEqual(t["ligeiro_valor"], "28,00")
        self.assertEqual(t["pesado_valor"], "90,00")
        self.assertEqual(t["pedidos_reservados"], linha["pedidos_reservados"])
        self.assertEqual(t["pedidos_excedentes"], "0")
        self.assertEqual(t["pedidos_excedentes_valor"], "0,00")
        self.assertEqual(t["expresso_valor"], "0,00")
        self.assertEqual(payload["periodo_texto"], "10/06/2026 a 10/06/2026")
        self.assertEqual(payload["valor_total_consolidado"], "118,00")

    def test_periodo_excecao_substitui_reservados(self):
        PeriodoExcecaoConfigLogistica.objects.create(
            configuracao=self.cfg,
            data_inicio=self.d0,
            data_fim=self.d1,
            pesado_reservado=4,
            ligeiro_reservado=2,
        )
        p = self._pedido(50011)
        self._tentativa(p, self.d0)

        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        linha = payload["linhas"][0]
        self.assertEqual(linha["ligeiro_quantidade"], "2")
        self.assertEqual(linha["pesado_quantidade"], "4")

    def test_data_individual_tem_prioridade_sobre_periodo(self):
        PeriodoExcecaoConfigLogistica.objects.create(
            configuracao=self.cfg,
            data_inicio=self.d0,
            data_fim=self.d1,
            pesado_reservado=4,
            ligeiro_reservado=2,
        )
        DataExcecaoConfigLogistica.objects.create(
            configuracao=self.cfg,
            data=self.d0,
            pesado_reservado=9,
            ligeiro_reservado=7,
        )
        p = self._pedido(50012)
        self._tentativa(p, self.d0)

        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        linha = payload["linhas"][0]
        self.assertEqual(linha["ligeiro_quantidade"], "7")
        self.assertEqual(linha["pesado_quantidade"], "9")

    def test_periodo_excecao_aplica_em_data_dentro_do_intervalo_parcial(self):
        """Período mais largo que o relatório: aplica valores na data coberta."""
        PeriodoExcecaoConfigLogistica.objects.create(
            configuracao=self.cfg,
            data_inicio=date(2026, 6, 1),
            data_fim=date(2026, 6, 30),
            pesado_reservado=8,
            ligeiro_reservado=6,
        )
        p = self._pedido(50013)
        self._tentativa(p, self.d0)

        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        linha = payload["linhas"][0]
        self.assertEqual(linha["ligeiro_quantidade"], "6")
        self.assertEqual(linha["pesado_quantidade"], "8")

    def test_periodo_fora_do_relatorio_nao_aplica(self):
        """Período sem sobreposição com o relatório mantém valores padrão."""
        PeriodoExcecaoConfigLogistica.objects.create(
            configuracao=self.cfg,
            data_inicio=date(2026, 7, 1),
            data_fim=date(2026, 7, 31),
            pesado_reservado=8,
            ligeiro_reservado=6,
        )
        p = self._pedido(50014)
        self._tentativa(p, self.d0)

        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        linha = payload["linhas"][0]
        self.assertEqual(linha["ligeiro_quantidade"], "1")
        self.assertEqual(linha["pesado_quantidade"], "3")

    def test_expresso_rf_entrada_por_data(self):
        p = self._pedido(50020)
        self._tentativa(p, self.d0)
        RegistroFinanceiro.objects.create(
            filial=self.filial,
            tipo=RegistroFinanceiroTipo.ENTRADA,
            valor=Decimal("100.00"),
            valor_fat=Decimal("0"),
            valor_rest=Decimal("100.00"),
            data_emissao=self.d0,
            data_vencimento=self.d0,
            plano_contas=self.plano,
            observacao="Teste RF",
        )

        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        linha = payload["linhas"][0]
        self.assertEqual(len(linha["expresso"]), 1)
        self.assertEqual(linha["expresso"][0]["valor"], "100,00")
        self.assertEqual(linha["expresso"][0]["observacao"], "Teste RF")
        t = payload["totais"]
        self.assertEqual(t["expresso_valor"], "100,00")
        self.assertEqual(t["qtd_pedidos"], "1")
        self.assertEqual(t["ligeiro_valor"], "4,00")
        self.assertEqual(t["pesado_valor"], "30,00")
        self.assertEqual(t["pedidos_excedentes_valor"], "0,00")
        self.assertEqual(payload["periodo_texto"], "10/06/2026 a 10/06/2026")
        self.assertEqual(payload["valor_total_consolidado"], "134,00")

    def test_total_pedidos_excedentes_valor_multiplica_config(self):
        """Total excedente vezes ConfiguracaoLogistica.valor_excedente no rodape."""
        self.cfg.pedidos_ligeiro = 0
        self.cfg.pedidos_pesado = 0
        self.cfg.valor_excedente = Decimal("2.00")
        self.cfg.save()
        for i, vid in enumerate((61001, 61002, 61003), start=1):
            p = self._pedido(vid)
            self._tentativa(p, self.d0)
        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        t = payload["totais"]
        self.assertEqual(t["pedidos_excedentes"], "3")
        self.assertEqual(t["pedidos_excedentes_valor"], "6,00")
        self.assertEqual(payload["periodo_texto"], "10/06/2026 a 10/06/2026")
        self.assertEqual(payload["valor_total_consolidado"], "40,00")

    def test_gerar_xlsx_retorna_arquivo_zip(self):
        if importlib.util.find_spec("openpyxl") is None:
            self.skipTest("openpyxl não instalado")
        from io import BytesIO

        from openpyxl import load_workbook

        p = self._pedido(62001)
        self._tentativa(p, self.d0)
        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        data = gerar_xlsx_relatorio_fechamento(payload)
        self.assertTrue(data.startswith(b"PK"))
        self.assertGreater(len(data), 100)

        wb = load_workbook(BytesIO(data))
        ws = wb.active
        data_row = 4 if payload.get("periodo_texto") else 2
        self.assertIsInstance(ws.cell(row=data_row, column=2).value, int)
        self.assertIsInstance(ws.cell(row=data_row, column=3).value, int)
        val_ligeiro = ws.cell(row=data_row, column=4).value
        self.assertIsInstance(val_ligeiro, (int, float))

    def _rf(self, tipo, valor, dt, *, obs="", status=RegistroFinanceiroStatus.ABERTO, plano=None):
        return RegistroFinanceiro.objects.create(
            filial=self.filial,
            tipo=tipo,
            status=status,
            valor=valor,
            valor_fat=Decimal("0"),
            valor_rest=valor,
            data_emissao=dt,
            data_vencimento=dt,
            plano_contas=plano or (
                self.plano if tipo == RegistroFinanceiroTipo.ENTRADA else self.plano_despesa
            ),
            observacao=obs,
        )

    def test_ignora_rf_cancelado_entrada(self):
        p = self._pedido(63001)
        self._tentativa(p, self.d0)
        self._rf(RegistroFinanceiroTipo.ENTRADA, Decimal("50.00"), self.d0, obs="ok")
        self._rf(
            RegistroFinanceiroTipo.ENTRADA,
            Decimal("999.00"),
            self.d0,
            obs="cancelado",
            status=RegistroFinanceiroStatus.CANCELADO,
        )
        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        self.assertEqual(len(payload["linhas"][0]["expresso"]), 1)
        self.assertEqual(payload["totais"]["expresso_valor"], "50,00")
        self.assertEqual(payload["valor_total_consolidado"], "84,00")

    def test_dia_so_entrada_aparece_sem_tentativa(self):
        self._rf(RegistroFinanceiroTipo.ENTRADA, Decimal("25.00"), self.d0, obs="órfão")
        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        self.assertEqual(len(payload["linhas"]), 1)
        linha = payload["linhas"][0]
        self.assertEqual(linha["qtd_pedidos"], "0")
        self.assertEqual(linha["ligeiro_quantidade"], "0")
        self.assertEqual(linha["ligeiro_valor"], "0,00")
        self.assertEqual(linha["expresso"][0]["valor"], "25,00")
        self.assertEqual(payload["valor_total_consolidado"], "25,00")

    def test_dia_so_saida_nao_aparece_modo_padrao(self):
        self._rf(RegistroFinanceiroTipo.SAIDA, Decimal("10.00"), self.d0, obs="só saída")
        payload, err = montar_relatorio_fechamento(self.filial, self.d0, self.d0)
        self.assertIsNone(err)
        self.assertEqual(payload["linhas"], [])
        self.assertEqual(payload["valor_total_consolidado"], "0,00")
        self.assertFalse(payload["custo_operacional"])

    def test_custo_operacional_saidas_e_rateio_fixo(self):
        FilialConfig.objects.update_or_create(
            filial=self.filial,
            defaults={"custos_fixos_mensais": Decimal("6000.00")},
        )
        p = self._pedido(64001)
        self._tentativa(p, self.d0)
        self._rf(RegistroFinanceiroTipo.SAIDA, Decimal("100.00"), self.d0, obs="combustível")
        self._rf(RegistroFinanceiroTipo.SAIDA, Decimal("50.00"), self.d0, obs="pedágio")
        self._rf(
            RegistroFinanceiroTipo.SAIDA,
            Decimal("999.00"),
            self.d0,
            obs="cancelada",
            status=RegistroFinanceiroStatus.CANCELADO,
        )
        # Dia só com SAÍDA (sem tentativa): deve entrar no modo operacional.
        self._rf(RegistroFinanceiroTipo.SAIDA, Decimal("20.00"), self.d1, obs="só saída")

        payload, err = montar_relatorio_fechamento(
            self.filial, self.d0, self.d1, custo_operacional=True
        )
        self.assertIsNone(err)
        self.assertTrue(payload["custo_operacional"])
        self.assertEqual(len(payload["linhas"]), 2)

        linha0 = payload["linhas"][0]
        # Entradas dia = ligeiro 4 + pesado 30 + exc 0 + expresso 0 = 34
        self.assertEqual(linha0["entradas_valor"], "34,00")
        self.assertEqual(linha0["saidas_quantidade"], "2")
        self.assertEqual(linha0["saidas_valor"], "150,00")
        self.assertEqual(linha0["saldo_dia"], "-116,00")  # 34 - 150
        linha1 = payload["linhas"][1]
        self.assertEqual(linha1["qtd_pedidos"], "0")
        self.assertEqual(linha1["entradas_valor"], "0,00")
        self.assertEqual(linha1["saidas_quantidade"], "1")
        self.assertEqual(linha1["saidas_valor"], "20,00")
        self.assertEqual(linha1["saldo_dia"], "-20,00")

        self.assertEqual(payload["totais"]["entradas_valor"], "34,00")
        self.assertEqual(payload["totais"]["saidas_quantidade"], "3")
        self.assertEqual(payload["totais"]["saidas_valor"], "170,00")
        self.assertEqual(payload["totais"]["saldo_dia"], "-136,00")  # 34 - 170 (sem custo fixo)
        # Receita: 1*4 + 3*10 = 34 (ligeiro+pesado do d0)
        self.assertEqual(payload["valor_total_consolidado"], "34,00")

        resumo = payload["resumo_operacional"]
        self.assertEqual(resumo["dias_periodo"], 2)
        # 6000 * 2 / 30 = 400
        self.assertEqual(resumo["custos_fixos_rateados"], "400,00")
        # 400 / 34 * 100 = 1176.4705... -> 1176,47
        self.assertEqual(resumo["custos_fixos_percentual"], "1.176,47")
        # saldo resumo = 34 - 170 - 400 = -536 (inclui custo fixo)
        self.assertEqual(resumo["saldo"], "-536,00")

    def test_xlsx_custo_operacional_inclui_colunas_saidas(self):
        if importlib.util.find_spec("openpyxl") is None:
            self.skipTest("openpyxl não instalado")
        from io import BytesIO

        from openpyxl import load_workbook

        FilialConfig.objects.update_or_create(
            filial=self.filial,
            defaults={"custos_fixos_mensais": Decimal("300.00")},
        )
        p = self._pedido(65001)
        self._tentativa(p, self.d0)
        self._rf(RegistroFinanceiroTipo.SAIDA, Decimal("15.50"), self.d0)

        payload, err = montar_relatorio_fechamento(
            self.filial, self.d0, self.d0, custo_operacional=True
        )
        self.assertIsNone(err)
        data = gerar_xlsx_relatorio_fechamento(payload)
        wb = load_workbook(BytesIO(data))
        ws = wb.active
        # linha 1 resumo, 2 vazia, 3 cabeçalho, 4 dados
        headers = [c.value for c in ws[3]]
        self.assertIn("Entradas", headers)
        self.assertIn("Saídas Qtd", headers)
        self.assertIn("Saídas Valor", headers)
        self.assertIn("Saldo", headers)
        data_row = 4
        # 11 entradas, 12 saídas qtd, 13 saídas valor, 14 saldo
        self.assertAlmostEqual(float(ws.cell(row=data_row, column=11).value), 34.0)
        self.assertEqual(ws.cell(row=data_row, column=12).value, 1)
        self.assertAlmostEqual(float(ws.cell(row=data_row, column=13).value), 15.5)
        self.assertAlmostEqual(float(ws.cell(row=data_row, column=14).value), 18.5)
        foot = ws.max_row
        self.assertIsInstance(ws.cell(row=foot, column=10).value, (int, float))
        self.assertAlmostEqual(float(ws.cell(row=foot, column=11).value), 34.0)
        self.assertAlmostEqual(float(ws.cell(row=foot, column=13).value), 15.5)
        self.assertAlmostEqual(float(ws.cell(row=foot, column=14).value), 18.5)

    def test_entradas_inclui_excedente_e_expresso(self):
        """Entradas do dia = ligeiro + pesado + excedentes + expresso."""
        FilialConfig.objects.update_or_create(
            filial=self.filial,
            defaults={"custos_fixos_mensais": Decimal("0")},
        )
        # Reservados padrão: 5*1 + 2*3 = 11; 12 pedidos => 1 excedente * 1,50
        self.cfg.valor_excedente = Decimal("1.50")
        self.cfg.save()
        for i in range(12):
            p = self._pedido(66000 + i)
            self._tentativa(p, self.d0)
        self._rf(RegistroFinanceiroTipo.ENTRADA, Decimal("10.00"), self.d0, obs="expresso")
        self._rf(RegistroFinanceiroTipo.SAIDA, Decimal("5.00"), self.d0)

        payload, err = montar_relatorio_fechamento(
            self.filial, self.d0, self.d0, custo_operacional=True
        )
        self.assertIsNone(err)
        linha = payload["linhas"][0]
        # ligeiro 4 + pesado 30 + exc 1,50 + expresso 10 = 45,50
        self.assertEqual(linha["entradas_valor"], "45,50")
        self.assertEqual(linha["saldo_dia"], "40,50")
        self.assertEqual(payload["totais"]["entradas_valor"], payload["valor_total_consolidado"])
        self.assertEqual(payload["totais"]["entradas_valor"], "45,50")
        self.assertEqual(payload["totais"]["saldo_dia"], "40,50")

    def test_percentual_custo_fixo_exemplo_usuario(self):
        """6000 / 60000 = 10%; 6000 / 70000 ≈ 8,57% (2 casas)."""
        FilialConfig.objects.update_or_create(
            filial=self.filial,
            defaults={"custos_fixos_mensais": Decimal("6000.00")},
        )
        # Força receita via ENTRADA órfã + zera unitários para isolar.
        self.cfg.ligeiro_reservado = 0
        self.cfg.pesado_reservado = 0
        self.cfg.valor_unitario_ligeiro = Decimal("0")
        self.cfg.valor_unitario_pesado = Decimal("0")
        self.cfg.valor_excedente = Decimal("0")
        self.cfg.save()

        self._rf(RegistroFinanceiroTipo.ENTRADA, Decimal("60000.00"), self.d0)
        # Período de 30 dias: rateio = 6000
        payload, err = montar_relatorio_fechamento(
            self.filial, date(2026, 6, 1), date(2026, 6, 30), custo_operacional=True
        )
        self.assertIsNone(err)
        self.assertEqual(payload["valor_total_consolidado"], "60.000,00")
        self.assertEqual(payload["resumo_operacional"]["custos_fixos_rateados"], "6.000,00")
        self.assertEqual(payload["resumo_operacional"]["custos_fixos_percentual"], "10,00")

        RegistroFinanceiro.objects.filter(filial=self.filial).delete()
        self._rf(RegistroFinanceiroTipo.ENTRADA, Decimal("70000.00"), self.d0)
        payload2, err2 = montar_relatorio_fechamento(
            self.filial, date(2026, 6, 1), date(2026, 6, 30), custo_operacional=True
        )
        self.assertIsNone(err2)
        self.assertEqual(payload2["resumo_operacional"]["custos_fixos_percentual"], "8,57")
