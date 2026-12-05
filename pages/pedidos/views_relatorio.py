import logging
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from itertools import groupby

from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Count, F
from django.http import JsonResponse, HttpResponse, FileResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_POST

logger = logging.getLogger(__name__)

from sac_base.sisvar_builders import build_error_payload, build_success_payload, build_sisvar_payload

from pages.pedidos.models import (
    TentativaEntrega,
    Pedido,
    Devolucao,
    ESTADO_DEFINITIONS,
    ESTADOS_ENTREGA_EFETIVAMENTE_CONCLUIDA,
    MOTIVO_CHOICES,
    estado_label,
    estado_segue_para_entrega,
    tentativa_segue_para_entrega,
    exclude_tentativas_com_data_posterior,
)
from pages.motorista.models import Motorista
from pages.pedidos.services.relatorio_rotas import (
    gerar_xlsx_relatorio_rotas,
    montar_relatorio_rotas,
)
from pages.pedidos.services.relatorio_rotas_zona import (
    gerar_xlsx_relatorio_rotas_zona,
    listar_zonas_choices_filial,
    montar_relatorio_rotas_zona,
)
from pages.pedidos.services.sms_relatorio import (
    complemento_verificacao_solicitacao,
    estado_verificacao_sms_dia,
    executar_envio_sms_relatorio_manual,
    montar_preview_sms_por_tipo,
    queryset_tentativas_envio_manual_por_ids,
)
from pages.pedidos.services.importador_csv import parse_csv_artigos_sem_persistir
from pages.pedidos.services.importador_xlsx import parse_xlsx_artigos_sem_persistir
from pages.pedidos.services.produto_critico import cadastrar_produto_critico, listar_codigos_produtos_criticos
from pages.pedidos.services.dashboard_avaliacao_respostas import (
    montar_sisvar_relatorio_avaliacao_dashboard_get,
    validar_e_montar_dashboard_avaliacao_respostas,
)
from pages.pedidos.services.relatorio_avaliacao_respostas import (
    montar_sisvar_relatorio_avaliacao_respostas_get,
    validar_e_montar_relatorio_avaliacao_respostas,
)
from pages.pedidos.services.relatorio_incidencias import (
    montar_sisvar_relatorio_incidencias_get,
    validar_e_montar_relatorio_incidencias,
)
from pages.pedidos.services.relatorio_fechamento import (
    gerar_xlsx_relatorio_fechamento,
    montar_relatorio_fechamento,
    validar_periodo,
)
from pages.pedidos.services.gmail_anexo_gerencial import obter_anexo_gmail_gerencial
from pages.pedidos.services.relatorio_gerencial import aplicar_filtro_peso
from sac_base.permissions_utils import build_action_permissions
from sac_base.smart_filter import apply_smart_number_filter, apply_smart_text_filter

PERMISSOES_RELATORIO = {
    "acessar": "pedidos.view_tentativaentrega",
    "editar": "pedidos.change_tentativaentrega",
    "editar_carro": "pedidos.change_carro_tentativaentrega",
}

@login_required
@permission_required(PERMISSOES_RELATORIO["acessar"], raise_exception=True)
@csrf_protect
@require_http_methods(["GET", "POST"])
def relatorio_conferencia_view(request):
    if request.method == "GET":
        request.sisvar_extra = build_sisvar_payload(
            permissions={"relatorio": build_action_permissions(request.user, PERMISSOES_RELATORIO)}
        )
        return render(request, "relatorio_conferencia.html")

    # POST: busca paginada para scroll infinito
    data = request.sisvar_front or {}
    filtros = data.get("filtros", {})
    data_tentativa = filtros.get("data_tentativa")

    referencia = filtros.get("referencia", "").strip()
    tipo = filtros.get("tipo", "").strip()
    conferido = filtros.get("conferido", "").strip().lower()
    pagina = max(1, int(data.get("pagina", 1)))
    page_size = max(1, min(int(data.get("page_size", 30)), 200))

    if not data_tentativa:
        return JsonResponse({"success": False, "mensagem": "A data de entrega é obrigatória."}, status=400)

    filial_ativa = getattr(request, "filial_ativa", None)

    qs = TentativaEntrega.objects.select_related("pedido", "motorista")
    try:
        dt = datetime.strptime(data_tentativa, "%Y-%m-%d").date()
        qs = qs.filter(data_tentativa=dt)
    except ValueError:
        return JsonResponse({"success": False, "mensagem": "Data inválida."}, status=400)
    if filial_ativa:
        qs = qs.filter(pedido__filial=filial_ativa)
    if referencia:
        qs = qs.filter(pedido__pedido__icontains=referencia)
    if tipo:
        qs = qs.filter(pedido__tipo=tipo)
    if conferido == "sim":
        qs = qs.filter(pedido__volume_conf=F("pedido__volume"))
    elif conferido == "nao":
        qs = qs.exclude(pedido__volume_conf=F("pedido__volume"))
    qs = qs.order_by("pedido__codpost_dest", "-data_tentativa", "-id")

    paginator = Paginator(qs, page_size)
    page = paginator.get_page(pagina)
    pedido_ids_pagina = {mov.pedido_id for mov in page.object_list}
    pedidos_com_devolucao = set()
    if pedido_ids_pagina:
        dq = Devolucao.objects.filter(pedido_id__in=pedido_ids_pagina)
        if filial_ativa:
            dq = dq.filter(pedido__filial=filial_ativa)
        pedidos_com_devolucao = set(dq.values_list("pedido_id", flat=True).distinct())

    registros = []
    for mov in page.object_list:
        pedido = mov.pedido
        registros.append({
            "id": mov.id,
            "pedido_id": pedido.id,
            "data_tentativa": mov.data_tentativa.isoformat(),
            "referencia": pedido.pedido or pedido.id_vonzu,
            "codpost_dest": pedido.codpost_dest or "",
            "cidade_dest": pedido.cidade_dest or "",
            "obs": pedido.obs or "",
            "volume": pedido.volume,
            "peso": str(pedido.peso) if pedido.peso is not None else "",
            "carro": mov.carro,
            "obs_rota": pedido.obs_rota or "",
            "volume_conf": pedido.volume_conf,
            "periodo": mov.periodo or "",
            "updated_at": mov.updated_at.isoformat(),
            "tem_devolucao": pedido.id in pedidos_com_devolucao,
        })
    return JsonResponse({
        "success": True,
        "registros": registros,
        "has_next": page.has_next(),
        "pagina": pagina,
    })


