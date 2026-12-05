import {
  getCsrfToken,
  clearMessages,
  definirMensagem,
} from '/static/js/sisVar.js';
import { AppLoader } from '/static/js/loader.js';

const root = document.getElementById('rf-root');
const URL_BUSCAR = root?.dataset?.urlBuscar ?? '';
const URL_EXPORTAR_XLSX = root?.dataset?.urlExportarXlsx ?? '';

const form = document.getElementById('rf-form');
const inpIni = document.getElementById('rf-data-ini');
const inpFim = document.getElementById('rf-data-fim');
const chkCustoOp = document.getElementById('rf-custo-operacional');
const corpo = document.getElementById('rf-corpo');
const tfoot = document.getElementById('rf-tfoot');
const wrap = document.getElementById('rf-tabela-wrapper');
const tabela = document.getElementById('rf-tabela');
const vazio = document.getElementById('rf-vazio');
const btnImprimir = document.getElementById('rf-btn-imprimir');
const btnExportarXlsx = document.getElementById('rf-btn-exportar-xlsx');
const linhaResumo = document.getElementById('rf-linha-resumo');
const celulaResumo = document.getElementById('rf-celula-resumo');
const cabecalhos = document.getElementById('rf-cabecalhos');

/** Separador entre quantidade e valor (Ligeiro/Pesado) e entre lançamentos (Expresso). */
const RF_SEP = ' | ';
/** Entre observação e valor num mesmo lançamento Expresso. */
const RF_SEP_OBS_VALOR = ' — ';

const COLS_BASE = 7;
/** Base + Entradas + Saídas Qtd + Saídas Valor + Saldo Dia */
const COLS_CUSTO = 11;

/** Último `custo_operacional` efetivamente buscado (export deve espelhar a tabela). */
let ultimoCustoOperacionalBuscado = false;

function juntarQuantidadeValor(quantidade, valor) {
  const q = quantidade != null && quantidade !== '' ? String(quantidade) : '';
  const v = valor != null && valor !== '' ? String(valor) : '';
  if (!q && !v) return '';
  if (!q) return v;
  if (!v) return q;
  return `${q}${RF_SEP}${v}`;
}

function formatarLancamentoExpresso(item) {
  const obs = (item.observacao || '').trim();
  const val = item.valor != null ? String(item.valor) : '';
  if (obs) return `${obs}${RF_SEP_OBS_VALOR}${val}`;
  return val || '';
}

function juntarListaExpresso(lista) {
  if (!lista || !lista.length) return '';
  return lista.map(formatarLancamentoExpresso).filter(Boolean).join(RF_SEP);
}

function renderCelulaExpresso(lista) {
  const cell = document.createElement('td');
  cell.className = 'rf-cel-mista';
  if (!lista || !lista.length) {
    cell.textContent = '—';
    return cell;
  }
  cell.textContent = juntarListaExpresso(lista);
  return cell;
}

function colunasAtuais(custoOp) {
  return custoOp ? COLS_CUSTO : COLS_BASE;
}

function atualizarCabecalhos(custoOp) {
  if (!cabecalhos) return;
  cabecalhos.replaceChildren();

  const defs = [
    { text: 'Data' },
    { text: 'Pedidos' },
    { text: 'Ligeiro', small: 'Qtd. / Valor' },
    { text: 'Pesado', small: 'Qtd. / Valor' },
    { text: 'Reservados' },
    { text: 'Excedentes' },
    { text: 'Expresso', small: 'Obs. / Valor' },
  ];
  if (custoOp) {
    defs.push(
      { text: 'Entradas', small: 'Total dia', className: 'rf-th-entradas' },
      { text: 'Saídas', small: 'Qtd.', className: 'rf-th-saidas' },
      { text: 'Saídas Valor', className: 'rf-th-saidas' },
      { text: 'Saldo', small: 'Entradas − Saídas', className: 'rf-th-saldo' },
    );
  }

  defs.forEach((def) => {
    const th = document.createElement('th');
    if (def.className) th.className = def.className;
    th.appendChild(document.createTextNode(def.text));
    if (def.small) {
      const sm = document.createElement('small');
      sm.textContent = def.small;
      th.appendChild(sm);
    }
    cabecalhos.appendChild(th);
  });

  tabela?.classList.toggle('rf-com-custo', Boolean(custoOp));
  if (celulaResumo) {
    celulaResumo.colSpan = colunasAtuais(custoOp);
  }
}

