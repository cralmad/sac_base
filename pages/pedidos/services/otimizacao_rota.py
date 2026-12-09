"""Otimização de ordem de paradas por menor distância (rota aberta).

Prioridade:
1) OSRM Trip (distância rodoviária) com origem fixa no depósito, se existir;
2) fallback Haversine nearest-neighbor + 2-opt, depois OSRM Route para a geometria.

Não segrega MANHÃ/TARDE. Não persiste ordem — só devolve `ordem_mov_ids` para a UI.
"""
from __future__ import annotations

import logging
import math

import requests as http_requests

from pages.pedidos.services.mapa_service import NOMINATIM_HEADERS, calcular_rota_osrm

logger = logging.getLogger(__name__)

OSRM_TRIP_URL = "https://router.project-osrm.org/trip/v1/driving"
MAX_PARADAS_OTIMIZACAO = 80


def _haversine_metros(lat1, lng1, lat2, lng2):
    raio_terra = 6_371_000
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return raio_terra * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _coord(p):
    return float(p["lat"]), float(p["lng"])


def _dist_pts(a, b):
    lat1, lng1 = _coord(a)
    lat2, lng2 = _coord(b)
    return _haversine_metros(lat1, lng1, lat2, lng2)


def _comprimento_rota(paradas, origem=None):
    if not paradas:
        return 0.0
    total = 0.0
    atual = origem
    for p in paradas:
        if atual is not None:
            total += _dist_pts(atual, p)
        atual = p
    return total


def _nearest_neighbor(paradas, origem):
    """Tour aberto a partir de origem fixa → vizinho mais próximo."""
    if len(paradas) <= 1:
        return list(paradas)

    restantes = list(range(len(paradas)))
    ordem = []
    atual = origem
    while restantes:
        melhor = min(restantes, key=lambda i: (_dist_pts(atual, paradas[i]), i))
        restantes.remove(melhor)
        ordem.append(melhor)
        atual = paradas[melhor]
    return [paradas[i] for i in ordem]


def _two_opt(paradas, origem=None):
    """Melhoria 2-opt sobre a sequência (origem fixa, sem retorno)."""
    n = len(paradas)
    if n < 3:
        return list(paradas)

    melhor = list(paradas)
    melhor_custo = _comprimento_rota(melhor, origem)
    melhorou = True
    while melhorou:
        melhorou = False
        for i in range(n - 1):
            for j in range(i + 1, n):
                candidato = melhor[:i] + list(reversed(melhor[i : j + 1])) + melhor[j + 1 :]
                custo = _comprimento_rota(candidato, origem)
                if custo + 1e-6 < melhor_custo:
                    melhor = candidato
                    melhor_custo = custo
                    melhorou = True
                    break
            if melhorou:
                break
    return melhor


def _melhor_arranque_sem_deposito(paradas):
    """Sem origem fixa: NN a partir de cada parada + 2-opt; escolhe o menor comprimento."""
    if len(paradas) <= 2:
        return list(paradas)

    melhor = None
    melhor_custo = float("inf")
    for i, start in enumerate(paradas):
        restantes = [p for j, p in enumerate(paradas) if j != i]
        tour = [start] + _nearest_neighbor(restantes, origem=start)
        tour = _two_opt(tour, origem=None)
        custo = _comprimento_rota(tour, origem=None)
        if custo < melhor_custo:
            melhor = tour
            melhor_custo = custo
    return melhor or list(paradas)


def otimizar_ordem_menor_distancia(paradas, deposito=None):
    """
    Reordena paradas para minimizar distância Haversine (rota aberta).

    Usado como fallback quando o OSRM Trip não está disponível.
    """
    if not paradas:
        return []
    if len(paradas) == 1:
        return list(paradas)

    if deposito is not None:
        ordem = _nearest_neighbor(paradas, origem=deposito)
        return _two_opt(ordem, origem=deposito)
    return _melhor_arranque_sem_deposito(paradas)


