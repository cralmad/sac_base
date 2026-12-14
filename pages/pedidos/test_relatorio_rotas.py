"""Relatório de Rotas — montagem de grupos e exportação XLSX."""

import importlib.util
from datetime import date
from io import BytesIO

from django.test import TestCase
from django.utils import timezone

from pages.core.models import Pais
from pages.filial.models import Filial
from pages.pedidos.models import Incidencia, Pedido, TentativaEntrega
from pages.pedidos.services.relatorio_rotas import (
    gerar_xlsx_relatorio_rotas,
    montar_relatorio_rotas,
)


class RelatorioRotasServiceTests(TestCase):
    d0 = date(2026, 7, 24)

    @classmethod
    def setUpTestData(cls):
        cls.pais = Pais.objects.create(nome="PT-RR", sigla="PT", codigo_tel="+351")
        cls.filial = Filial.objects.create(
            codigo="RRCL",
            nome="FIL RR ROTAS",
            pais_atuacao=cls.pais,
            is_matriz=True,
        )

    def _pedido(self, id_vonzu: int, pedido_ref: str = "") -> Pedido:
        now = timezone.now()
        return Pedido.objects.create(
            filial=self.filial,
            id_vonzu=id_vonzu,
            pedido=pedido_ref or str(id_vonzu),
            tipo="ENTREGA",
            nome_dest="Dest Teste",
            criado=now,
            atualizacao=now,
        )

    def _tentativa(self, pedido: Pedido, carro: int = 1) -> TentativaEntrega:
        return TentativaEntrega.objects.create(
            pedido=pedido,
            data_tentativa=self.d0,
            carro=carro,
            periodo="MANHA",
            estado="created",
        )

    def test_montar_exige_filial(self):
        payload, err = montar_relatorio_rotas(None, {"data_tentativa": self.d0.isoformat()})
        self.assertIsNone(payload)
        self.assertIn("Filial ativa", err)

    def test_montar_exige_data(self):
        payload, err = montar_relatorio_rotas(self.filial, {})
        self.assertIsNone(payload)
        self.assertEqual(err, "A data é obrigatória.")

    def test_montar_agrupa_por_carro(self):
        p1 = self._pedido(91001, "REF-A")
        p2 = self._pedido(91002, "REF-B")
        self._tentativa(p1, carro=3)
        self._tentativa(p2, carro=3)
        payload, err = montar_relatorio_rotas(
            self.filial,
            {"data_tentativa": self.d0.isoformat(), "agrupamento": "carro"},
        )
        self.assertIsNone(err)
        self.assertEqual(payload["agrupamento"], "carro")
        self.assertEqual(len(payload["grupos"]), 1)
        self.assertEqual(payload["grupos"][0]["carro"], "3")
        self.assertEqual(payload["grupos"][0]["total"], 2)

    def test_gerar_xlsx_retorna_arquivo_zip(self):
        if importlib.util.find_spec("openpyxl") is None:
            self.skipTest("openpyxl não instalado")
        from openpyxl import load_workbook

        p = self._pedido(91003, "REF-X")
        self._tentativa(p, carro=7)
        payload, err = montar_relatorio_rotas(
            self.filial,
            {"data_tentativa": self.d0.isoformat()},
        )
        self.assertIsNone(err)
        data = gerar_xlsx_relatorio_rotas(payload)
        self.assertTrue(data.startswith(b"PK"))
        self.assertGreater(len(data), 100)

        wb = load_workbook(BytesIO(data))
        ws = wb.active
        # título + linha vazia + cabeçalho + 1 dado
        self.assertEqual(ws.cell(row=4, column=1).value, "Carro 7")
        self.assertEqual(ws.cell(row=4, column=3).value, "REF-X")

    def test_tem_incidencia_peso_pendente(self):
        p_pendente = self._pedido(91010, "REF-PESO")
        p_resolvido = self._pedido(91011, "REF-OK")
        p_outro_tipo = self._pedido(91012, "REF-OUTRO")
        self._tentativa(p_pendente, carro=1)
        self._tentativa(p_resolvido, carro=1)
        self._tentativa(p_outro_tipo, carro=1)

        Incidencia.objects.create(
            pedido=p_pendente,
            data=self.d0,
            origem="Cliente",
            tipo="Peso/Volume",
            resolvido=False,
        )
        Incidencia.objects.create(
            pedido=p_resolvido,
            data=self.d0,
            origem="Cliente",
            tipo="Peso/Volume",
            resolvido=True,
        )
        Incidencia.objects.create(
            pedido=p_outro_tipo,
            data=self.d0,
            origem="Cliente",
            tipo="Data/Horário",
            resolvido=False,
        )

        payload, err = montar_relatorio_rotas(
            self.filial,
            {"data_tentativa": self.d0.isoformat(), "agrupamento": "carro"},
        )
        self.assertIsNone(err)
        por_ref = {ln["pedido"]: ln for ln in payload["grupos"][0]["linhas"]}
        self.assertTrue(por_ref["REF-PESO"]["tem_incidencia_peso_pendente"])
        self.assertFalse(por_ref["REF-OK"]["tem_incidencia_peso_pendente"])
        self.assertFalse(por_ref["REF-OUTRO"]["tem_incidencia_peso_pendente"])

    def test_incidencia_com_motivo_bloqueante_nao_segue(self):
        p = self._pedido(91020, "REF-MOT")
        TentativaEntrega.objects.create(
            pedido=p,
            data_tentativa=self.d0,
            carro=1,
            periodo="MANHA",
            estado="Incidência",
            motivo_incidencia="Fora da zona",
        )
        payload, err = montar_relatorio_rotas(
            self.filial,
            {"data_tentativa": self.d0.isoformat(), "agrupamento": "carro"},
        )
        self.assertIsNone(err)
        linha = payload["grupos"][0]["linhas"][0]
        self.assertFalse(linha["segue_para_entrega"])
        self.assertTrue(linha["nao_segue_para_entrega"])

    def test_nao_rececionado_com_volume_conf_segue(self):
        p = self._pedido(91021, "REF-NR")
        p.volume_conf = 2
        p.save(update_fields=["volume_conf"])
        TentativaEntrega.objects.create(
            pedido=p,
            data_tentativa=self.d0,
            carro=1,
            periodo="MANHA",
            estado="Incidência",
            motivo_incidencia="Não rececionado pela transportadora",
        )
        payload, err = montar_relatorio_rotas(
            self.filial,
            {"data_tentativa": self.d0.isoformat(), "agrupamento": "carro"},
        )
        self.assertIsNone(err)
        linha = payload["grupos"][0]["linhas"][0]
        self.assertTrue(linha["segue_para_entrega"])
        self.assertFalse(linha["nao_segue_para_entrega"])

    def test_incidencia_resolvida_ignora_motivo_bloqueante(self):
        p = self._pedido(91022, "REF-RES")
        p.incidencia_resolvida = True
        p.save(update_fields=["incidencia_resolvida"])
        TentativaEntrega.objects.create(
            pedido=p,
            data_tentativa=self.d0,
            carro=1,
            periodo="MANHA",
            estado="Aceite",
            motivo_incidencia="Entrega recusada",
        )
        payload, err = montar_relatorio_rotas(
            self.filial,
            {"data_tentativa": self.d0.isoformat(), "agrupamento": "carro"},
        )
        self.assertIsNone(err)
        linha = payload["grupos"][0]["linhas"][0]
        self.assertTrue(linha["segue_para_entrega"])
        self.assertFalse(linha["nao_segue_para_entrega"])

    def test_apenas_entregas_volume_conf_mantem_recolhas(self):
        p_ok = self._pedido(91030, "REF-VOL-OK")
        p_ok.volume_conf = 1
        p_ok.volume = 3
        p_ok.save(update_fields=["volume_conf", "volume"])
        p_zero = self._pedido(91031, "REF-VOL-0")
        p_zero.volume_conf = 0
        p_zero.volume = 2
        p_zero.save(update_fields=["volume_conf", "volume"])
        p_rec = self._pedido(91032, "REF-REC")
        p_rec.tipo = "RECOLHA"
        p_rec.volume_conf = 0
        p_rec.save(update_fields=["tipo", "volume_conf"])
        self._tentativa(p_ok, carro=2)
        self._tentativa(p_zero, carro=2)
        self._tentativa(p_rec, carro=2)

        payload, err = montar_relatorio_rotas(
            self.filial,
            {
                "data_tentativa": self.d0.isoformat(),
                "agrupamento": "carro",
                "apenas_entregas_volume_conf": True,
            },
        )
        self.assertIsNone(err)
        refs = [ln["pedido"] for ln in payload["grupos"][0]["linhas"]]
        self.assertCountEqual(refs, ["REF-VOL-OK", "REF-REC"])
        self.assertEqual(payload["grupos"][0]["total"], 2)

    def test_ocultar_recolhas(self):
        p_ent = self._pedido(91040, "REF-ENT")
        p_rec = self._pedido(91041, "REF-REC-HIDE")
        p_rec.tipo = "RECOLHA"
        p_rec.save(update_fields=["tipo"])
        self._tentativa(p_ent, carro=4)
        self._tentativa(p_rec, carro=4)

        payload, err = montar_relatorio_rotas(
            self.filial,
            {
                "data_tentativa": self.d0.isoformat(),
                "agrupamento": "carro",
                "ocultar_recolhas": True,
            },
        )
        self.assertIsNone(err)
        refs = [ln["pedido"] for ln in payload["grupos"][0]["linhas"]]
        self.assertEqual(refs, ["REF-ENT"])

    def test_filtros_combinados_mantem_grupo_vazio(self):
        p_zero = self._pedido(91050, "REF-ZERO")
        p_zero.volume_conf = 0
        p_zero.save(update_fields=["volume_conf"])
        p_rec = self._pedido(91051, "REF-SO-REC")
        p_rec.tipo = "RECOLHA"
        p_rec.save(update_fields=["tipo"])
        self._tentativa(p_zero, carro=5)
        self._tentativa(p_rec, carro=5)

        payload, err = montar_relatorio_rotas(
            self.filial,
            {
                "data_tentativa": self.d0.isoformat(),
                "agrupamento": "carro",
                "apenas_entregas_volume_conf": True,
                "ocultar_recolhas": True,
            },
        )
        self.assertIsNone(err)
        self.assertEqual(len(payload["grupos"]), 1)
        self.assertEqual(payload["grupos"][0]["carro"], "5")
        self.assertEqual(payload["grupos"][0]["total"], 0)
        self.assertEqual(payload["grupos"][0]["linhas"], [])

    def test_apenas_entregas_aceita_volume_parcial(self):
        p = self._pedido(91060, "REF-PARCIAL")
        p.volume_conf = 2
        p.volume = 3
        p.save(update_fields=["volume_conf", "volume"])
        self._tentativa(p, carro=6)
        payload, err = montar_relatorio_rotas(
            self.filial,
            {
                "data_tentativa": self.d0.isoformat(),
                "apenas_entregas_volume_conf": True,
            },
        )
        self.assertIsNone(err)
        self.assertEqual(payload["grupos"][0]["linhas"][0]["volumes"], "2/3")

    def test_xlsx_inclui_grupo_vazio_apos_filtros(self):
        if importlib.util.find_spec("openpyxl") is None:
            self.skipTest("openpyxl não instalado")
        from openpyxl import load_workbook

        p_zero = self._pedido(91070, "REF-XLSX-0")
        p_zero.volume_conf = 0
        p_zero.save(update_fields=["volume_conf"])
        self._tentativa(p_zero, carro=8)
        payload, err = montar_relatorio_rotas(
            self.filial,
            {
                "data_tentativa": self.d0.isoformat(),
                "apenas_entregas_volume_conf": True,
                "ocultar_recolhas": True,
            },
        )
        self.assertIsNone(err)
        self.assertEqual(payload["grupos"][0]["total"], 0)

        wb = load_workbook(BytesIO(gerar_xlsx_relatorio_rotas(payload)))
        ws = wb.active
        self.assertEqual(ws.cell(row=4, column=1).value, "Carro 8")
        self.assertEqual(ws.cell(row=4, column=3).value, "(sem pedidos)")