function atualizarResumoPeriodo(meta) {
  if (!linhaResumo || !celulaResumo) return;
  const p = meta?.periodo_texto;
  const custoOp = Boolean(meta?.custo_operacional);
  const resumoOp = meta?.resumo_operacional;

  if (p && custoOp && resumoOp) {
    linhaResumo.classList.remove('d-none');
    celulaResumo.colSpan = COLS_CUSTO;
    const pct = resumoOp.custos_fixos_percentual;
    const pctTxt = pct != null && String(pct).length ? `${pct}%` : '—';
    celulaResumo.textContent =
      `Período: ${p} — Receita: ${resumoOp.receita || meta.valor_total_consolidado || ''} ` +
      `— Saídas: ${resumoOp.saidas_valor || '0,00'} ` +
      `— Custos fixos: ${resumoOp.custos_fixos_rateados || '0,00'} (${pctTxt}) ` +
      `— Saldo: ${resumoOp.saldo || '0,00'}`;
    return;
  }

  const v = meta?.valor_total_consolidado;
  if (p && v != null && String(v).length) {
    linhaResumo.classList.remove('d-none');
    celulaResumo.colSpan = COLS_BASE;
    celulaResumo.textContent = `Período: ${p} — ${v}`;
    return;
  }
  linhaResumo.classList.add('d-none');
  celulaResumo.textContent = '';
}

function renderLinha(linha, custoOp) {
  const tr = document.createElement('tr');

  const tdData = document.createElement('td');
  tdData.textContent = linha.data || '';
  tr.appendChild(tdData);

  const tdQtd = document.createElement('td');
  tdQtd.textContent = String(linha.qtd_pedidos ?? '');
  tr.appendChild(tdQtd);

  const tdL = document.createElement('td');
  tdL.className = 'rf-cel-mista';
  tdL.textContent = juntarQuantidadeValor(linha.ligeiro_quantidade, linha.ligeiro_valor);
  tr.appendChild(tdL);

  const tdP = document.createElement('td');
  tdP.className = 'rf-cel-mista';
  tdP.textContent = juntarQuantidadeValor(linha.pesado_quantidade, linha.pesado_valor);
  tr.appendChild(tdP);

  const tdRes = document.createElement('td');
  tdRes.textContent = String(linha.pedidos_reservados ?? '');
  tr.appendChild(tdRes);

  const tdExc = document.createElement('td');
  tdExc.textContent = String(linha.pedidos_excedentes ?? '');
  tr.appendChild(tdExc);

  tr.appendChild(renderCelulaExpresso(linha.expresso));

  if (custoOp) {
    const tdEnt = document.createElement('td');
    tdEnt.textContent = String(linha.entradas_valor ?? '0,00');
    tr.appendChild(tdEnt);

    const tdSq = document.createElement('td');
    tdSq.textContent = String(linha.saidas_quantidade ?? '0');
    tr.appendChild(tdSq);

    const tdSv = document.createElement('td');
    tdSv.textContent = String(linha.saidas_valor ?? '0,00');
    tr.appendChild(tdSv);

    const tdSaldo = document.createElement('td');
    tdSaldo.textContent = String(linha.saldo_dia ?? '0,00');
    tr.appendChild(tdSaldo);
  }

  return tr;
}

function renderRodape(totais, custoOp) {
  if (!tfoot) return;
  tfoot.replaceChildren();
  if (!totais) {
    tfoot.classList.add('d-none');
    return;
  }
  tfoot.classList.remove('d-none');
  const tr = document.createElement('tr');

  const tdLabel = document.createElement('td');
  tdLabel.textContent = 'Totais';
  tr.appendChild(tdLabel);

  const tdQtd = document.createElement('td');
  tdQtd.textContent = String(totais.qtd_pedidos ?? '');
  tr.appendChild(tdQtd);

  const tdL = document.createElement('td');
  tdL.className = 'rf-cel-mista';
  tdL.textContent = juntarQuantidadeValor(totais.ligeiro_quantidade, totais.ligeiro_valor);
  tr.appendChild(tdL);

  const tdP = document.createElement('td');
  tdP.className = 'rf-cel-mista';
  tdP.textContent = juntarQuantidadeValor(totais.pesado_quantidade, totais.pesado_valor);
  tr.appendChild(tdP);

  const tdRes = document.createElement('td');
  tdRes.textContent = String(totais.pedidos_reservados ?? '');
  tr.appendChild(tdRes);

  const tdExc = document.createElement('td');
  tdExc.className = 'rf-cel-mista';
  tdExc.textContent = juntarQuantidadeValor(totais.pedidos_excedentes, totais.pedidos_excedentes_valor);
  tr.appendChild(tdExc);

  const tdExp = document.createElement('td');
  tdExp.className = 'rf-cel-mista';
  tdExp.textContent = String(totais.expresso_valor ?? '');
  tr.appendChild(tdExp);

  if (custoOp) {
    const tdEnt = document.createElement('td');
    tdEnt.textContent = String(totais.entradas_valor ?? '0,00');
    tr.appendChild(tdEnt);

    const tdSq = document.createElement('td');
    tdSq.textContent = String(totais.saidas_quantidade ?? '0');
    tr.appendChild(tdSq);

    const tdSv = document.createElement('td');
    tdSv.textContent = String(totais.saidas_valor ?? '0,00');
    tr.appendChild(tdSv);

    const tdSaldo = document.createElement('td');
    tdSaldo.textContent = String(totais.saldo_dia ?? '0,00');
    tr.appendChild(tdSaldo);
  }

  tfoot.appendChild(tr);
}