def _normalizar_ponto_parada(raw, idx):
    if not isinstance(raw, dict):
        raise ValueError(f"Ponto inválido na posição {idx}.")
    try:
        lat = float(raw["lat"])
        lng = float(raw["lng"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Ponto inválido na posição {idx}.") from exc
    if not (-90 <= lat <= 90) or not (-180 <= lng <= 180):
        raise ValueError(f"Coordenadas fora da faixa válida na posição {idx}.")
    if "mov_id" not in raw or raw["mov_id"] in (None, ""):
        raise ValueError(f"mov_id obrigatório na posição {idx}.")
    try:
        mov_id = int(raw["mov_id"])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"mov_id inválido na posição {idx}.") from exc
    return {"lat": lat, "lng": lng, "mov_id": mov_id}


def _normalizar_deposito(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("Depósito inválido.")
    try:
        lat = float(raw["lat"])
        lng = float(raw["lng"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Depósito inválido.") from exc
    if not (-90 <= lat <= 90) or not (-180 <= lng <= 180):
        raise ValueError("Coordenadas do depósito fora da faixa válida.")
    return {"lat": lat, "lng": lng}


def _coords_str(pontos):
    return ";".join(f"{float(p['lng'])},{float(p['lat'])}" for p in pontos)


def _tentar_osrm_trip(pontos, *, origem_fixa):
    """
    OSRM Trip: reordena waypoints por distância/tempo rodoviário.

    pontos: lista na ordem de entrada (depósito primeiro se origem_fixa).
    Retorna dict com geometry, métricas e ordem_indices (índices na entrada),
    ou None se falhar.
    """
    if len(pontos) < 2:
        return None
    params = {
        "overview": "full",
        "geometries": "geojson",
        "roundtrip": "false",
        "source": "first" if origem_fixa else "any",
        "destination": "any",
    }
    try:
        resp = http_requests.get(
            f"{OSRM_TRIP_URL}/{_coords_str(pontos)}",
            params=params,
            headers=NOMINATIM_HEADERS,
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
    except (http_requests.RequestException, ValueError) as exc:
        logger.warning("OSRM trip falhou: %s", exc)
        return None

    trips = data.get("trips") if isinstance(data, dict) else None
    waypoints = data.get("waypoints") if isinstance(data, dict) else None
    if not trips or not waypoints or len(waypoints) != len(pontos):
        logger.warning("OSRM trip resposta incompleta.")
        return None

    try:
        trip = trips[0]
        ordem_indices = sorted(
            range(len(waypoints)),
            key=lambda i: int(waypoints[i]["waypoint_index"]),
        )
        if origem_fixa and ordem_indices and ordem_indices[0] != 0:
            # source=first deveria fixar o depósito; se não, rejeita e usa fallback.
            logger.warning("OSRM trip não respeitou origem fixa.")
            return None
        return {
            "geometry": trip["geometry"],
            "distancia_metros": float(trip["distance"]),
            "duracao_segundos": float(trip["duration"]),
            "ordem_indices": ordem_indices,
            "fallback": False,
        }
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        logger.warning("OSRM trip parsing falhou: %s", exc)
        return None


def calcular_rota_otimizada(paradas_raw, deposito_raw=None):
    """
    Otimiza ordem por menor distância e devolve geometria + ordem_mov_ids.

    Retorna também `otimizacao_aproximada=True` quando a ordem veio do fallback Haversine.
    """
    if not isinstance(paradas_raw, list):
        raise ValueError("Lista de paradas inválida.")
    if len(paradas_raw) > MAX_PARADAS_OTIMIZACAO:
        raise ValueError(f"Máximo de {MAX_PARADAS_OTIMIZACAO} paradas por otimização.")

    paradas = [_normalizar_ponto_parada(p, i) for i, p in enumerate(paradas_raw)]
    deposito = _normalizar_deposito(deposito_raw)

    if not paradas:
        raise ValueError("Sem paradas para otimizar.")

    mov_ids = [p["mov_id"] for p in paradas]
    if len(mov_ids) != len(set(mov_ids)):
        raise ValueError("mov_id duplicado nas paradas.")

    # Uma só parada: não há ordem a otimizar — só traça depósito→parada (ou erro).
    if len(paradas) == 1:
        waypoints = []
        if deposito is not None:
            waypoints.append({"lat": deposito["lat"], "lng": deposito["lng"]})
        waypoints.append({"lat": paradas[0]["lat"], "lng": paradas[0]["lng"]})
        if len(waypoints) < 2:
            raise ValueError("Mínimo 2 pontos para traçar rota (depósito + parada, ou 2 paradas).")
        resultado = calcular_rota_osrm(waypoints)
        resultado["ordem_mov_ids"] = [paradas[0]["mov_id"]]
        resultado["otimizacao_aproximada"] = False
        return resultado

    pontos_entrada = []
    offset_paradas = 0
    if deposito is not None:
        pontos_entrada.append({"lat": deposito["lat"], "lng": deposito["lng"]})
        offset_paradas = 1
    pontos_entrada.extend({"lat": p["lat"], "lng": p["lng"]} for p in paradas)

    trip = _tentar_osrm_trip(pontos_entrada, origem_fixa=deposito is not None)
    if trip is not None:
        ordem_idx = trip["ordem_indices"]
        ordem_paradas_idx = [i - offset_paradas for i in ordem_idx if i >= offset_paradas]
        if len(ordem_paradas_idx) != len(paradas):
            trip = None
        else:
            return {
                "geometry": trip["geometry"],
                "distancia_metros": trip["distancia_metros"],
                "duracao_segundos": trip["duracao_segundos"],
                "fallback": False,
                "ordem_mov_ids": [paradas[i]["mov_id"] for i in ordem_paradas_idx],
                "otimizacao_aproximada": False,
            }

    # Fallback: Haversine NN+2-opt + Route
    ordenadas = otimizar_ordem_menor_distancia(paradas, deposito=deposito)
    ordem_mov_ids = [p["mov_id"] for p in ordenadas]
    waypoints = []
    if deposito is not None:
        waypoints.append({"lat": deposito["lat"], "lng": deposito["lng"]})
    waypoints.extend({"lat": p["lat"], "lng": p["lng"]} for p in ordenadas)

    resultado = calcular_rota_osrm(waypoints)
    resultado["ordem_mov_ids"] = ordem_mov_ids
    resultado["otimizacao_aproximada"] = True
    return resultado
