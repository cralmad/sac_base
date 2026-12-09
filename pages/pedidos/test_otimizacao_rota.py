from unittest.mock import patch

from django.test import SimpleTestCase

from pages.pedidos.services.otimizacao_rota import (
    MAX_PARADAS_OTIMIZACAO,
    calcular_rota_otimizada,
    otimizar_ordem_menor_distancia,
)


class OtimizacaoRotaMenorDistanciaTests(SimpleTestCase):
    def test_com_deposito_ordena_ao_longo_da_linha(self):
        deposito = {"lat": 0.0, "lng": 0.0}
        paradas = [
            {"lat": 0.0, "lng": 3.0, "mov_id": 30},
            {"lat": 0.0, "lng": 1.0, "mov_id": 10},
            {"lat": 0.0, "lng": 2.0, "mov_id": 20},
        ]
        ordem = otimizar_ordem_menor_distancia(paradas, deposito=deposito)
        self.assertEqual([p["mov_id"] for p in ordem], [10, 20, 30])

    def test_sem_deposito_escolhe_caminho_curto(self):
        paradas = [
            {"lat": 0.0, "lng": 0.0, "mov_id": 1},
            {"lat": 0.0, "lng": 10.0, "mov_id": 2},
            {"lat": 0.0, "lng": 1.0, "mov_id": 3},
        ]
        ordem = otimizar_ordem_menor_distancia(paradas, deposito=None)
        ids = [p["mov_id"] for p in ordem]
        self.assertIn(ids, ([1, 3, 2], [2, 3, 1]))

    def test_nao_segrega_por_periodo(self):
        deposito = {"lat": 0.0, "lng": 0.0}
        paradas = [
            {"lat": 0.0, "lng": 2.0, "mov_id": 2, "periodo": "TARDE"},
            {"lat": 0.0, "lng": 1.0, "mov_id": 1, "periodo": "MANHA"},
        ]
        ordem = otimizar_ordem_menor_distancia(paradas, deposito=deposito)
        self.assertEqual([p["mov_id"] for p in ordem], [1, 2])

    def test_calcular_rota_otimizada_valida_limite(self):
        paradas = [{"lat": 0.0, "lng": float(i), "mov_id": i} for i in range(MAX_PARADAS_OTIMIZACAO + 1)]
        with self.assertRaises(ValueError):
            calcular_rota_otimizada(paradas, deposito_raw={"lat": 0.0, "lng": -1.0})

    def test_calcular_rota_otimizada_exige_dois_waypoints(self):
        with self.assertRaises(ValueError):
            calcular_rota_otimizada(
                [{"lat": 1.0, "lng": 1.0, "mov_id": 1}],
                deposito_raw=None,
            )

    def test_exige_mov_id(self):
        with self.assertRaises(ValueError):
            calcular_rota_otimizada(
                [{"lat": 1.0, "lng": 1.0}, {"lat": 2.0, "lng": 2.0}],
                deposito_raw=None,
            )

    def test_rejeita_mov_id_duplicado(self):
        with self.assertRaises(ValueError):
            calcular_rota_otimizada(
                [
                    {"lat": 1.0, "lng": 1.0, "mov_id": 1},
                    {"lat": 2.0, "lng": 2.0, "mov_id": 1},
                ],
                deposito_raw=None,
            )

    @patch("pages.pedidos.services.otimizacao_rota._tentar_osrm_trip", return_value=None)
    @patch("pages.pedidos.services.otimizacao_rota.calcular_rota_osrm")
    def test_fallback_haversine_quando_trip_falha(self, mock_route, mock_trip):
        mock_route.return_value = {
            "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 0], [2, 0], [3, 0]]},
            "distancia_metros": 1000.0,
            "duracao_segundos": 120.0,
            "fallback": False,
        }
        resultado = calcular_rota_otimizada(
            [
                {"lat": 0.0, "lng": 3.0, "mov_id": 30},
                {"lat": 0.0, "lng": 1.0, "mov_id": 10},
                {"lat": 0.0, "lng": 2.0, "mov_id": 20},
            ],
            deposito_raw={"lat": 0.0, "lng": 0.0},
        )
        self.assertEqual(resultado["ordem_mov_ids"], [10, 20, 30])
        self.assertTrue(resultado["otimizacao_aproximada"])
        mock_route.assert_called_once()

    @patch("pages.pedidos.services.otimizacao_rota._tentar_osrm_trip")
    def test_usa_ordem_do_osrm_trip(self, mock_trip):
        mock_trip.return_value = {
            "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 0], [2, 0]]},
            "distancia_metros": 500.0,
            "duracao_segundos": 60.0,
            "ordem_indices": [0, 2, 1],  # depósito + parada idx1 + parada idx0
            "fallback": False,
        }
        resultado = calcular_rota_otimizada(
            [
                {"lat": 0.0, "lng": 2.0, "mov_id": 20},
                {"lat": 0.0, "lng": 1.0, "mov_id": 10},
            ],
            deposito_raw={"lat": 0.0, "lng": 0.0},
        )
        self.assertEqual(resultado["ordem_mov_ids"], [10, 20])
        self.assertFalse(resultado["otimizacao_aproximada"])
        self.assertEqual(resultado["distancia_metros"], 500.0)