# ─── Relatório de impressão ───────────────────────────────────────────────────

def _build_qs_relatorio(filtros, filial=None):
    """Constrói e retorna o queryset com os filtros do relatório."""
    data_tentativa = filtros.get("data_tentativa")
    referencia = filtros.get("referencia", "").strip()
    tipo = filtros.get("tipo", "").strip()
    conferido = filtros.get("conferido", "").strip().lower()

    if not data_tentativa:
        return None, "A data de entrega é obrigatória."

    qs = TentativaEntrega.objects.select_related("pedido")
    try:
        dt = datetime.strptime(data_tentativa, "%Y-%m-%d").date()
        qs = qs.filter(data_tentativa=dt)
    except ValueError:
        return None, "Data inválida."

    if filial is not None:
        qs = qs.filter(pedido__filial=filial)

    if referencia:
        qs = qs.filter(pedido__pedido__icontains=referencia)
    if tipo:
        qs = qs.filter(pedido__tipo=tipo)
    if conferido == "sim":
        qs = qs.filter(pedido__volume_conf=F("pedido__volume"))
    elif conferido == "nao":
        qs = qs.exclude(pedido__volume_conf=F("pedido__volume"))

    # Ordem para agrupamento: carro → codpost_dest
    qs = qs.order_by("carro", "pedido__codpost_dest", "pedido__pedido")
    return qs, None


@require_POST
@csrf_protect
@login_required
@permission_required(PERMISSOES_RELATORIO["acessar"], raise_exception=True)
def relatorio_conferencia_imprimir_view(request):
    data = request.sisvar_front or {}
    filtros = data.get("filtros", {})

    filial = getattr(request, "filial_ativa", None)
    qs, erro = _build_qs_relatorio(filtros, filial=filial)
    if erro:
        return JsonResponse({"success": False, "mensagem": erro}, status=400)

    pedido_ids_rel = list(qs.values_list("pedido_id", flat=True).distinct())
    pedidos_com_devolucao = set()
    if pedido_ids_rel:
        dq = Devolucao.objects.filter(pedido_id__in=pedido_ids_rel)
        if filial:
            dq = dq.filter(pedido__filial=filial)
        pedidos_com_devolucao = set(dq.values_list("pedido_id", flat=True).distinct())

    # Monta grupos
    grupos = []
    for carro_val, items in groupby(qs, key=lambda m: m.carro):
        linhas = []
        data_tent = None
        for mov in items:
            pedido = mov.pedido
            if data_tent is None:
                data_tent = mov.data_tentativa.strftime("%d/%m/%Y")
            vol = pedido.volume
            vol_conf = pedido.volume_conf
            if vol is not None and vol == vol_conf:
                conferido = "SIM"
            else:
                conferido = f"NÃO ({vol_conf})"
            linhas.append({
                "pedido": pedido.pedido or str(pedido.id_vonzu),
                "tipo": pedido.tipo or "",
                "codpost_dest": pedido.codpost_dest or "",
                "cidade_dest": pedido.cidade_dest or "",
                "volume": str(vol) if vol is not None else "",
                "peso": str(pedido.peso) if pedido.peso is not None else "",
                "obs_rota": pedido.obs_rota or "",
                "conferido": conferido,
                "tem_devolucao": pedido.id in pedidos_com_devolucao,
            })
        grupos.append({
            "carro": str(carro_val) if carro_val is not None else "—",
            "data_tentativa": data_tent or "",
            "linhas": linhas,
        })

    return JsonResponse({"success": True, "grupos": grupos, "filtros": filtros})


# ─── Relatório de Rotas por Carro ─────────────────────────────────────────────

PERMISSOES_ROTAS = {
    "acessar": "pedidos.view_tentativaentrega",
}


@login_required
@permission_required(PERMISSOES_ROTAS["acessar"], raise_exception=True)
@csrf_protect
@require_http_methods(["GET", "POST"])
def relatorio_rotas_view(request):
    if request.method == "GET":
        filial_ativa = getattr(request, "filial_ativa", None)
        motoristas_choices = []
        if filial_ativa:
            motoristas_choices = [
                {"value": m.id, "label": m.nome}
                for m in Motorista.objects.filter(is_deleted=False, filial=filial_ativa).order_by("nome")
            ]
        request.sisvar_extra = build_sisvar_payload(
            permissions={"rotas": build_action_permissions(request.user, PERMISSOES_ROTAS)},
            options={"motoristas": motoristas_choices},
            datasets={"produtos_criticos_codigos": listar_codigos_produtos_criticos()},
        )
        return render(request, "relatorio_rotas.html")

    # POST: retorna grupos por carro ou motorista
    filtros = (request.sisvar_front or {}).get("filtros") or {}
    payload, err = montar_relatorio_rotas(getattr(request, "filial_ativa", None), filtros)
    if err:
        status = 403 if "Filial ativa" in err else 400
        return JsonResponse({"success": False, "mensagem": err}, status=status)
    return JsonResponse({
        "success": True,
        "grupos": payload["grupos"],
        "data_fmt": payload["data_fmt"],
        "agrupamento": payload["agrupamento"],
    })