function alternarBotoesResultado(visivel) {
  btnImprimir?.classList.toggle('d-none', !visivel);
  btnExportarXlsx?.classList.toggle('d-none', !visivel);
}

function filtrosPayload({ paraExport = false } = {}) {
  return {
    data_inicial: inpIni.value,
    data_final: inpFim.value,
    // Export reutiliza o modo da última busca; o checkbox só vale na próxima Buscar.
    custo_operacional: paraExport
      ? ultimoCustoOperacionalBuscado
      : Boolean(chkCustoOp?.checked),
  };
}

function renderTabela(linhas, totais, meta) {
  const custoOp = Boolean(meta?.custo_operacional);
  atualizarCabecalhos(custoOp);
  corpo.replaceChildren();
  atualizarResumoPeriodo(meta);
  if (!linhas || !linhas.length) {
    vazio.classList.add('d-none');
    wrap.classList.remove('d-none');
    const trV = document.createElement('tr');
    const tdV = document.createElement('td');
    tdV.colSpan = colunasAtuais(custoOp);
    tdV.className = 'text-muted text-center py-3';
    tdV.textContent = 'Nenhuma linha para o período.';
    trV.appendChild(tdV);
    corpo.appendChild(trV);
    renderRodape(totais || null, custoOp);
    alternarBotoesResultado(true);
    return;
  }
  vazio.classList.add('d-none');
  wrap.classList.remove('d-none');
  linhas.forEach((l) => corpo.appendChild(renderLinha(l, custoOp)));
  renderRodape(totais || null, custoOp);
  alternarBotoesResultado(true);
}

btnImprimir?.addEventListener('click', () => {
  window.print();
});

async function exportarXlsx() {
  if (!inpIni.value || !inpFim.value) {
    definirMensagem('erro', 'Informe data inicial e final.', false);
    return;
  }
  if (!URL_EXPORTAR_XLSX) {
    definirMensagem('erro', 'Exportação Excel indisponível.', false);
    return;
  }
  AppLoader.show();
  try {
    const resp = await fetch(URL_EXPORTAR_XLSX, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken(),
      },
      body: JSON.stringify({
        filtros: filtrosPayload({ paraExport: true }),
      }),
    });
    const tipo = resp.headers.get('Content-Type') || '';
    if (!resp.ok || tipo.includes('application/json')) {
      let mensagem = 'Erro ao exportar Excel.';
      try {
        const data = await resp.json();
        mensagem = data.mensagem || mensagem;
      } catch {
        /* resposta não-JSON */
      }
      definirMensagem('erro', mensagem, false);
      return;
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `fechamento_${inpIni.value}_${inpFim.value}.xlsx`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  } catch {
    definirMensagem('erro', 'Falha de rede ao exportar Excel.', false);
  } finally {
    AppLoader.hide();
  }
}

btnExportarXlsx?.addEventListener('click', exportarXlsx);

form?.addEventListener('submit', async (e) => {
  e.preventDefault();
  clearMessages();
  if (!inpIni.value || !inpFim.value) {
    definirMensagem('erro', 'Informe data inicial e final.', false);
    return;
  }
  AppLoader.show();
  try {
    const resp = await fetch(URL_BUSCAR, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken(),
      },
      body: JSON.stringify({
        filtros: filtrosPayload(),
      }),
    });
    let data;
    try {
      data = await resp.json();
    } catch {
      definirMensagem(
        'erro',
        `Erro ao buscar o relatório (HTTP ${resp.status}). Se acabou de publicar, rode as migrations no Heroku.`,
        false,
      );
      wrap.classList.add('d-none');
      vazio.classList.add('d-none');
      atualizarResumoPeriodo(null);
      renderRodape(null, false);
      alternarBotoesResultado(false);
      return;
    }
    if (!data.success) {
      definirMensagem('erro', data.mensagem || 'Erro ao buscar.', false);
      wrap.classList.add('d-none');
      vazio.classList.add('d-none');
      atualizarResumoPeriodo(null);
      renderRodape(null, false);
      alternarBotoesResultado(false);
      return;
    }
    ultimoCustoOperacionalBuscado = Boolean(data.custo_operacional);
    renderTabela(data.linhas, data.totais, {
      periodo_texto: data.periodo_texto,
      valor_total_consolidado: data.valor_total_consolidado,
      custo_operacional: data.custo_operacional,
      resumo_operacional: data.resumo_operacional,
    });
  } catch {
    definirMensagem('erro', 'Falha de rede ao buscar o relatório.', false);
    atualizarResumoPeriodo(null);
    renderRodape(null, false);
    alternarBotoesResultado(false);
  } finally {
    AppLoader.hide();
  }
});

atualizarCabecalhos(false);