@login_required
@permission_required(PERMISSOES_ROTAS["acessar"], raise_exception=True)
@csrf_protect
@require_POST
def relatorio_rotas_exportar_xlsx_view(request):
    filtros = (request.sisvar_front or {}).get("filtros") or {}
    payload, err = montar_relatorio_rotas(getattr(request, "filial_ativa", None), filtros)
    if err:
        status = 403 if "Filial ativa" in err else 400
        return JsonResponse({"success": False, "mensagem": err}, status=status)

    try:
        conteudo = gerar_xlsx_relatorio_rotas(payload)
    except ImportError:
        return JsonResponse(
            {"success": False, "mensagem": "Biblioteca Excel (openpyxl) não disponível no servidor."},
            status=500,
        )
    except (OSError, ValueError, TypeError):
        return JsonResponse(
            {"success": False, "mensagem": "Não foi possível gerar o arquivo Excel."},
            status=500,
        )

    data_iso = payload.get("data_iso") or "rotas"
    agrup = payload.get("agrupamento") or "carro"
    nome = f"rotas_por_{agrup}_{data_iso}.xlsx"
    response = HttpResponse(
        conteudo,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{nome}"'
    return response


@login_required
@permission_required(PERMISSOES_ROTAS["acessar"], raise_exception=True)
@csrf_protect
@require_POST
def relatorio_rotas_importar_artigos_view(request):
    arquivo = request.FILES.get("arquivo_csv") or request.FILES.get("arquivo")
    if not arquivo:
        return JsonResponse(
            {"success": False, "mensagem": "Arquivo CSV ou XLSX não enviado."},
            status=400,
        )

    nome_lower = arquivo.name.lower()
    if nome_lower.endswith(".csv"):
        resultado = parse_csv_artigos_sem_persistir(arquivo.read())
    elif nome_lower.endswith((".xlsx", ".xlsm")):
        resultado = parse_xlsx_artigos_sem_persistir(arquivo.read())
    else:
        return JsonResponse(
            {
                "success": False,
                "mensagem": "O arquivo deve ter extensão .csv, .xlsx ou .xlsm.",
            },
            status=400,
        )

    if not resultado["sucesso"]:
        return JsonResponse(
            {
                "success": False,
                "mensagens": {"erro": {"conteudo": resultado["erros"], "ignorar": False}},
            },
            status=422,
        )

    return JsonResponse({"success": True, "pedidos": resultado["pedidos"]})


@login_required
@permission_required(PERMISSOES_ROTAS["acessar"], raise_exception=True)
@csrf_protect
@require_POST
def relatorio_rotas_cadastrar_produto_critico_view(request):
    data = request.sisvar_front or {}
    codigo = str(data.get("codigo", "")).strip()
    descricao = str(data.get("descricao", "")).strip()

    obj, erro = cadastrar_produto_critico(codigo=codigo, descricao=descricao)
    if erro:
        return JsonResponse(build_error_payload(erro), status=400)
    return JsonResponse(build_success_payload(
        f"Produto {obj.codigo} cadastrado como crítico.",
        extra_payload={"produto_critico_id": obj.id, "produto_critico_codigo": obj.codigo},
    ))


# ─── Relatório de Rotas por Zona ─────────────────────────────────────────────

PERMISSOES_ROTAS_ZONA = {
    "acessar": "pedidos.view_tentativaentrega",
}


@login_required
@permission_required(PERMISSOES_ROTAS_ZONA["acessar"], raise_exception=True)
@csrf_protect
@require_http_methods(["GET", "POST"])
def relatorio_rotas_zona_view(request):
    if request.method == "GET":
        filial_ativa = getattr(request, "filial_ativa", None)
        request.sisvar_extra = build_sisvar_payload(
            permissions={"rotas_zona": build_action_permissions(request.user, PERMISSOES_ROTAS_ZONA)},
            options={"zonas": listar_zonas_choices_filial(filial_ativa)},
        )
        return render(request, "relatorio_rotas_zona.html")

    filtros = (request.sisvar_front or {}).get("filtros") or {}
    payload, err = montar_relatorio_rotas_zona(getattr(request, "filial_ativa", None), filtros)
    if err:
        status = 403 if "Filial ativa" in err else 400
        return JsonResponse({"success": False, "mensagem": err}, status=status)
    return JsonResponse({
        "success": True,
        "grupos": payload["grupos"],
        "periodo_texto": payload["periodo_texto"],
    })


@login_required
@permission_required(PERMISSOES_ROTAS_ZONA["acessar"], raise_exception=True)
@csrf_protect
@require_POST
def relatorio_rotas_zona_exportar_xlsx_view(request):
    filtros = (request.sisvar_front or {}).get("filtros") or {}
    payload, err = montar_relatorio_rotas_zona(getattr(request, "filial_ativa", None), filtros)
    if err:
        status = 403 if "Filial ativa" in err else 400
        return JsonResponse({"success": False, "mensagem": err}, status=status)

    try:
        conteudo = gerar_xlsx_relatorio_rotas_zona(payload)
    except ImportError:
        return JsonResponse(
            {"success": False, "mensagem": "Biblioteca Excel (openpyxl) não disponível no servidor."},
            status=500,
        )
    except (OSError, ValueError, TypeError):
        return JsonResponse(
            {"success": False, "mensagem": "Não foi possível gerar o arquivo Excel."},
            status=500,
        )

    ini = payload.get("data_ini_iso") or "ini"
    fim = payload.get("data_fim_iso") or "fim"
    nome = f"rotas_por_zona_{ini}_{fim}.xlsx"
    response = HttpResponse(
        conteudo,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{nome}"'
    return response


# ─── Relatório de Envio de SMS ────────────────────────────────────────────────

PERMISSOES_SMS = {
    "acessar": "pedidos.view_tentativaentrega",
    "enviar": "pedidos.send_sms_tentativaentrega",
}


@login_required
@permission_required(PERMISSOES_SMS["acessar"], raise_exception=True)
@csrf_protect
@require_http_methods(["GET", "POST"])
def relatorio_sms_view(request):
    if request.method == "GET":
        request.sisvar_extra = build_sisvar_payload(
            permissions={"sms": build_action_permissions(request.user, PERMISSOES_SMS)}
        )
        return render(request, "relatorio_sms.html")

    # POST: busca tentativas de entrega por data
    data = request.sisvar_front or {}
    filtros = data.get("filtros", {})
    data_tentativa = filtros.get("data_tentativa", "").strip()

    if not data_tentativa:
        return JsonResponse({"success": False, "mensagem": "A data é obrigatória."}, status=400)

    try:
        dt = datetime.strptime(data_tentativa, "%Y-%m-%d").date()
    except ValueError:
        return JsonResponse({"success": False, "mensagem": "Data inválida."}, status=400)

    filial_ativa = getattr(request, "filial_ativa", None)
    if not filial_ativa:
        return JsonResponse({"success": False, "mensagem": "Filial ativa não encontrada na sessão."}, status=403)

    qs = (
        TentativaEntrega.objects
        .select_related("pedido")
        .filter(data_tentativa=dt, pedido__filial=filial_ativa)
        .order_by("pedido__codpost_dest", "pedido__pedido")
    )

    movs = list(qs)
    pedido_ids = {m.pedido_id for m in movs}
    pedidos_com_tentativa_posterior = set()
    if pedido_ids:
        pedidos_com_tentativa_posterior = set(
            TentativaEntrega.objects
            .filter(pedido_id__in=pedido_ids, data_tentativa__gt=dt)
            .values_list("pedido_id", flat=True)
            .distinct()
        )

    registros = []
    for mov in movs:
        pedido = mov.pedido
        fones = [f for f in [pedido.fone_dest or "", pedido.fone_dest2 or ""] if f]
        segue_tentativa = tentativa_segue_para_entrega(mov)
        tem_posterior = pedido.id in pedidos_com_tentativa_posterior
        registros.append({
            "id": mov.id,
            "sms_enviado": mov.sms_enviado,
            "referencia": pedido.pedido or str(pedido.id_vonzu),
            "tipo": pedido.tipo or "",
            "fones": fones,
            "codpost_dest": pedido.codpost_dest or "",
            "volume": pedido.volume,
            "peso": str(pedido.peso) if pedido.peso is not None else "",
            "periodo": mov.periodo or "",
            "segue_para_entrega": segue_tentativa and not tem_posterior,
        })

    verificacao_envio_sms = estado_verificacao_sms_dia(filial_ativa, dt)
    return JsonResponse({
        "success": True,
        "registros": registros,
        "data_fmt": dt.strftime("%d/%m/%Y"),
        "verificacao_envio_sms": verificacao_envio_sms,
    })


@login_required
@permission_required(PERMISSOES_SMS["enviar"], raise_exception=True)
@csrf_protect
@require_POST
def relatorio_sms_enviar_view(request):
    data = request.sisvar_front or {}
    ids = data.get("ids", [])
    data_tentativa = data.get("data_tentativa", "").strip()

    if not ids:
        return JsonResponse({"success": False, "mensagem": "Nenhum registro selecionado."}, status=400)

    if not data_tentativa:
        return JsonResponse({"success": False, "mensagem": "Data não informada."}, status=400)

    try:
        dt = datetime.strptime(data_tentativa, "%Y-%m-%d").date()
    except ValueError:
        return JsonResponse({"success": False, "mensagem": "Data inválida."}, status=400)

    filial_ativa = getattr(request, "filial_ativa", None)
    if not filial_ativa:
        return JsonResponse({"success": False, "mensagem": "Filial ativa não encontrada na sessão."}, status=403)

    tentativas = list(queryset_tentativas_envio_manual_por_ids(filial_ativa, dt, ids))
    if not tentativas:
        return JsonResponse({"success": False, "mensagem": "Nenhum registro elegível encontrado."}, status=400)

    resultado = executar_envio_sms_relatorio_manual(filial_ativa, dt, tentativas)
    if not resultado.get("ok"):
        return JsonResponse(
            {"success": False, "mensagem": resultado.get("mensagem", "Erro ao enviar SMS.")},
            status=400,
        )

    verificacao_envio_sms = estado_verificacao_sms_dia(filial_ativa, dt)
    verificacao_envio_sms.update(complemento_verificacao_solicitacao(ids, tentativas))
    verificacao_envio_sms["enviados_nesta_operacao"] = resultado["enviados"]
    verificacao_envio_sms["erros_nesta_operacao"] = resultado["erros"]

    corpo = {k: v for k, v in resultado.items() if k != "ok"}
    return JsonResponse({"success": True, **corpo, "verificacao_envio_sms": verificacao_envio_sms})


@login_required
@permission_required(PERMISSOES_SMS["acessar"], raise_exception=True)
@csrf_protect
@require_POST
def relatorio_sms_preview_view(request):
    """Retorna um preview das mensagens MANHÃ/TARDE para a data informada."""
    data = request.sisvar_front or {}
    data_tentativa = data.get("data_tentativa", "").strip()

    if not data_tentativa:
        return JsonResponse({"success": False, "mensagem": "Data não informada."}, status=400)

    try:
        dt = datetime.strptime(data_tentativa, "%Y-%m-%d").date()
    except ValueError:
        return JsonResponse({"success": False, "mensagem": "Data inválida."}, status=400)

    filial = getattr(request, "filial_ativa", None)

    if not filial:
        return JsonResponse({"success": False, "mensagem": "Nenhuma filial ativa na sessão."}, status=400)

    resultado = montar_preview_sms_por_tipo(filial, dt)
    if not resultado.get("ok"):
        return JsonResponse(
            {"success": False, "mensagem": resultado.get("mensagem", "Erro ao montar prévia.")},
            status=400,
        )

    return JsonResponse(
        {
            "success": True,
            "previews_por_tipo": resultado.get("previews_por_tipo", {}),
            "mensagens_ausencia": resultado.get("mensagens_ausencia", []),
        }
    )


# ─── Relatório Gerencial de Pedidos ──────────────────────────────────────────

PERMISSOES_GERENCIAL = {
    "acessar": "pedidos.view_relatorio_gerencial",
    "editar": "pedidos.change_pedido",  # registrar devoluções (mesmo critério de pedido_dev_save_view)
    "download_gmail": "pedidos.download_anexo_gmail_gerencial",
}


@login_required
@permission_required(PERMISSOES_GERENCIAL["acessar"], raise_exception=True)
@csrf_protect
@require_http_methods(["GET", "POST"])
def relatorio_gerencial_view(request):
    if request.method == "GET":
        estados_choices = [
            {"value": v, "label": l}
            for v, l, *_ in ESTADO_DEFINITIONS
        ]
        motivos_choices = [{"value": v, "label": l} for v, l in MOTIVO_CHOICES]
        request.sisvar_extra = build_sisvar_payload(
            permissions={"gerencial": build_action_permissions(request.user, PERMISSOES_GERENCIAL)},
            options={"estados": estados_choices, "motivos_dev": motivos_choices},
        )
        return render(request, "relatorio_gerencial.html")

    # POST: aplica smart filters e retorna lista plana (sem agrupamento por carro)
    data = request.sisvar_front or {}
    filtros = data.get("filtros", {})

    data_inicial   = filtros.get("data_inicial", "").strip()
    data_final     = filtros.get("data_final", "").strip()
    id_vonzu_str   = filtros.get("id_vonzu", "").strip()
    referencia_str = filtros.get("referencia", "").strip()
    estados_lista  = filtros.get("estados", [])
    tipo_filtro    = filtros.get("tipo", "").strip().upper()
    armazem_filtro = filtros.get("armazem", "").strip().lower()
    conferencia_filtro = filtros.get("conferencia", "").strip().lower()
    peso_op = str(filtros.get("peso_op") or "").strip().lower()
    peso_valor_raw = filtros.get("peso_valor", "")
    if not isinstance(estados_lista, list):
        estados_lista = []

    if not data_inicial:
        return JsonResponse({"success": False, "mensagem": "A data inicial é obrigatória."}, status=400)
    if not data_final:
        return JsonResponse({"success": False, "mensagem": "A data final é obrigatória."}, status=400)

    try:
        dt_ini = datetime.strptime(data_inicial, "%Y-%m-%d").date()
        dt_fim = datetime.strptime(data_final, "%Y-%m-%d").date()
    except ValueError:
        return JsonResponse({"success": False, "mensagem": "Data inválida."}, status=400)

    if dt_ini > dt_fim:
        return JsonResponse({"success": False, "mensagem": "A data inicial não pode ser maior que a data final."}, status=400)

    if (dt_fim - dt_ini).days > 90:
        return JsonResponse({"success": False, "mensagem": "O período máximo é de 90 dias."}, status=400)

    filial_ativa = getattr(request, "filial_ativa", None)
    if not filial_ativa:
        return JsonResponse({"success": False, "mensagem": "Filial ativa não encontrada na sessão."}, status=403)

    qs = (
        Pedido.objects
        .filter(
            filial=filial_ativa,
            prev_entrega__range=(dt_ini, dt_fim),
        )
    )

    qs = apply_smart_number_filter(qs, "id_vonzu", id_vonzu_str)
    qs = apply_smart_text_filter(qs, "pedido", referencia_str)

    if estados_lista:
        qs = qs.filter(estado__in=estados_lista)

    if tipo_filtro in ("ENTREGA", "RECOLHA"):
        qs = qs.filter(tipo=tipo_filtro)

    if conferencia_filtro == "conferido":
        qs = qs.filter(volume_conf=F("volume"))
    elif conferencia_filtro == "divergente":
        qs = qs.exclude(volume_conf=F("volume"))

    qs, erro_peso = aplicar_filtro_peso(qs, peso_op, peso_valor_raw)
    if erro_peso:
        return JsonResponse({"success": False, "mensagem": erro_peso}, status=400)

    qs = qs.order_by("prev_entrega", "codpost_dest", "pedido", "id")

    pedidos = list(qs)
    pedido_ids = [p.id for p in pedidos]

    mov_counts = {}
    dev_counts = {}
    if pedido_ids:
        mov_counts = dict(
            TentativaEntrega.objects
            .filter(pedido__filial=filial_ativa, pedido_id__in=pedido_ids)
            .values("pedido_id")
            .annotate(cnt=Count("id"))
            .values_list("pedido_id", "cnt")
        )
        dev_counts = dict(
            Devolucao.objects
            .filter(pedido__filial=filial_ativa, pedido_id__in=pedido_ids)
            .values("pedido_id")
            .annotate(cnt=Count("id"))
            .values_list("pedido_id", "cnt")
        )

    linhas = []
    total_peso = Decimal("0")
    for p in pedidos:
        tipo_abrev = "R" if (p.tipo or "").upper() == "RECOLHA" else "E"
        peso_valor = p.peso if p.peso is not None else Decimal("0")
        peso_str = ""
        if p.peso is not None:
            try:
                peso_str = str(int(p.peso))
            except Exception:
                peso_str = str(p.peso)
        dev_count = dev_counts.get(p.id, 0)
        mov_count = mov_counts.get(p.id, 0)
        tipo_upper = (p.tipo or "").upper()
        estado_concluido = p.estado in ESTADOS_ENTREGA_EFETIVAMENTE_CONCLUIDA
        if tipo_upper == "ENTREGA":
            armazem = "SIM" if (not estado_concluido and (p.volume_conf or 0) > 0 and dev_count == 0) else ""
        elif tipo_upper == "RECOLHA":
            armazem = "SIM" if (estado_concluido and dev_count == 0) else ""
        else:
            armazem = ""
        incluir_linha = True
        if armazem_filtro == "sim" and armazem != "SIM":
            incluir_linha = False
        elif armazem_filtro == "nao" and armazem == "SIM":
            incluir_linha = False

        if not incluir_linha:
            continue

        linhas.append({
            "pedido_id":      p.id,
            "pedido":         p.pedido or str(p.id_vonzu),
            "id_vonzu":       p.id_vonzu,
            "tipo":           tipo_abrev,
            "data_tentativa": p.prev_entrega.strftime("%d/%m/%Y") if p.prev_entrega else "",
            "cidade_dest":    p.cidade_dest or "",
            "codpost_dest":   p.codpost_dest or "",
            "volumes":        f"{p.volume_conf or 0}/{p.volume or 0}",
            "peso":           peso_str,
            "estado":         estado_label(p.estado),
            "mov":            mov_count,
            "dev":            dev_count,
            "tem_devolucao":  dev_count > 0,
            "armazem":        armazem,
            "segue_para_entrega": estado_segue_para_entrega(
                p.estado,
                p.motivo_incidencia,
                volume_conf=p.volume_conf,
                incidencia_resolvida=bool(p.incidencia_resolvida),
            ),
        })
        total_peso += peso_valor

    data_fmt = dt_ini.strftime("%d/%m/%Y")
    if dt_ini != dt_fim:
        data_fmt = f"{dt_ini.strftime('%d/%m/%Y')} a {dt_fim.strftime('%d/%m/%Y')}"

    return JsonResponse({
        "success": True,
        "linhas": linhas,
        "data_fmt": data_fmt,
        "total_pedidos": len(linhas),
        "total_peso": format(total_peso, "f").rstrip("0").rstrip(".") or "0",
    })


@login_required
@permission_required(PERMISSOES_GERENCIAL["download_gmail"], raise_exception=True)
@csrf_protect
@require_POST
def relatorio_gerencial_anexo_gmail_view(request):
    filial_ativa = getattr(request, "filial_ativa", None)
    if not filial_ativa:
        return JsonResponse(
            {"success": False, "codigo": "sem_filial", "mensagem": "Filial ativa não encontrada na sessão."},
            status=403,
        )
    referencia = str((request.sisvar_front or {}).get("referencia") or "").strip()
    resultado = obter_anexo_gmail_gerencial(filial_ativa, referencia)
    if not resultado.ok:
        return JsonResponse(
            {"success": False, "codigo": resultado.codigo, "mensagem": resultado.mensagem},
            status=resultado.http_status,
        )
    return FileResponse(
        BytesIO(resultado.conteudo or b""),
        as_attachment=True,
        filename=resultado.filename,
        content_type=resultado.content_type or "application/octet-stream",
    )


# ─── Relatório de Devoluções ──────────────────────────────────────────────────

PERMISSOES_DEVOLUCAO = {
    "acessar": "pedidos.view_relatorio_devolucao",
    "editar":  "pedidos.change_pedido",
    "excluir": "pedidos.delete_pedido",
}


@login_required
@permission_required(PERMISSOES_DEVOLUCAO["acessar"], raise_exception=True)
@csrf_protect
@require_http_methods(["GET", "POST"])
def relatorio_devolucao_view(request):
    if request.method == "GET":
        motivos_choices = [{"value": v, "label": l} for v, l in MOTIVO_CHOICES]
        request.sisvar_extra = build_sisvar_payload(
            permissions={"devolucao": build_action_permissions(request.user, PERMISSOES_DEVOLUCAO)},
            options={"motivos_dev": motivos_choices},
        )
        return render(request, "relatorio_devolucao.html")

    # POST: aplica filtros e retorna lista de devoluções
    data = request.sisvar_front or {}
    filtros = data.get("filtros", {})

    data_inicial   = filtros.get("data_inicial", "").strip()
    data_final     = filtros.get("data_final", "").strip()
    referencia_str = filtros.get("referencia", "").strip()

    if not data_inicial:
        return JsonResponse({"success": False, "mensagem": "A data inicial é obrigatória."}, status=400)
    if not data_final:
        return JsonResponse({"success": False, "mensagem": "A data final é obrigatória."}, status=400)

    try:
        dt_ini = datetime.strptime(data_inicial, "%Y-%m-%d").date()
        dt_fim = datetime.strptime(data_final, "%Y-%m-%d").date()
    except ValueError:
        return JsonResponse({"success": False, "mensagem": "Data inválida."}, status=400)

    if dt_ini > dt_fim:
        return JsonResponse({"success": False, "mensagem": "A data inicial não pode ser maior que a data final."}, status=400)

    if (dt_fim - dt_ini).days > 365:
        return JsonResponse({"success": False, "mensagem": "O período máximo é de 365 dias."}, status=400)

    qs = (
        Devolucao.objects
        .select_related("pedido")
        .filter(data__range=(dt_ini, dt_fim))
    )

    qs = apply_smart_text_filter(qs, "pedido__pedido", referencia_str)

    qs = qs.order_by("-data", "pedido__pedido", "id")

    registros = []
    for dev in qs:
        p = dev.pedido
        fotos_publicas = [
            {"id": f["id"], "url": f["url"], "thumb_url": f.get("thumb_url", f["url"])}
            for f in (dev.fotos or [])
        ]
        registros.append({
            "id":         dev.id,
            "pedido_id":  p.id,
            "referencia": p.pedido or str(p.id_vonzu),
            "tipo":       p.tipo or "",
            "motivo":     dev.motivo or "",
            "palete":     dev.palete,
            "volume":     dev.volume,
            "data":       dev.data.strftime("%d/%m/%Y") if dev.data else "",
            "obs":        dev.obs or "",
            "driver":     dev.driver,
            "fotos":      fotos_publicas,
            "fotos_count": len(fotos_publicas),
        })

    data_fmt = dt_ini.strftime("%d/%m/%Y")
    if dt_ini != dt_fim:
        data_fmt = f"{dt_ini.strftime('%d/%m/%Y')} a {dt_fim.strftime('%d/%m/%Y')}"

    return JsonResponse({
        "success": True,
        "registros": registros,
        "data_fmt": data_fmt,
        "total": len(registros),
    })


@login_required
@permission_required(PERMISSOES_DEVOLUCAO["acessar"], raise_exception=True)
@csrf_protect
@require_POST
def relatorio_devolucao_gsheets_view(request):
    """Envia devoluções selecionadas para o Google Sheets e marca driver=True."""
    data = request.sisvar_front or {}
    ids = data.get("ids", [])

    if not ids or not isinstance(ids, list):
        return JsonResponse({"success": False, "mensagem": "Nenhum registro selecionado."}, status=400)

    filial = getattr(request, "filial_ativa", None)
    if not filial:
        return JsonResponse({"success": False, "mensagem": "Nenhuma filial ativa na sessão."}, status=400)

    try:
        cfg = filial.config
        spreadsheet_id = (cfg.gsheets_spreadsheet_id or "").strip()
        sheet_name = (cfg.gsheets_sheet_name or "").strip()
    except Exception:
        spreadsheet_id = ""
        sheet_name = ""

    if not spreadsheet_id or not sheet_name:
        return JsonResponse(
            {"success": False, "mensagem": "Google Sheets não configurado para esta filial. Acesse Cadastro → Filial → aba Configurações."},
            status=400,
        )

    devs = list(
        Devolucao.objects
        .select_related("pedido")
        .filter(id__in=ids)
    )

    if not devs:
        return JsonResponse({"success": False, "mensagem": "Nenhum registro encontrado."}, status=404)

    rows = []
    for dev in devs:
        p = dev.pedido
        rows.append([
            None,
            p.pedido or str(p.id_vonzu),
            p.tipo or "",
            dev.motivo or "",
            dev.palete if dev.palete is not None else "",
            dev.volume if dev.volume is not None else "",
            dev.data.strftime("%d/%m/%Y") if dev.data else "",
            dev.obs or "",
        ])

    try:
        from sac_base.gsheets_service import append_devolucao_rows
        append_devolucao_rows(spreadsheet_id, sheet_name, rows)
    except Exception as exc:
        msg = str(exc)
        if "not supported for this document" in msg:
            msg = (
                "O ficheiro indicado não é uma planilha nativa do Google Sheets. "
                "Crie uma nova planilha em sheets.google.com (não faça upload de um ficheiro Excel) "
                "e use o ID dessa nova planilha nas configurações da filial."
            )
        return JsonResponse({"success": False, "mensagem": msg}, status=500)

    ids_enviados = [dev.id for dev in devs]
    Devolucao.objects.filter(id__in=ids_enviados).update(driver=True)

    return JsonResponse({
        "success": True,
        "ids_enviados": ids_enviados,
        "mensagem": f"{len(ids_enviados)} devolução(ões) enviada(s) com sucesso.",
    })


# ─── Relatório de Fechamento (logística) ─────────────────────────────────────

PERMISSOES_FECHAMENTO = {
    "acessar": "pedidos.view_relatorio_fechamento",
}


def _bool_filtro(valor) -> bool:
    if isinstance(valor, bool):
        return valor
    if valor is None:
        return False
    s = str(valor).strip().lower()
    return s in ("1", "true", "sim", "on", "yes")


def _filtros_relatorio_fechamento_ou_erro(request):
    """Extrai datas/flags do POST; retorna (dt_ini, dt_fim, custo_op, None) ou (None, None, False, JsonResponse)."""
    data = request.sisvar_front or {}
    filtros = data.get("filtros", {})
    data_inicial = (filtros.get("data_inicial") or "").strip()
    data_final = (filtros.get("data_final") or "").strip()
    custo_operacional = _bool_filtro(filtros.get("custo_operacional"))

    if not data_inicial:
        return None, None, False, JsonResponse(
            {"success": False, "mensagem": "A data inicial é obrigatória."}, status=400,
        )
    if not data_final:
        return None, None, False, JsonResponse(
            {"success": False, "mensagem": "A data final é obrigatória."}, status=400,
        )

    try:
        dt_ini = datetime.strptime(data_inicial, "%Y-%m-%d").date()
        dt_fim = datetime.strptime(data_final, "%Y-%m-%d").date()
    except ValueError:
        return None, None, False, JsonResponse({"success": False, "mensagem": "Data inválida."}, status=400)

    err_periodo = validar_periodo(dt_ini, dt_fim)
    if err_periodo:
        return None, None, False, JsonResponse({"success": False, "mensagem": err_periodo}, status=400)

    filial_ativa = getattr(request, "filial_ativa", None)
    if not filial_ativa:
        return None, None, False, JsonResponse(
            {"success": False, "mensagem": "Filial ativa não encontrada na sessão."}, status=403,
        )

    return dt_ini, dt_fim, custo_operacional, None


@login_required
@permission_required(PERMISSOES_FECHAMENTO["acessar"], raise_exception=True)
@csrf_protect
@require_http_methods(["GET", "POST"])
def relatorio_fechamento_view(request):
    if request.method == "GET":
        request.sisvar_extra = build_sisvar_payload(
            permissions={"fechamento": build_action_permissions(request.user, PERMISSOES_FECHAMENTO)},
        )
        return render(request, "relatorio_fechamento.html")

    dt_ini, dt_fim, custo_op, err_resp = _filtros_relatorio_fechamento_ou_erro(request)
    if err_resp is not None:
        return err_resp

    filial_ativa = request.filial_ativa
    try:
        payload, err_msg = montar_relatorio_fechamento(
            filial_ativa, dt_ini, dt_fim, custo_operacional=custo_op
        )
    except Exception as exc:
        logger.error("relatorio_fechamento POST falhou: %s", exc, exc_info=True)
        if isinstance(exc, DatabaseError):
            return JsonResponse(
                {
                    "success": False,
                    "mensagem": (
                        "Erro de banco ao gerar o fechamento. "
                        "Verifique se as migrations foram aplicadas "
                        "(`python manage.py migrate`)."
                    ),
                },
                status=500,
            )
        return JsonResponse(
            {"success": False, "mensagem": "Erro interno ao gerar o relatório de fechamento."},
            status=500,
        )
    if err_msg:
        return JsonResponse({"success": False, "mensagem": err_msg}, status=400)

    return JsonResponse({"success": True, **payload})


@login_required
@permission_required(PERMISSOES_FECHAMENTO["acessar"], raise_exception=True)
@csrf_protect
@require_POST
def relatorio_fechamento_exportar_xlsx_view(request):
    dt_ini, dt_fim, custo_op, err_resp = _filtros_relatorio_fechamento_ou_erro(request)
    if err_resp is not None:
        return err_resp

    filial_ativa = request.filial_ativa
    try:
        payload, err_msg = montar_relatorio_fechamento(
            filial_ativa, dt_ini, dt_fim, custo_operacional=custo_op
        )
    except Exception as exc:
        logger.error("relatorio_fechamento exportar-xlsx falhou: %s", exc, exc_info=True)
        if isinstance(exc, DatabaseError):
            return JsonResponse(
                {
                    "success": False,
                    "mensagem": (
                        "Erro de banco ao exportar o fechamento. "
                        "Verifique se as migrations foram aplicadas "
                        "(`python manage.py migrate`)."
                    ),
                },
                status=500,
            )
        return JsonResponse(
            {"success": False, "mensagem": "Erro interno ao exportar o relatório de fechamento."},
            status=500,
        )
    if err_msg:
        return JsonResponse({"success": False, "mensagem": err_msg}, status=400)

    try:
        conteudo = gerar_xlsx_relatorio_fechamento(payload)
    except ImportError:
        return JsonResponse(
            {"success": False, "mensagem": "Biblioteca Excel (openpyxl) não disponível no servidor."},
            status=500,
        )
    except (OSError, ValueError, TypeError):
        return JsonResponse(
            {"success": False, "mensagem": "Não foi possível gerar o arquivo Excel."},
            status=500,
        )

    nome = f"fechamento_{dt_ini.isoformat()}_{dt_fim.isoformat()}.xlsx"
    response = HttpResponse(
        conteudo,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{nome}"'
    return response


# ─── Relatório de respostas à pesquisa de satisfação (logística) ─────────────

PERMISSOES_AVALIACAO_RESPOSTAS = {
    "acessar": "pedidos.view_relatorio_avaliacao",
}


@login_required
@permission_required(PERMISSOES_AVALIACAO_RESPOSTAS["acessar"], raise_exception=True)
@csrf_protect
@require_http_methods(["GET", "POST"])
def relatorio_avaliacao_respostas_view(request):
    if request.method == "GET":
        request.sisvar_extra = montar_sisvar_relatorio_avaliacao_respostas_get(
            request=request,
            acoes=build_action_permissions(request.user, PERMISSOES_AVALIACAO_RESPOSTAS),
        )
        return render(request, "relatorio_avaliacao_respostas.html")
    filial_ativa = getattr(request, "filial_ativa", None)
    payload, err = validar_e_montar_relatorio_avaliacao_respostas(
        filial_ativa, (request.sisvar_front or {}).get("filtros") or {}
    )
    if err:
        status = 403 if "Filial ativa" in err else 400
        return JsonResponse({"success": False, "mensagem": err}, status=status)
    return JsonResponse({"success": True, **payload})


PERMISSOES_AVALIACAO_DASHBOARD = {
    "acessar": "pedidos.view_relatorio_avaliacao",
}


@login_required
@permission_required(PERMISSOES_AVALIACAO_DASHBOARD["acessar"], raise_exception=True)
@csrf_protect
@require_http_methods(["GET", "POST"])
def relatorio_avaliacao_dashboard_view(request):
    if request.method == "GET":
        request.sisvar_extra = montar_sisvar_relatorio_avaliacao_dashboard_get(
            request=request,
            acoes=build_action_permissions(request.user, PERMISSOES_AVALIACAO_DASHBOARD),
        )
        return render(request, "relatorio_avaliacao_dashboard.html")
    filial_ativa = getattr(request, "filial_ativa", None)
    payload, err = validar_e_montar_dashboard_avaliacao_respostas(
        filial_ativa, (request.sisvar_front or {}).get("filtros") or {}
    )
    if err:
        status = 403 if "Filial ativa" in err else 400
        return JsonResponse({"success": False, "mensagem": err}, status=status)
    return JsonResponse({"success": True, **payload})


# ─── Relatório de Incidências (logística) ─────────────────────────────────────

PERMISSOES_INCIDENCIAS = {
    "acessar": "pedidos.view_relatorio_incidencia",
    "editar": "pedidos.change_pedido",
}


@login_required
@permission_required(PERMISSOES_INCIDENCIAS["acessar"], raise_exception=True)
@csrf_protect
@require_http_methods(["GET", "POST"])
def relatorio_incidencias_view(request):
    if request.method == "GET":
        request.sisvar_extra = montar_sisvar_relatorio_incidencias_get(
            request=request,
            acoes=build_action_permissions(request.user, PERMISSOES_INCIDENCIAS),
        )
        return render(request, "relatorio_incidencias.html")
    filial_ativa = getattr(request, "filial_ativa", None)
    payload, err = validar_e_montar_relatorio_incidencias(
        filial_ativa, (request.sisvar_front or {}).get("filtros") or {}
    )
    if err:
        status = 403 if "Filial ativa" in err else 400
        return JsonResponse({"success": False, "mensagem": err}, status=status)
    return JsonResponse({"success": True, **payload})

