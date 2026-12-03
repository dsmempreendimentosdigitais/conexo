"""
Módulo de Inteligência Analítica e Geração de Relatórios Comerciais Designtex.
Estrutura reestruturada dos 4 Fluxos Automáticos:
1. Diário Matinal do Representante (Seg a Sex, 07h00) — Plano de Ataque & Oportunidades
2. Semanal de Fechamento do Representante (Sexta, 18h00) — Balanço Semanal & Pendências
3. Panorama Semanal do Supervisor (Sexta, 18h30) — Equipe, Ação x Reação = Resultado, Giro de Inativos & Pauta de Reunião
4. Relatório Executivo da Diretoria Comercial — Gilberto (Dias 15 e último dia útil, 18h00) — Ranking Geral, Supervisores & Indicadores Executivos
"""

import calendar
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

TZ_BRT = timezone(timedelta(hours=-3))

FERIADOS_NACIONAIS_FIXOS = {
    (1, 1),   # Confraternização Universal
    (4, 21),  # Tiradentes
    (5, 1),   # Dia do Trabalho
    (9, 7),   # Independência
    (10, 12), # Aparecida
    (11, 2),  # Finados
    (11, 15), # Proclamação da República
    (11, 20), # Consciência Negra
    (12, 25), # Natal
}


def _dias_uteis_restantes_mes(agora: datetime) -> int:
    ultimo_dia = calendar.monthrange(agora.year, agora.month)[1]
    uteis = 0
    for d in range(agora.day, ultimo_dia + 1):
        dt = date(agora.year, agora.month, d)
        if dt.weekday() < 5 and (dt.month, dt.day) not in FERIADOS_NACIONAIS_FIXOS:
            uteis += 1
    return max(1, uteis)


def _limpar_texto_pe(txt: str) -> str:
    if not txt:
        return ""
    s = re.sub(r"\s+REF#\s*\S+", "", txt, flags=re.IGNORECASE)
    s = re.sub(r"\s+PANTONE\s*\S+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+COD\s*\S+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+U$", "", s.strip())
    return s.strip()


def format_brl(val: float | None) -> str:
    v = float(val or 0)
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def format_num(val: float | None, dec: int = 1) -> str:
    v = float(val or 0)
    if dec == 0:
        return f"{int(round(v)):,}".replace(",", ".")
    return f"{v:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _nome_rep(rep: dict | None) -> str:
    if not rep:
        return "Geral"
    return (rep.get("contato") or rep.get("nome") or f"Rep #{rep.get('codigo')}").strip()


def _consultar_fechamento_pedr037(
    sb: Any,
    inicio_mes_iso: str,
    hoje_iso: str,
    data_7d_iso: str,
    inicio_mes_ant_iso: str,
    fim_mes_ant_iso: str,
    data_90d_iso: str,
) -> dict:
    """
    Consulta em SQL único o fechamento comercial oficial PEDR037 (NFs Issued, productValue,
    sem bonificação 2004, deduplicado pela chave da NF) por representante e por UF, além do
    horário exato da última sincronização da tabela pedidos_totvs em Horário de Brasília.
    """
    por_rep: dict[str, dict[str, float]] = {}
    por_uf: dict[str, dict[str, float]] = {}
    ultimo_sync_brt = ""

    try:
        sql_sync = """
        SELECT
            TO_CHAR(
                MAX(GREATEST(COALESCE(updated_at, created_at), COALESCE(sincronizado_em, created_at)))
                AT TIME ZONE 'America/Sao_Paulo',
                'DD/MM/YYYY "às" HH24:MI'
            ) AS ultimo_sync_brt
        FROM pedidos_totvs
        """
        r_sync = sb.rpc("conexo_executar_leitura", {"query_str": sql_sync}).execute().data
        if r_sync and r_sync[0].get("ultimo_sync_brt"):
            ultimo_sync_brt = str(r_sync[0]["ultimo_sync_brt"])
    except Exception:
        ultimo_sync_brt = ""

    try:
        sql_rep = f"""
        WITH nfs_validas AS (
            SELECT DISTINCT ON (
                COALESCE(
                    NULLIF(TRIM(inv->'electronic'->>'accessKey'), ''),
                    NULLIF(TRIM(inv->>'code'), ''),
                    NULLIF(TRIM(inv->>'transactionCode'), ''),
                    gen_random_uuid()::text
                )
            )
                p.representante_codigo,
                p.cliente_codigo,
                (COALESCE(NULLIF(inv->>'issueDate', ''), NULLIF(inv->>'transactionDate', '')))::date AS dt_nf,
                COALESCE((NULLIF(inv->>'productValue', ''))::numeric, (NULLIF(inv->>'totalValue', ''))::numeric, 0) AS inv_val,
                COALESCE((NULLIF(inv->>'quantity', ''))::numeric, 0) AS inv_qty
            FROM pedidos_totvs p,
            LATERAL jsonb_array_elements(
                CASE
                    WHEN jsonb_typeof(p.raw_totvs->'invoices') = 'array' THEN p.raw_totvs->'invoices'
                    WHEN jsonb_typeof(p.invoices_json) = 'array' THEN p.invoices_json
                    ELSE '[]'::jsonb
                END
            ) AS inv
            WHERE COALESCE((p.raw_totvs->>'operationCode')::int, 0) <> 2004
              AND LOWER(TRIM(COALESCE(inv->>'status', ''))) = 'issued'
              AND LOWER(TRIM(COALESCE(inv->'electronic'->>'electronicInvoiceStatus', ''))) NOT IN ('canceled', 'cancelada')
              AND (COALESCE(NULLIF(inv->>'issueDate', ''), NULLIF(inv->>'transactionDate', '')))::date BETWEEN '{data_90d_iso}' AND '{hoje_iso}'
        )
        SELECT
            COALESCE(n.representante_codigo, '') AS rep_cod,
            COALESCE(NULLIF(TRIM(c.uf), ''), 'OUTROS') AS uf,
            ROUND(COALESCE(SUM(CASE WHEN dt_nf BETWEEN '{inicio_mes_iso}' AND '{hoje_iso}' THEN inv_qty ELSE 0 END), 0), 1) AS mes_m,
            ROUND(COALESCE(SUM(CASE WHEN dt_nf BETWEEN '{inicio_mes_iso}' AND '{hoje_iso}' THEN inv_val ELSE 0 END), 0), 2) AS mes_val,
            COUNT(*) FILTER (WHERE dt_nf BETWEEN '{inicio_mes_iso}' AND '{hoje_iso}') AS mes_nfs,
            ROUND(COALESCE(SUM(CASE WHEN dt_nf BETWEEN '{data_7d_iso}' AND '{hoje_iso}' THEN inv_qty ELSE 0 END), 0), 1) AS sem_m,
            ROUND(COALESCE(SUM(CASE WHEN dt_nf BETWEEN '{data_7d_iso}' AND '{hoje_iso}' THEN inv_val ELSE 0 END), 0), 2) AS sem_val,
            COUNT(*) FILTER (WHERE dt_nf BETWEEN '{data_7d_iso}' AND '{hoje_iso}') AS sem_nfs,
            ROUND(COALESCE(SUM(CASE WHEN dt_nf BETWEEN '{inicio_mes_ant_iso}' AND '{fim_mes_ant_iso}' THEN inv_qty ELSE 0 END), 0), 1) AS ant_m,
            ROUND(COALESCE(SUM(CASE WHEN dt_nf BETWEEN '{inicio_mes_ant_iso}' AND '{fim_mes_ant_iso}' THEN inv_val ELSE 0 END), 0), 2) AS ant_val,
            ROUND(COALESCE(SUM(CASE WHEN dt_nf BETWEEN '{data_90d_iso}' AND '{fim_mes_ant_iso}' THEN inv_qty ELSE 0 END), 0), 1) AS trim_m
        FROM nfs_validas n
        LEFT JOIN (SELECT DISTINCT ON (codigo) codigo, uf FROM clientes WHERE codigo IS NOT NULL) c ON c.codigo = n.cliente_codigo
        GROUP BY COALESCE(n.representante_codigo, ''), COALESCE(NULLIF(TRIM(c.uf), ''), 'OUTROS')
        """
        rows = sb.rpc("conexo_executar_leitura", {"query_str": sql_rep}).execute().data or []
        for r in rows:
            rc = str(r.get("rep_cod") or "")
            uf = str(r.get("uf") or "OUTROS")
            mes_m = float(r.get("mes_m") or 0)
            mes_val = float(r.get("mes_val") or 0)
            mes_nfs = int(r.get("mes_nfs") or 0)
            sem_m = float(r.get("sem_m") or 0)
            sem_val = float(r.get("sem_val") or 0)
            sem_nfs = int(r.get("sem_nfs") or 0)
            ant_m = float(r.get("ant_m") or 0)
            ant_val = float(r.get("ant_val") or 0)
            trim_m = float(r.get("trim_m") or 0)

            d_rep = por_rep.setdefault(rc, {
                "mes_m": 0.0, "mes_val": 0.0, "mes_nfs": 0,
                "sem_m": 0.0, "sem_val": 0.0, "sem_nfs": 0,
                "ant_m": 0.0, "ant_val": 0.0, "trim_m": 0.0,
            })
            d_rep["mes_m"] += mes_m
            d_rep["mes_val"] += mes_val
            d_rep["mes_nfs"] += mes_nfs
            d_rep["sem_m"] += sem_m
            d_rep["sem_val"] += sem_val
            d_rep["sem_nfs"] += sem_nfs
            d_rep["ant_m"] += ant_m
            d_rep["ant_val"] += ant_val
            d_rep["trim_m"] += trim_m

            if mes_m > 0 or mes_val > 0:
                d_uf = por_uf.setdefault(uf, {"m": 0.0, "val": 0.0, "qtd": 0})
                d_uf["m"] += mes_m
                d_uf["val"] += mes_val
                d_uf["qtd"] += mes_nfs
    except Exception:
        pass

    return {
        "por_rep": por_rep,
        "por_uf": por_uf,
        "ultimo_sync_brt": ultimo_sync_brt,
    }


def gerar_relatorio_ciclo(
    rotina_id: str,
    titulo: str,
    rep_codigo: str | None = None,
    supabase_client: Any = None,
    supervisor_nome: str | None = None,
) -> tuple[str, str, dict]:
    """
    Executa as análises do fluxo selecionado e retorna (html_content, resumo_texto, metricas).
    """
    sb = supabase_client
    agora = datetime.now(TZ_BRT)
    mes_str = agora.strftime("%m/%Y")
    dia_str = agora.strftime("%d/%m/%Y")
    hora_emissao_str = agora.strftime("%H:%M")
    prefixo_mes = agora.strftime("%Y-%m")
    inicio_mes_iso = agora.replace(day=1).strftime("%Y-%m-%d")
    inicio_mes_br = agora.replace(day=1).strftime("%d/%m/%Y")
    hoje_iso = agora.strftime("%Y-%m-%d")
    data_7d_dt = agora - timedelta(days=7)
    data_7d_iso = data_7d_dt.strftime("%Y-%m-%d")
    data_7d_br = data_7d_dt.strftime("%d/%m/%Y")
    mes_ant_fim_dt = agora.replace(day=1) - timedelta(days=1)
    fim_mes_ant_iso = mes_ant_fim_dt.strftime("%Y-%m-%d")
    inicio_mes_ant_iso = mes_ant_fim_dt.replace(day=1).strftime("%Y-%m-%d")
    data_90d_iso = (agora - timedelta(days=90)).strftime("%Y-%m-%d")

    # 1. Identificar Fluxo (A = Matinal Rep | B = Semanal Rep | C = Panorama Supervisor | D = Executivo Diretoria)
    t_low = (titulo or "").lower()
    id_low = (rotina_id or "").lower()

    if "dir" in id_low or "gilberto" in t_low or "diretoria" in t_low or "executivo" in t_low or "ciclo-d-dir" in id_low or "ciclo-e" in id_low:
        ciclo_tipo = "D"  # Executivo Diretoria (Gilberto)
    elif "sup" in id_low or "supervisor" in t_low or "panorama" in t_low or "ação" in t_low or "ciclo-c" in id_low:
        ciclo_tipo = "C"  # Panorama Semanal do Supervisor
    elif "semanal" in id_low or "fechamento" in t_low or "balanço" in t_low or "ciclo-b-rep" in id_low or "ciclo-d" in id_low:
        ciclo_tipo = "B"  # Semanal de Fechamento do Representante
    else:
        ciclo_tipo = "A"  # Diário Matinal do Representante

    # 2. Buscar Representantes Ativos (com supervisor válido)
    try:
        raw_reps = sb.table("representantes").select("*").eq("ativo", True).execute().data or []
        all_reps = [r for r in raw_reps if (r.get("supervisor") or "").strip()]
    except Exception:
        all_reps = []

    rep_map = {str(r.get("codigo")): r for r in all_reps}
    rep_info = None
    rep_filtro_nome = "Toda a Equipe Comercial (Visão Consolidada Geral)"
    rep_supervisor = supervisor_nome or "Diretoria Comercial"
    rep_expectativa_m = 10000.0

    if rep_codigo and str(rep_codigo).strip() not in ("todos", "", "None"):
        rep_info = rep_map.get(str(rep_codigo).strip())
        if not rep_info:
            try:
                r_res = sb.table("representantes").select("*").eq("codigo", str(rep_codigo).strip()).single().execute()
                rep_info = r_res.data
            except Exception:
                rep_info = None
        if rep_info:
            rep_filtro_nome = f"#{rep_info.get('codigo')} - {_nome_rep(rep_info)}"
            rep_supervisor = rep_info.get("supervisor") or "Geral"
            rep_expectativa_m = float(rep_info.get("meta") or 10000.0)

    # 3. Buscar Pedidos (Regra PEDR037: extrai operationCode p/ excluir bonificações 2004 e usa valor_total comercial sem inflar NFs consolidadas)
    try:
        cols_ped = "totvs_order_code, cliente_codigo, cliente_nome, status, valor_total, quantidade_total, data_pedido, nota_fiscal_data, representante_codigo, lote_pedido, previsao_faturamento, data_entrega_prev, op_code:raw_totvs->>operationCode"
        if ciclo_tipo == "D":
            cols_ped += ", items_json"
        q_ped = sb.table("pedidos_totvs").select(cols_ped)
        if rep_info and ciclo_tipo in ("A", "B"):
            q_ped = q_ped.eq("representante_codigo", str(rep_info["codigo"]))
            raw_peds = q_ped.order("data_pedido", desc=True).limit(800).execute().data or []
        else:
            raw_peds = q_ped.order("data_pedido", desc=True).limit(3000).execute().data or []
        # Descartar operações de bonificação / amostra (operationCode === 2004) do cálculo comercial
        pedidos_data = [p for p in raw_peds if str(p.get("op_code") or "").strip() != "2004"]
    except Exception:
        pedidos_data = []

    # 4. Buscar Clientes
    try:
        q_cli = sb.table("clientes").select("codigo, razao_social, cidade, uf, limite_credito, saldo_disponivel, representante_codigo")
        if rep_info and ciclo_tipo in ("A", "B"):
            q_cli = q_cli.eq("representante_codigo", str(rep_info["codigo"]))
        clientes_data = q_cli.limit(3000 if ciclo_tipo == "D" else (1500 if ciclo_tipo == "C" else 500)).execute().data or []
    except Exception:
        clientes_data = []

    # 5. Apuração Oficial de Fechamento PEDR037 (NFs emitidas no período) + Pedidos do mês
    pedr = _consultar_fechamento_pedr037(
        sb=sb,
        inicio_mes_iso=inicio_mes_iso,
        hoje_iso=hoje_iso,
        data_7d_iso=data_7d_iso,
        inicio_mes_ant_iso=inicio_mes_ant_iso,
        fim_mes_ant_iso=fim_mes_ant_iso,
        data_90d_iso=data_90d_iso,
    )
    por_rep_pedr = pedr["por_rep"]
    por_uf_pedr = pedr["por_uf"]
    fechamento_dados_str = pedr["ultimo_sync_brt"] or f"{dia_str} às {hora_emissao_str}"

    pedidos_mes = [p for p in pedidos_data if str(p.get("data_pedido") or "").startswith(prefixo_mes)]
    pedidos_mes_validos = [p for p in pedidos_mes if p.get("status") != "Canceled"]

    bloqueados = [p for p in pedidos_data if p.get("status") == "Blocked"]
    if rep_info and ciclo_tipo in ("A", "B"):
        bloqueados = [b for b in bloqueados if str(b.get("representante_codigo")) == str(rep_info["codigo"])]

    carteira_mes_val = sum(float(p.get("valor_total") or 0) for p in pedidos_mes_validos)
    carteira_mes_qtd = sum(float(p.get("quantidade_total") or 0) for p in pedidos_mes_validos)

    # Fechamento Comercial até o momento (Regra Oficial PEDR037 — NFs Issued no mês)
    if rep_info and ciclo_tipo in ("A", "B"):
        rc_alvo = str(rep_info["codigo"])
        dados_rep_pedr = por_rep_pedr.get(rc_alvo, {})
        total_fat_qtd = float(dados_rep_pedr.get("mes_m") or 0.0)
        total_fat_val = float(dados_rep_pedr.get("mes_val") or 0.0)
    else:
        total_fat_qtd = sum(float(d.get("mes_m") or 0.0) for d in por_rep_pedr.values())
        total_fat_val = sum(float(d.get("mes_val") or 0.0) for d in por_rep_pedr.values())

    total_bloq_val = sum(float(b.get("valor_total") or 0) for b in bloqueados)
    total_bloq_qtd = len(bloqueados)

    # Preço médio praticado (baseado no faturamento real ou histórico da carteira)
    all_fat = [p for p in pedidos_data if p.get("status") in ("Attended", "PartiallyAnswered")]
    hist_val = sum(float(p.get("valor_total") or 0) for p in all_fat)
    hist_qtd = sum(float(p.get("quantidade_total") or 0) for p in all_fat)
    preco_medio_m = (total_fat_val / total_fat_qtd) if total_fat_qtd > 0 else ((hist_val / hist_qtd) if hist_qtd > 0 else 28.50)

    # Expectativa de Venda (em metros como indicador principal e R$ estimado)
    if rep_info:
        expectativa_m = rep_expectativa_m
        expectativa_val = expectativa_m * preco_medio_m
    else:
        soma_exp_reps = sum(float(r.get("meta") or 0) for r in all_reps)
        expectativa_m = soma_exp_reps if soma_exp_reps > 0 else 750000.0
        expectativa_val = expectativa_m * preco_medio_m

    atingimento_pct = (total_fat_qtd / expectativa_m * 100) if expectativa_m > 0 else 0.0
    dias_uteis_restantes = _dias_uteis_restantes_mes(agora)
    falta_vender_m = max(0.0, expectativa_m - total_fat_qtd)
    falta_vender_val = max(0.0, falta_vender_m * preco_medio_m)
    ritmo_diario_m = falta_vender_m / dias_uteis_restantes
    ritmo_diario_val = falta_vender_val / dias_uteis_restantes

    # Quadro FECHAMENTO & RITMO DE VENDAS (Layout compatível com Gmail/Outlook + Carimbo de Data/Hora)
    bloco_ritmo_html = f"""
          <!-- FECHAMENTO & RITMO DE VENDAS -->
          <div style="background: #0f172a; color: #ffffff; padding: 18px 20px; border-radius: 10px; margin: 16px 0;">
            <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-bottom: 1px solid rgba(255,255,255,0.14); padding-bottom: 10px; margin-bottom: 14px;">
              <tr>
                <td align="left" style="font-size: 12px; font-weight: 800; text-transform: uppercase; color: #38bdf8; letter-spacing: 0.5px;">
                  FECHAMENTO &amp; RITMO DE VENDAS ({mes_str})
                </td>
                <td align="right" style="font-size: 13px; font-weight: 800; color: #34d399; white-space: nowrap; padding-left: 12px;">
                  {atingimento_pct:.1f}% Atingido
                </td>
              </tr>
            </table>

            <table width="100%" cellpadding="0" cellspacing="0" border="0">
              <tr>
                <td width="25%" valign="top" style="padding: 4px 8px 8px 0;">
                  <span style="font-size: 11px; color: #cbd5e1; display: block; margin-bottom: 3px;">1. Expectativa de Venda</span>
                  <strong style="font-size: 19px; color: #ffffff; display: block; line-height: 1.2;">{format_num(expectativa_m, 0)} m</strong>
                  <span style="font-size: 11px; color: #94a3b8; display: block; margin-top: 2px;">Est.: {format_brl(expectativa_val)}</span>
                </td>
                <td width="25%" valign="top" style="padding: 4px 8px 8px 8px; border-left: 1px solid rgba(255,255,255,0.10);">
                  <span style="font-size: 11px; color: #cbd5e1; display: block; margin-bottom: 3px;">2. Fechamento até Agora</span>
                  <strong style="font-size: 19px; color: #34d399; display: block; line-height: 1.2;">{format_num(total_fat_qtd, 0)} m</strong>
                  <span style="font-size: 11px; color: #94a3b8; display: block; margin-top: 2px;">{format_brl(total_fat_val)}</span>
                </td>
                <td width="25%" valign="top" style="padding: 4px 8px 8px 8px; border-left: 1px solid rgba(255,255,255,0.10);">
                  <span style="font-size: 11px; color: #cbd5e1; display: block; margin-bottom: 3px;">3. Metragem Restante</span>
                  <strong style="font-size: 19px; color: #f87171; display: block; line-height: 1.2;">{format_num(falta_vender_m, 0)} m</strong>
                  <span style="font-size: 11px; color: #fca5a5; display: block; margin-top: 2px;">Est.: {format_brl(falta_vender_val)}</span>
                </td>
                <td width="25%" valign="top" style="padding: 4px 0 8px 8px; border-left: 1px solid rgba(255,255,255,0.10);">
                  <span style="font-size: 11px; color: #cbd5e1; display: block; margin-bottom: 3px;">4. Ritmo/Dia ({dias_uteis_restantes}d úteis)</span>
                  <strong style="font-size: 19px; color: #fbbf24; display: block; line-height: 1.2;">{format_num(ritmo_diario_m, 0)} m/dia</strong>
                  <span style="font-size: 11px; color: #fde68a; display: block; margin-top: 2px;">{format_brl(ritmo_diario_val)}/dia</span>
                </td>
              </tr>
            </table>

            <div style="margin-top: 12px; padding-top: 10px; border-top: 1px dashed rgba(255,255,255,0.16); font-size: 11.5px; color: #cbd5e1; line-height: 1.5;">
              📅 <strong>Período Apurado:</strong> {inicio_mes_br} até {dia_str} &nbsp;•&nbsp;
              🕒 <strong>Fechamento dos Dados TOTVS:</strong> <span style="color: #38bdf8; font-weight: 700;">{fechamento_dados_str} (Brasília)</span><br>
              <span style="font-size: 11px; color: #94a3b8;">
                Pedidos novos digitados no mês: <strong>{format_num(carteira_mes_qtd, 0)} m</strong> ({format_brl(carteira_mes_val)}) • Notas fiscais emitidas após o horário acima entram no próximo fechamento.
              </span>
            </div>
          </div>
    """

    # ══════════════════════════════════════════════════════════════
    # FLUXO A: DIÁRIO MATINAL DO REPRESENTANTE (Seg–Sex, 07h00)
    # ══════════════════════════════════════════════════════════════
    if ciclo_tipo == "A":
        titulo_oficial = "Diário Matinal — Plano de Ataque & Oportunidades do Dia"
        badge_cor = "#10b981"
        badge_txt = "⚡ SEG A SEX • 07H00 • PLANO DE ATAQUE"

        # Cruzar clientes reais com data do último pedido real (sem pedido há 60+ dias)
        hoje_dt = agora.date()
        data_60d_iso = (agora - timedelta(days=60)).strftime("%Y-%m-%d")
        hoje_iso = agora.strftime("%Y-%m-%d")

        ult_compra_cli = {}
        for p in pedidos_data:
            if p.get("status") == "Canceled":
                continue
            dt_p = str(p.get("data_pedido") or "")[:10]
            if not dt_p:
                continue
            ccod = str(p.get("cliente_codigo") or "").strip()
            cnome = (p.get("cliente_nome") or "").strip().upper()
            if ccod and dt_p > ult_compra_cli.get(f"cod:{ccod}", ""):
                ult_compra_cli[f"cod:{ccod}"] = dt_p
            if cnome and dt_p > ult_compra_cli.get(f"nom:{cnome}", ""):
                ult_compra_cli[f"nom:{cnome}"] = dt_p

        cli_inativos_reais = []
        for c in clientes_data:
            lim = float(c.get("limite_credito") or 0)
            ccod = str(c.get("codigo") or "").strip()
            cnome = (c.get("razao_social") or "").strip().upper()
            ult = max(ult_compra_cli.get(f"cod:{ccod}", ""), ult_compra_cli.get(f"nom:{cnome}", ""))
            if ult >= data_60d_iso:
                continue  # Comprou nos últimos 60 dias — não é inativo!
            if lim <= 0 and not ult:
                continue
            if ult and len(ult) == 10:
                try:
                    dias_sem = (hoje_dt - date.fromisoformat(ult)).days
                    diag_txt = f"Sem pedido há {dias_sem}d"
                except Exception:
                    diag_txt = f"Últ.: {ult[8:10]}/{ult[5:7]}/{ult[:4]}"
            else:
                diag_txt = "Sem pedido registrado"
            cli_inativos_reais.append({
                "razao_social": c.get("razao_social"),
                "cidade": c.get("cidade") or "-",
                "uf": c.get("uf") or "-",
                "limite_credito": lim,
                "diag_txt": diag_txt,
            })

        cli_inativos_reais.sort(key=lambda x: x["limite_credito"], reverse=True)
        linhas_inativos = "".join([
            f"<tr style='border-bottom: 1px solid #e2e8f0; font-size: 13px;'>"
            f"<td style='padding: 8px 12px; font-weight: 600; color: #0f172a;'>{c['razao_social']}</td>"
            f"<td style='padding: 8px 12px; color: #64748b;'>{c['cidade']}/{c['uf']}</td>"
            f"<td style='padding: 8px 12px; text-align: right; color: #059669; font-weight: 700;'>{format_brl(c['limite_credito'])}</td>"
            f"<td style='padding: 8px 12px; text-align: center;'><span style='background: #fee2e2; color: #b91c1c; padding: 2px 8px; border-radius: 9999px; font-size: 11px; font-weight: 700;'>{c['diag_txt']}</span></td>"
            f"</tr>"
            for c in cli_inativos_reais[:6]
        ]) or "<tr><td colspan='4' style='padding: 12px; text-align: center; color: #64748b;'>Nenhuma conta com crédito ativo e 60+ dias sem pedido identificada hoje.</td></tr>"

        linhas_bloq = "".join([
            f"<tr style='border-bottom: 1px solid #fee2e2; font-size: 13px; background: #fff5f5;'>"
            f"<td style='padding: 8px 12px; font-weight: 700; color: #b91c1c;'>#{b.get('totvs_order_code')}</td>"
            f"<td style='padding: 8px 12px; color: #0f172a;'>{b.get('cliente_nome')}</td>"
            f"<td style='padding: 8px 12px; text-align: right; font-weight: 700; color: #b91c1c;'>{format_brl(b.get('valor_total'))}</td>"
            f"<td style='padding: 8px 12px; text-align: center;'><span style='color: #dc2626; font-size: 11px; font-weight: 700;'>Análise de Crédito</span></td>"
            f"</tr>"
            for b in bloqueados[:6]
        ]) or "<tr><td colspan='4' style='padding: 12px; text-align: center; color: #059669; font-weight: 600;'>🟢 Nenhum pedido retido em análise de crédito nesta carteira!</td></tr>"

        # 3. Atrasos Fabris & Pilotagem reais do banco
        atrasados_rep = [
            p for p in pedidos_data
            if p.get("status") in ("InProgress", "Open")
            and (str(p.get("previsao_faturamento") or p.get("data_entrega_prev") or "")[:10] not in ("", "None"))
            and str(p.get("previsao_faturamento") or p.get("data_entrega_prev") or "")[:10] < hoje_iso
        ]
        pils_abertas_rep = [
            p for p in pedidos_data
            if p.get("status") in ("InProgress", "Open")
            and str(p.get("lote_pedido") or "").strip().upper() == "PIL"
        ]
        if atrasados_rep or pils_abertas_rep:
            partes_atraso = []
            if atrasados_rep:
                at_m = sum(float(p.get("quantidade_total") or 0) for p in atrasados_rep)
                exemplos_at = ", ".join(
                    f"#{p.get('totvs_order_code')} ({p.get('cliente_nome', '')[:22]})"
                    for p in atrasados_rep[:4]
                )
                partes_atraso.append(f"• <strong>{len(atrasados_rep)} pedido(s) com previsão vencida</strong> ({format_num(at_m, 0)} m): {exemplos_at}.")
            if pils_abertas_rep:
                partes_atraso.append(f"• <strong>{len(pils_abertas_rep)} pilotagem(ns) (PIL) em aberto</strong> acompanhadas na fábrica.")
            texto_atrasos_html = "<br>".join(partes_atraso)
        else:
            texto_atrasos_html = "🟢 Nenhum pedido em aberto com previsão de faturamento vencida e nenhuma pilotagem pendente nesta carteira hoje."

        # 4. Oportunidades reais de Pronta Entrega (PE) direto da tabela estoque_pe
        try:
            pe_top = (
                sb.table("estoque_pe")
                .select("descricao, cor, quantidade_disponivel")
                .gt("quantidade_disponivel", 0)
                .order("quantidade_disponivel", desc=True)
                .limit(5)
                .execute()
                .data or []
            )
        except Exception:
            pe_top = []

        if pe_top:
            texto_pe_html = "<br>".join(
                f"• <strong>{_limpar_texto_pe(it.get('descricao') or '')}</strong> — Cor: {_limpar_texto_pe(it.get('cor') or '')} (<strong>{format_num(it.get('quantidade_disponivel'), 0)} m</strong> disponíveis)"
                for it in pe_top
            )
        else:
            texto_pe_html = "Consulte o portal para verificar os lotes atualizados de Pronta Entrega."

        corpo_html = f"""
        <div style="font-size: 14px; color: #334155; line-height: 1.6;">
          <p style="font-size: 15px; font-weight: 700; color: #0f172a; margin-top: 0;">
            Plano de ataque da manhã para acelerar suas vendas antes das 08h:
          </p>

          {bloco_ritmo_html}

          <!-- 2. Destravamento de Pedidos em Análise de Crédito (Bloqueados) -->
          <div style="margin: 20px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #b91c1c; text-transform: uppercase;">
              🚨 DESTRAVAMENTO DE PEDIDOS EM ANÁLISE DE CRÉDITO (BLOQUEADOS) — {total_bloq_qtd} retidos • {format_brl(total_bloq_val)}
            </h4>
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #fee2e2; border-radius: 6px; overflow: hidden;">
              <thead>
                <tr style="background: #b91c1c; color: #ffffff; font-size: 11px; text-transform: uppercase;">
                  <th style="padding: 8px 12px; text-align: left;">Pedido</th>
                  <th style="padding: 8px 12px; text-align: left;">Cliente</th>
                  <th style="padding: 8px 12px; text-align: right;">Valor Retido</th>
                  <th style="padding: 8px 12px; text-align: center;">Status</th>
                </tr>
              </thead>
              <tbody>{linhas_bloq}</tbody>
            </table>
          </div>

          <!-- 1. Prospecção & Prevenção -->
          <div style="margin: 20px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #0f172a; text-transform: uppercase;">
              🔍 PROSPECÇÃO & PREVENÇÃO: CLIENTES SEM PEDIDO HÁ 60+ DIAS COM CRÉDITO ATIVO
            </h4>
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #e2e8f0; border-radius: 6px; overflow: hidden;">
              <thead>
                <tr style="background: #1e293b; color: #ffffff; font-size: 11px; text-transform: uppercase;">
                  <th style="padding: 8px 12px; text-align: left;">Cliente da Carteira</th>
                  <th style="padding: 8px 12px; text-align: left;">Praça</th>
                  <th style="padding: 8px 12px; text-align: right;">Crédito Liberado</th>
                  <th style="padding: 8px 12px; text-align: center;">Diagnóstico Real</th>
                </tr>
              </thead>
              <tbody>{linhas_inativos}</tbody>
            </table>
          </div>

          <div style="background: #fff7ed; border-left: 4px solid #f97316; padding: 12px 16px; border-radius: 4px; margin: 16px 0;">
            <strong style="color: #9a3412; font-size: 13px;">⏱️ ATRASOS FABRIS & PILOTAGEM (PIL/OP):</strong>
            <p style="margin: 4px 0 0; color: #c2410c; font-size: 13px;">
              {texto_atrasos_html}
            </p>
          </div>

          <div style="background: #f0fdf4; border-left: 4px solid #10b981; padding: 12px 16px; border-radius: 4px; margin: 16px 0;">
            <strong style="color: #166534; font-size: 13px;">📦 TOP 5 MAIORES SALDOS EM PRONTA ENTREGA (PE) HOJE:</strong>
            <p style="margin: 4px 0 0; color: #15803d; font-size: 13px;">
              {texto_pe_html}
            </p>
          </div>
        </div>
        """
        resumo_texto = f"Diário Matinal ({rep_filtro_nome}): Vendido {format_num(total_fat_qtd, 0)}m ({atingimento_pct:.1f}%). Faltam {format_num(falta_vender_m, 0)}m."

    # ══════════════════════════════════════════════════════════════
    # FLUXO B: SEMANAL DE FECHAMENTO DO REPRESENTANTE (Sexta, 18h00)
    # ══════════════════════════════════════════════════════════════
    elif ciclo_tipo == "B":
        titulo_oficial = "Fechamento Semanal do Representante — Balanço & Pendências"
        badge_cor = "#d97706"
        badge_txt = "🏁 SEXTA-FEIRA • 18H00 • BALANÇO SEMANAL"

        peds_semana_rep = [
            p for p in pedidos_data
            if p.get("status") != "Canceled" and str(p.get("data_pedido") or "")[:10] >= data_7d_iso
        ]
        sem_ped_m = sum(float(p.get("quantidade_total") or 0) for p in peds_semana_rep)
        sem_ped_val = sum(float(p.get("valor_total") or 0) for p in peds_semana_rep)

        if rep_info:
            rc_sem = str(rep_info["codigo"])
            sem_m = float(por_rep_pedr.get(rc_sem, {}).get("sem_m") or 0.0)
            sem_val = float(por_rep_pedr.get(rc_sem, {}).get("sem_val") or 0.0)
            sem_nfs = int(por_rep_pedr.get(rc_sem, {}).get("sem_nfs") or 0)
        else:
            sem_m = sum(float(d.get("sem_m") or 0.0) for d in por_rep_pedr.values())
            sem_val = sum(float(d.get("sem_val") or 0.0) for d in por_rep_pedr.values())
            sem_nfs = sum(int(d.get("sem_nfs") or 0) for d in por_rep_pedr.values())

        # Reativações reais do representante no mês (60d+ sem compra -> comprou no mês)
        data_60d_antes_mes_b = (agora.replace(day=1) - timedelta(days=60)).strftime("%Y-%m-%d")
        hist_ant_b = {}
        comp_mes_b = {}
        for p in pedidos_data:
            if p.get("status") == "Canceled":
                continue
            cn = (p.get("cliente_nome") or "").strip()
            dt_p = str(p.get("data_pedido") or "")[:10]
            if not cn or not dt_p:
                continue
            if dt_p.startswith(prefixo_mes):
                comp_mes_b[cn] = comp_mes_b.get(cn, 0.0) + float(p.get("quantidade_total") or 0)
            elif dt_p > hist_ant_b.get(cn, ""):
                hist_ant_b[cn] = dt_p
        reativados_rep = [
            f"{cn} ({format_num(m_c, 0)} m)"
            for cn, m_c in comp_mes_b.items()
            if hist_ant_b.get(cn) and hist_ant_b[cn] <= data_60d_antes_mes_b
        ]
        txt_reativados_rep = (
            f"<strong>{len(reativados_rep)} cliente(s) reativado(s) no mês</strong> (estavam 60+ dias sem compra): {', '.join(reativados_rep[:5])}."
            if reativados_rep
            else "Nenhuma conta com 60+ dias de inatividade foi reativada ainda neste mês na carteira."
        )

        corpo_html = f"""
        <div style="font-size: 14px; color: #334155; line-height: 1.6;">
          <p style="font-size: 15px; font-weight: 700; color: #0f172a; margin-top: 0;">
            Resumo do desempenho da sua semana e prioridades para iniciar segunda-feira com força total:
          </p>

          {bloco_ritmo_html}

          <div style="background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 8px; padding: 14px 18px; margin: 16px 0;">
            <strong style="color: #1e40af; font-size: 13px;">📈 FECHAMENTO DOS ÚLTIMOS 7 DIAS ({data_7d_br} a {dia_str}):</strong>
            <p style="margin: 6px 0 0; color: #1e3a8a; font-size: 13px;">
              • <strong>Faturado (NFs emitidas):</strong> <strong>{format_num(sem_m, 0)} metros</strong> ({format_brl(sem_val)} em {sem_nfs} NF(s))<br>
              • <strong>Novos pedidos digitados:</strong> {len(peds_semana_rep)} pedido(s) somando <strong>{format_num(sem_ped_m, 0)} metros</strong> ({format_brl(sem_ped_val)}).
            </p>
          </div>

          <div style="background: #fff5f5; border: 1px solid #fecaca; border-radius: 8px; padding: 14px 18px; margin: 16px 0;">
            <strong style="color: #b91c1c; font-size: 13px;">🚨 DESTRAVAMENTO DE PEDIDOS EM ANÁLISE DE CRÉDITO (BLOQUEADOS):</strong>
            <p style="margin: 6px 0 0; color: #7f1d1d; font-size: 13px;">
              Você possui <strong>{total_bloq_qtd} pedido(s) retido(s)</strong> somando <strong>{format_brl(total_bloq_val)}</strong> aguardando liberação financeira para faturar já no início da próxima semana.
            </p>
          </div>

          <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px 18px; margin: 16px 0;">
            <strong style="color: #0f172a; font-size: 13px;">🔄 GIRO DE CLIENTES & REATIVAÇÕES REAIS:</strong>
            <p style="margin: 6px 0 0; color: #475569; font-size: 13px;">
              {txt_reativados_rep}
            </p>
          </div>
        </div>
        """
        resumo_texto = f"Fechamento Semanal ({rep_filtro_nome}): Vendido {format_num(total_fat_qtd, 0)}m ({atingimento_pct:.1f}%). Semana: {format_num(sem_m, 0)}m. Bloqueados: {total_bloq_qtd}."

    # ══════════════════════════════════════════════════════════════
    # FLUXO C: PANORAMA SEMANAL DO SUPERVISOR (Gilberto, Carol, Guilherme, Gabriel)
    # ══════════════════════════════════════════════════════════════
    elif ciclo_tipo == "C":
        sup_alvo = supervisor_nome or (rep_info.get("supervisor") if rep_info else None)
        titulo_sup = f"Supervisor {sup_alvo}" if sup_alvo else "Todos os Supervisores (Gilberto, Carol, Guilherme, Gabriel)"
        titulo_oficial = f"Panorama Semanal da Equipe — {titulo_sup}"
        badge_cor = "#7c3aed"
        badge_txt = "👔 GESTÃO SEMANAL • AÇÃO × REAÇÃO = RESULTADO"
        rep_filtro_nome = titulo_sup

        reps_equipe = [
            r for r in all_reps
            if (not sup_alvo or (r.get("supervisor") or "").lower() == sup_alvo.lower())
            and str(r.get("codigo")) != "999"
        ]
        cods_equipe = {str(r.get("codigo")) for r in reps_equipe}

        # Agregar fechamento oficial (PEDR037) por representante da equipe (mês corrente e últimos 7 dias)
        vendas_por_rep = {}
        eq_vend_7d_m = 0.0
        for rc_eq in cods_equipe:
            d_pedr = por_rep_pedr.get(rc_eq, {})
            m_mes = float(d_pedr.get("mes_m") or 0.0)
            v_mes = float(d_pedr.get("mes_val") or 0.0)
            q_nfs = int(d_pedr.get("mes_nfs") or 0)
            vendas_por_rep[rc_eq] = {"m": m_mes, "val": v_mes, "qtd": q_nfs}
            eq_vend_7d_m += float(d_pedr.get("sem_m") or 0.0)

        clientes_acionados_mes = set()
        for p in pedidos_mes_validos:
            rc = str(p.get("representante_codigo") or "")
            if not cods_equipe or rc in cods_equipe:
                cn_p = (p.get("cliente_nome") or "").strip().upper()
                if cn_p:
                    clientes_acionados_mes.add(cn_p)

        eq_exp_m = sum(float(r.get("meta") or 0) for r in reps_equipe) or 10000.0
        eq_vend_m = sum(v["m"] for v in vendas_por_rep.values())
        eq_vend_val = sum(v["val"] for v in vendas_por_rep.values())
        eq_rest_m = max(0.0, eq_exp_m - eq_vend_m)
        eq_vend_antes_7d_m = max(0.0, eq_vend_m - eq_vend_7d_m)
        eq_faltava_antes_m = max(0.0, eq_exp_m - eq_vend_antes_7d_m)
        eq_pct = (eq_vend_m / eq_exp_m * 100) if eq_exp_m > 0 else 0.0

        # Funil 100% Real (Auditável no Banco) de Ação x Reação = Resultado da Equipe
        data_60d_antes_mes_c = (agora.replace(day=1) - timedelta(days=60)).strftime("%Y-%m-%d")
        ult_antes_mes_eq = {}
        comp_mes_eq = {}
        for p in pedidos_data:
            if p.get("status") == "Canceled":
                continue
            rc = str(p.get("representante_codigo") or "")
            if cods_equipe and rc not in cods_equipe:
                continue
            cn = (p.get("cliente_nome") or "").strip().upper()
            dt_p = str(p.get("data_pedido") or "")[:10]
            if not cn or not dt_p:
                continue
            if dt_p.startswith(prefixo_mes):
                comp_mes_eq[cn] = comp_mes_eq.get(cn, 0.0) + float(p.get("quantidade_total") or 0)
            elif dt_p > ult_antes_mes_eq.get(cn, ""):
                ult_antes_mes_eq[cn] = dt_p

        # Inativos na entrada do mês (histórico de compra <= 60d antes do mês, ou cadastro com crédito sem compra nos 60d anteriores)
        inativos_entrada_mes = {cn for cn, ult in ult_antes_mes_eq.items() if ult <= data_60d_antes_mes_c}
        for c in clientes_data:
            rc = str(c.get("representante_codigo") or "")
            if cods_equipe and rc not in cods_equipe:
                continue
            cn = (c.get("razao_social") or "").strip().upper()
            if cn and float(c.get("limite_credito") or 0) > 0:
                ult = ult_antes_mes_eq.get(cn, "")
                if not ult or ult <= data_60d_antes_mes_c:
                    inativos_entrada_mes.add(cn)

        reativados_eq_nomes = [cn for cn in comp_mes_eq if cn in inativos_entrada_mes]
        reativados_eq_m = sum(comp_mes_eq[cn] for cn in reativados_eq_nomes)

        sugestoes_geradas = len(inativos_entrada_mes)
        acoes_aceitas = len(clientes_acionados_mes)
        vendas_convertidas = len(reativados_eq_nomes)
        base_bar = max(sugestoes_geradas, acoes_aceitas, 1)
        pct_bar_sug = int(min(100, round(sugestoes_geradas / base_bar * 100))) if sugestoes_geradas else 0
        pct_bar_ac = int(min(100, round(acoes_aceitas / base_bar * 100))) if acoes_aceitas else 0
        pct_conv = int(round((vendas_convertidas / sugestoes_geradas) * 100)) if sugestoes_geradas else 0
        pct_bar_conv = int(min(100, max(4 if vendas_convertidas > 0 else 0, round(vendas_convertidas / base_bar * 100))))

        # Ranking dos representantes da equipe
        linhas_eq = []
        reps_ordenados = sorted(
            reps_equipe,
            key=lambda r: vendas_por_rep.get(str(r.get("codigo")), {}).get("m", 0.0),
            reverse=True
        )
        for r in reps_ordenados[:15]:
            cod = str(r.get("codigo"))
            v = vendas_por_rep.get(cod, {"m": 0.0, "val": 0.0, "qtd": 0})
            exp_r = float(r.get("meta") or 10000.0)
            rest_r = max(0.0, exp_r - v["m"])
            pct_r = (v["m"] / exp_r * 100) if exp_r > 0 else 0.0
            cor_pct = "#059669" if pct_r >= 80 else "#d97706" if pct_r >= 40 else "#dc2626"
            linhas_eq.append(
                f"<tr style='border-bottom: 1px solid #e2e8f0; font-size: 12.5px;'>"
                f"<td style='padding: 8px 10px; font-weight: 700; color: #0f172a;'>#{cod} {_nome_rep(r)}</td>"
                f"<td style='padding: 8px 10px; text-align: right; color: #64748b;'>{format_num(exp_r, 0)} m</td>"
                f"<td style='padding: 8px 10px; text-align: right; font-weight: 700; color: #059669;'>{format_num(v['m'], 0)} m</td>"
                f"<td style='padding: 8px 10px; text-align: right; color: #dc2626;'>{format_num(rest_r, 0)} m</td>"
                f"<td style='padding: 8px 10px; text-align: right; font-weight: 700; color: {cor_pct};'>{pct_r:.1f}%</td>"
                f"</tr>"
            )

        # Bons clientes com baixa venda nos últimos meses (até 5 por representante)
        data_90d = (agora - timedelta(days=90)).strftime("%Y-%m-%d")
        cli_por_rep = {}
        for c in clientes_data:
            rc = str(c.get("representante_codigo") or "")
            cli_por_rep.setdefault(rc, []).append(c)

        hist_cli_rep = {}
        for p in pedidos_data:
            if p.get("status") == "Canceled":
                continue
            rc = str(p.get("representante_codigo") or "")
            if cods_equipe and rc not in cods_equipe:
                continue
            cn = (p.get("cliente_nome") or "").strip()
            if not cn:
                continue
            dt = str(p.get("data_pedido") or "")[:10]
            val = float(p.get("valor_total") or 0)
            qtd = float(p.get("quantidade_total") or 0)
            info = hist_cli_rep.setdefault(rc, {}).setdefault(cn, {
                "nome": cn, "hist_val": 0.0, "hist_m": 0.0,
                "rec_val": 0.0, "rec_m": 0.0, "ultima_data": "", "limite": 0.0
            })
            info["hist_val"] += val
            info["hist_m"] += qtd
            if dt >= data_90d:
                info["rec_val"] += val
                info["rec_m"] += qtd
            if dt > info["ultima_data"]:
                info["ultima_data"] = dt

        for rc, lista_c in cli_por_rep.items():
            for c in lista_c:
                cn = (c.get("razao_social") or "").strip()
                if not cn:
                    continue
                lim = float(c.get("limite_credito") or 0)
                if cn in hist_cli_rep.get(rc, {}):
                    hist_cli_rep[rc][cn]["limite"] = max(hist_cli_rep[rc][cn]["limite"], lim)
                elif lim >= 10000:
                    hist_cli_rep.setdefault(rc, {})[cn] = {
                        "nome": cn, "hist_val": 0.0, "hist_m": 0.0,
                        "rec_val": 0.0, "rec_m": 0.0, "ultima_data": "", "limite": lim
                    }

        blocos_clientes_rep = []
        for r in reps_ordenados[:15]:
            cod = str(r.get("codigo"))
            clientes_rep_dict = hist_cli_rep.get(cod, {})
            candidatos = [
                ci for ci in clientes_rep_dict.values()
                if (ci["hist_val"] >= 5000 or ci["limite"] >= 10000) and ci["rec_val"] <= (ci["hist_val"] * 0.25)
            ]
            # Ordenar por maior potencial histórico/crédito e menor compra recente
            candidatos.sort(key=lambda x: (x["rec_val"] == 0, x["hist_val"] + x["limite"]), reverse=True)
            top5 = candidatos[:5]
            if top5:
                itens_html = "".join([
                    f"<tr style='border-bottom: 1px solid #f1f5f9; font-size: 12px;'>"
                    f"<td style='padding: 6px 8px; font-weight: 600; color: #0f172a;'>{ci['nome']}</td>"
                    f"<td style='padding: 6px 8px; text-align: center; color: #64748b;'>{ci['ultima_data'][8:10] + '/' + ci['ultima_data'][5:7] + '/' + ci['ultima_data'][:4] if len(ci['ultima_data']) == 10 else 'Sem compra recente'}</td>"
                    f"<td style='padding: 6px 8px; text-align: right; color: #dc2626; font-weight: 700;'>{format_num(ci['rec_m'], 0)} m</td>"
                    f"<td style='padding: 6px 8px; text-align: right; color: #059669; font-weight: 600;'>{format_brl(ci['hist_val'] if ci['hist_val'] > 0 else ci['limite'])}</td>"
                    f"</tr>"
                    for ci in top5
                ])
                blocos_clientes_rep.append(
                    f"<div style='border: 1px solid #e2e8f0; border-radius: 8px; margin-bottom: 12px; overflow: hidden;'>"
                    f"<div style='background: #f8fafc; padding: 8px 12px; border-bottom: 1px solid #e2e8f0; font-size: 12.5px; font-weight: 800; color: #1e293b;'>"
                    f"👤 #{cod} {_nome_rep(r)} — <span style='color: #0284c7; font-weight: 600;'>Top {len(top5)} bons clientes p/ reativar</span>"
                    f"</div>"
                    f"<table style='width: 100%; border-collapse: collapse;'>"
                    f"<thead><tr style='background: #f1f5f9; color: #475569; font-size: 10.5px; text-transform: uppercase;'>"
                    f"<th style='padding: 5px 8px; text-align: left;'>Cliente</th>"
                    f"<th style='padding: 5px 8px; text-align: center;'>Último Pedido</th>"
                    f"<th style='padding: 5px 8px; text-align: right;'>Últ. 90d</th>"
                    f"<th style='padding: 5px 8px; text-align: right;'>Histórico / Limite</th>"
                    f"</tr></thead><tbody>{itens_html}</tbody></table></div>"
                )

        secao_bons_clientes_html = (
            f"<div style='margin: 20px 0;'>"
            f"<h4 style='margin: 0 0 10px; font-size: 13px; font-weight: 800; color: #0f172a; text-transform: uppercase;'>"
            f"🎯 BONS CLIENTES COM BAIXA VENDA NOS ÚLTIMOS MESES (ATÉ 5 POR REPRESENTANTE)"
            f"</h4>"
            f"{''.join(blocos_clientes_rep)}"
            f"</div>"
        ) if blocos_clientes_rep else ""

        corpo_html = f"""
        <div style="font-size: 14px; color: #334155; line-height: 1.6;">
          <p style="font-size: 15px; font-weight: 700; color: #0f172a; margin-top: 0;">
            Consolidação semanal da equipe ({len(reps_equipe)} representantes) — Expectativas, Ações da IA e Resultados:
          </p>

          <!-- Somatório da Equipe -->
          <div style="background: #0f172a; color: #ffffff; padding: 18px 20px; border-radius: 10px; margin: 16px 0;">
            <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-bottom: 1px solid rgba(255,255,255,0.14); padding-bottom: 8px; margin-bottom: 12px;">
              <tr>
                <td align="left" style="font-size: 12px; font-weight: 800; color: #c4b5fd; text-transform: uppercase;">
                  FECHAMENTO DA EQUIPE ({mes_str})
                </td>
                <td align="right" style="font-size: 13px; font-weight: 800; color: #34d399; white-space: nowrap; padding-left: 12px;">
                  {eq_pct:.1f}% Atingido
                </td>
              </tr>
            </table>
            <table width="100%" cellpadding="0" cellspacing="0" border="0">
              <tr>
                <td width="25%" valign="top" style="padding: 4px 8px 6px 0;">
                  <span style="font-size: 11px; color: #94a3b8; display: block;">Expectativa Total</span>
                  <strong style="font-size: 18px; color: #ffffff;">{format_num(eq_exp_m, 0)} m</strong>
                </td>
                <td width="25%" valign="top" style="padding: 4px 8px 6px 8px; border-left: 1px solid rgba(255,255,255,0.10);">
                  <span style="font-size: 11px; color: #94a3b8; display: block;">Fechamento Faturado</span>
                  <strong style="font-size: 18px; color: #34d399;">{format_num(eq_vend_m, 0)} m</strong>
                  <span style="font-size: 11px; color: #94a3b8; display: block;">{format_brl(eq_vend_val)}</span>
                </td>
                <td width="25%" valign="top" style="padding: 4px 8px 6px 8px; border-left: 1px solid rgba(255,255,255,0.10);">
                  <span style="font-size: 11px; color: #94a3b8; display: block;">Faltava na Sem. Passada</span>
                  <strong style="font-size: 18px; color: #cbd5e1;">{format_num(eq_faltava_antes_m, 0)} m</strong>
                </td>
                <td width="25%" valign="top" style="padding: 4px 0 6px 8px; border-left: 1px solid rgba(255,255,255,0.10);">
                  <span style="font-size: 11px; color: #94a3b8; display: block;">Falta Agora (Pós-Semana)</span>
                  <strong style="font-size: 18px; color: #f87171;">{format_num(eq_rest_m, 0)} m</strong>
                </td>
              </tr>
            </table>
            <div style="margin-top: 10px; padding-top: 8px; border-top: 1px dashed rgba(255,255,255,0.16); font-size: 11px; color: #cbd5e1;">
              📅 <strong>Período:</strong> {inicio_mes_br} até {dia_str} &nbsp;•&nbsp;
              🕒 <strong>Fechamento TOTVS:</strong> <span style="color: #38bdf8; font-weight: 700;">{fechamento_dados_str} (Brasília)</span>
            </div>
          </div>

          <!-- Gráfico Ação x Reação = Resultado (100% Dados Reais do Banco) -->
          <div style="background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 10px; padding: 18px 20px; margin: 18px 0;">
            <h4 style="margin: 0 0 12px; font-size: 13px; font-weight: 800; color: #1e1b4b; text-transform: uppercase;">
              📊 GRÁFICO: AÇÃO × REAÇÃO = RESULTADO (FUNIL REAL DE REATIVAÇÃO DA CARTEIRA)
            </h4>
            <div style="margin-bottom: 10px;">
              <div style="display: flex; justify-content: space-between; font-size: 12px; font-weight: 700; margin-bottom: 4px;">
                <span>1. Clientes Inativos (60d+) Mapeados na Equipe</span>
                <span style="color: #0284c7;">{sugestoes_geradas} contas mapeadas</span>
              </div>
              <div style="background: #e2e8f0; border-radius: 6px; height: 14px; overflow: hidden;">
                <div style="background: #0284c7; width: {pct_bar_sug}%; height: 100%;"></div>
              </div>
            </div>
            <div style="margin-bottom: 10px;">
              <div style="display: flex; justify-content: space-between; font-size: 12px; font-weight: 700; margin-bottom: 4px;">
                <span>2. Clientes Atendidos c/ Pedido Registrado no Mês</span>
                <span style="color: #7c3aed;">{acoes_aceitas} clientes compraram no mês</span>
              </div>
              <div style="background: #e2e8f0; border-radius: 6px; height: 14px; overflow: hidden;">
                <div style="background: #7c3aed; width: {pct_bar_ac}%; height: 100%;"></div>
              </div>
            </div>
            <div>
              <div style="display: flex; justify-content: space-between; font-size: 12px; font-weight: 700; margin-bottom: 4px;">
                <span>3. Contas Inativas (60d+) Efetivamente Reativadas</span>
                <span style="color: #059669;">{vendas_convertidas} reativadas ({pct_conv}%) • {format_num(reativados_eq_m, 0)} m</span>
              </div>
              <div style="background: #e2e8f0; border-radius: 6px; height: 14px; overflow: hidden;">
                <div style="background: #10b981; width: {pct_bar_conv}%; height: 100%;"></div>
              </div>
            </div>
            {f"<div style='margin-top: 10px; font-size: 11.5px; color: #065f46; background: #ecfdf5; padding: 7px 10px; border-radius: 6px;'><strong>Exemplos reativados no mês:</strong> {', '.join(reativados_eq_nomes[:5])}</div>" if reativados_eq_nomes else ""}
          </div>

          <!-- Tabela da Equipe -->
          <div style="margin: 18px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #0f172a; text-transform: uppercase;">
              👥 DESEMPENHO POR REPRESENTANTE DA EQUIPE
            </h4>
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #e2e8f0; border-radius: 6px; overflow: hidden;">
              <thead>
                <tr style="background: #1e293b; color: #ffffff; font-size: 11px; text-transform: uppercase;">
                  <th style="padding: 8px 10px; text-align: left;">Representante</th>
                  <th style="padding: 8px 10px; text-align: right;">Expectativa</th>
                  <th style="padding: 8px 10px; text-align: right;">Vendido</th>
                  <th style="padding: 8px 10px; text-align: right;">Restante</th>
                  <th style="padding: 8px 10px; text-align: right;">%</th>
                </tr>
              </thead>
              <tbody>{''.join(linhas_eq) or "<tr><td colspan='5' style='padding:12px;text-align:center;'>Sem representantes vinculados.</td></tr>"}</tbody>
            </table>
          </div>

          {secao_bons_clientes_html}

          <!-- Sugestão de Reunião + Giro de Inativos -->
          <div style="background: #f5f3ff; border-left: 4px solid #7c3aed; padding: 14px 18px; border-radius: 4px; margin: 16px 0;">
            <strong style="color: #5b21b6; font-size: 13px;">🗓️ SUGESTÃO DE PAUTA PARA REUNIÃO SEMANAL / QUINZENAL:</strong>
            <p style="margin: 6px 0 0; color: #4c1d95; font-size: 13px;">
              • Alinhar os representantes com menor atingimento para atacar clientes sem pedido há mais de 60 dias.<br>
              • Priorizar o giro de Pronta Entrega (PE) e destravar pedidos em análise de crédito junto ao financeiro.
            </p>
          </div>
        </div>
        """
        resumo_texto = f"Panorama Supervisor ({titulo_sup}): Equipe vendeu {format_num(eq_vend_m, 0)}m de {format_num(eq_exp_m, 0)}m ({eq_pct:.1f}%). Faltam {format_num(eq_rest_m, 0)}m."

    # ══════════════════════════════════════════════════════════════
    # FLUXO D: RELATÓRIO EXECUTIVO DA DIRETORIA COMERCIAL — GILBERTO (Dias 15 e último dia útil, 18h00)
    # ══════════════════════════════════════════════════════════════
    else:
        titulo_oficial = "Relatório Executivo da Diretoria Comercial — Designtex"
        badge_cor = "#0f172a"
        badge_txt = "👔 DIRETORIA COMERCIAL • DIAS 15 E ÚLTIMO DIA ÚTIL • 18H00"
        rep_filtro_nome = "Diretor Comercial Gilberto (gilberto.dtx@uol.com.br)"
        rep_supervisor = "Diretoria Executiva"

        # Consolidado por representante ordenado por quem mais faturou (Regra Oficial PEDR037)
        vendas_rep = {}
        for rc_d, d_pedr in por_rep_pedr.items():
            vendas_rep[rc_d] = {
                "m": float(d_pedr.get("mes_m") or 0.0),
                "val": float(d_pedr.get("mes_val") or 0.0),
                "qtd": int(d_pedr.get("mes_nfs") or 0),
            }

        lista_ranking = []
        for r in all_reps:
            cod = str(r.get("codigo"))
            if cod == "999":
                continue
            v = vendas_rep.get(cod, {"m": 0.0, "val": 0.0, "qtd": 0})
            exp_r = float(r.get("meta") or 10000.0)
            lista_ranking.append({
                "codigo": cod,
                "nome": _nome_rep(r),
                "supervisor": r.get("supervisor") or "Geral",
                "exp_m": exp_r,
                "vend_m": v["m"],
                "vend_val": v["val"],
                "pct": (v["m"] / exp_r * 100) if exp_r > 0 else 0.0,
            })
        lista_ranking.sort(key=lambda x: x["vend_m"], reverse=True)

        # Consolidado por Supervisor
        sup_totais = {}
        for item in lista_ranking:
            s = item["supervisor"]
            st = sup_totais.setdefault(s, {"exp_m": 0.0, "vend_m": 0.0, "vend_val": 0.0, "reps": 0})
            st["exp_m"] += item["exp_m"]
            st["vend_m"] += item["vend_m"]
            st["vend_val"] += item["vend_val"]
            st["reps"] += 1

        linhas_sup = "".join([
            f"<tr style='border-bottom: 1px solid #e2e8f0; font-size: 13px;'>"
            f"<td style='padding: 8px 12px; font-weight: 700; color: #0f172a;'>{s} ({d['reps']} reps)</td>"
            f"<td style='padding: 8px 12px; text-align: right; color: #64748b;'>{format_num(d['exp_m'], 0)} m</td>"
            f"<td style='padding: 8px 12px; text-align: right; font-weight: 700; color: #059669;'>{format_num(d['vend_m'], 0)} m</td>"
            f"<td style='padding: 8px 12px; text-align: right; color: #0f172a;'>{format_brl(d['vend_val'])}</td>"
            f"<td style='padding: 8px 12px; text-align: right; font-weight: 700; color: #0284c7;'>{(d['vend_m'] / d['exp_m'] * 100) if d['exp_m'] else 0:.1f}%</td>"
            f"</tr>"
            for s, d in sorted(sup_totais.items(), key=lambda kv: kv[1]["vend_m"], reverse=True)
        ])

        linhas_ranking = "".join([
            f"<tr style='border-bottom: 1px solid #e2e8f0; font-size: 12px;'>"
            f"<td style='padding: 7px 10px; font-weight: 800; color: #64748b;'>{idx}º</td>"
            f"<td style='padding: 7px 10px; font-weight: 700; color: #0f172a;'>#{x['codigo']} {x['nome']}</td>"
            f"<td style='padding: 7px 10px; color: #64748b;'>{x['supervisor']}</td>"
            f"<td style='padding: 7px 10px; text-align: right; color: #64748b;'>{format_num(x['exp_m'], 0)} m</td>"
            f"<td style='padding: 7px 10px; text-align: right; font-weight: 700; color: #059669;'>{format_num(x['vend_m'], 0)} m</td>"
            f"<td style='padding: 7px 10px; text-align: right; color: #0f172a;'>{format_brl(x['vend_val'])}</td>"
            f"<td style='padding: 7px 10px; text-align: right; font-weight: 700; color: #0284c7;'>{x['pct']:.1f}%</td>"
            f"</tr>"
            for idx, x in enumerate(lista_ranking[:25], start=1)
        ])

        # ── Mix por Modalidade no Mês (Programação, Exclusivos, Pronta Entrega, Pilotagens) ──
        prog_m, prog_qtd = 0.0, 0
        exc_m, exc_qtd = 0.0, 0
        pe_m, pe_qtd = 0.0, 0
        pil_qtd, pil_m = 0, 0.0
        pil_artigos = {}

        artigos_mes = {}
        for p in pedidos_mes_validos:
            lote = str(p.get("lote_pedido") or "").strip().upper()
            qtd_p = float(p.get("quantidade_total") or 0)
            itens = p.get("items_json") or []

            if lote == "PIL":
                pil_qtd += 1
                pil_m += qtd_p
                for it in itens:
                    art_nome = (it.get("referenceName") or it.get("name") or "Artigo não informado").strip()
                    pil_artigos[art_nome] = pil_artigos.get(art_nome, 0) + 1
            elif lote == "PE":
                pe_m += qtd_p
                pe_qtd += 1
            elif lote == "EXC":
                exc_m += qtd_p
                exc_qtd += 1
            else:
                prog_m += qtd_p
                prog_qtd += 1

            for it in itens:
                art_nome = (it.get("referenceName") or it.get("name") or "").strip()
                if not art_nome:
                    continue
                q_it = float(it.get("quantity") or 0)
                v_it = q_it * float(it.get("price") or 0)
                a = artigos_mes.setdefault(art_nome, {"m": 0.0, "val": 0.0})
                a["m"] += q_it
                a["val"] += v_it

        top_artigos_mes = sorted(artigos_mes.items(), key=lambda kv: kv[1]["m"], reverse=True)[:10]

        # ── Artigos Mais Vendidos no Último Trimestre (90 dias) ──
        data_90d_dir = (agora - timedelta(days=90)).strftime("%Y-%m-%d")
        artigos_trim = {}
        for p in pedidos_data:
            if p.get("status") == "Canceled":
                continue
            dt = str(p.get("data_pedido") or "")[:10]
            if dt < data_90d_dir:
                continue
            for it in (p.get("items_json") or []):
                art_nome = (it.get("referenceName") or it.get("name") or "").strip()
                if not art_nome:
                    continue
                q_it = float(it.get("quantity") or 0)
                v_it = q_it * float(it.get("price") or 0)
                a = artigos_trim.setdefault(art_nome, {"m": 0.0, "val": 0.0})
                a["m"] += q_it
                a["val"] += v_it

        top_artigos_trim = sorted(artigos_trim.items(), key=lambda kv: kv[1]["m"], reverse=True)[:10]

        # ── Clientes que não compravam há muito tempo (60d+) e compraram neste mês ──
        data_60d_antes_mes = (agora.replace(day=1) - timedelta(days=60)).strftime("%Y-%m-%d")
        compras_cli_hist = {}
        compras_cli_mes = {}
        for p in pedidos_data:
            if p.get("status") == "Canceled":
                continue
            cn = (p.get("cliente_nome") or "").strip()
            dt = str(p.get("data_pedido") or "")[:10]
            if not cn or not dt:
                continue
            if dt.startswith(prefixo_mes):
                cm = compras_cli_mes.setdefault(cn, {"m": 0.0, "val": 0.0, "rep": p.get("representante_codigo")})
                cm["m"] += float(p.get("quantidade_total") or 0)
                cm["val"] += float(p.get("valor_total") or 0)
            else:
                if dt > compras_cli_hist.get(cn, ""):
                    compras_cli_hist[cn] = dt

        clientes_reativados = []
        for cn, cm in compras_cli_mes.items():
            ult = compras_cli_hist.get(cn, "")
            if ult and ult <= data_60d_antes_mes:
                clientes_reativados.append({
                    "nome": cn,
                    "ultima_antes": ult,
                    "m": cm["m"],
                    "val": cm["val"],
                    "rep": _nome_rep(rep_map.get(str(cm["rep"])))
                })
        clientes_reativados.sort(key=lambda x: x["m"], reverse=True)

        # ── Comparativo Mês Anterior (MoM - Regra Oficial PEDR037) & Cancelamentos do Mês ──
        mes_ant_m = sum(float(d.get("ant_m") or 0.0) for d in por_rep_pedr.values())
        mes_ant_val = sum(float(d.get("ant_val") or 0.0) for d in por_rep_pedr.values())
        var_mom_pct = ((total_fat_qtd - mes_ant_m) / mes_ant_m * 100) if mes_ant_m > 0 else 0.0

        cancelados_mes = [p for p in pedidos_mes if p.get("status") == "Canceled"]
        canc_qtd = len(cancelados_mes)
        canc_val = sum(float(p.get("valor_total") or 0) for p in cancelados_mes)
        canc_m = sum(float(p.get("quantidade_total") or 0) for p in cancelados_mes)

        linhas_art_mes = "".join([
            f"<tr style='border-bottom: 1px solid #e2e8f0; font-size: 12px;'>"
            f"<td style='padding: 6px 10px; font-weight: 700; color: #64748b;'>{i}º</td>"
            f"<td style='padding: 6px 10px; font-weight: 600; color: #0f172a;'>{nome}</td>"
            f"<td style='padding: 6px 10px; text-align: right; font-weight: 700; color: #059669;'>{format_num(d['m'], 0)} m</td>"
            f"<td style='padding: 6px 10px; text-align: right; color: #475569;'>{format_brl(d['val'])}</td>"
            f"</tr>"
            for i, (nome, d) in enumerate(top_artigos_mes, start=1)
        ]) or "<tr><td colspan='4' style='padding:10px;text-align:center;color:#64748b;'>Sem itens registrados no mês.</td></tr>"

        linhas_art_trim = "".join([
            f"<tr style='border-bottom: 1px solid #e2e8f0; font-size: 12px;'>"
            f"<td style='padding: 6px 10px; font-weight: 700; color: #64748b;'>{i}º</td>"
            f"<td style='padding: 6px 10px; font-weight: 600; color: #0f172a;'>{nome}</td>"
            f"<td style='padding: 6px 10px; text-align: right; font-weight: 700; color: #0284c7;'>{format_num(d['m'], 0)} m</td>"
            f"<td style='padding: 6px 10px; text-align: right; color: #475569;'>{format_brl(d['val'])}</td>"
            f"</tr>"
            for i, (nome, d) in enumerate(top_artigos_trim, start=1)
        ]) or "<tr><td colspan='4' style='padding:10px;text-align:center;color:#64748b;'>Sem itens registrados no trimestre.</td></tr>"

        linhas_reativados = "".join([
            f"<tr style='border-bottom: 1px solid #e2e8f0; font-size: 12px;'>"
            f"<td style='padding: 6px 10px; font-weight: 600; color: #0f172a;'>{c['nome']}</td>"
            f"<td style='padding: 6px 10px; color: #64748b;'>{c['rep']}</td>"
            f"<td style='padding: 6px 10px; text-align: center; color: #64748b;'>{c['ultima_antes'][8:10]}/{c['ultima_antes'][5:7]}/{c['ultima_antes'][:4]}</td>"
            f"<td style='padding: 6px 10px; text-align: right; font-weight: 700; color: #059669;'>{format_num(c['m'], 0)} m ({format_brl(c['val'])})</td>"
            f"</tr>"
            for c in clientes_reativados[:10]
        ]) or "<tr><td colspan='4' style='padding:10px;text-align:center;color:#64748b;'>Nenhuma reativação (60d+) registrada neste mês até o momento.</td></tr>"

        lista_pil_artigos_txt = ", ".join([f"{art} ({qtd}x)" for art, qtd in sorted(pil_artigos.items(), key=lambda x: x[1], reverse=True)[:10]]) or "Nenhum artigo de pilotagem registrado no mês."

        # ── 1. Taxa de Conversão de Pilotagens (PIL 90d -> Pedido Comercial) ──
        pils_90d = [
            p for p in pedidos_data
            if p.get("status") != "Canceled"
            and str(p.get("lote_pedido") or "").strip().upper() == "PIL"
            and str(p.get("data_pedido") or "")[:10] >= data_90d_dir
            and not str(p.get("data_pedido") or "").startswith(prefixo_mes)
        ]
        pil_convertidas = 0
        for pil_p in pils_90d:
            cn_pil = (pil_p.get("cliente_nome") or "").strip()
            dt_pil = str(pil_p.get("data_pedido") or "")[:10]
            converteu = any(
                (p.get("cliente_nome") or "").strip() == cn_pil
                and str(p.get("lote_pedido") or "").strip().upper() != "PIL"
                and str(p.get("data_pedido") or "")[:10] > dt_pil
                and p.get("status") != "Canceled"
                for p in pedidos_data
            )
            if converteu:
                pil_convertidas += 1
        pil_ant_qtd = len(pils_90d)
        conv_pil_pct = (pil_convertidas / pil_ant_qtd * 100) if pil_ant_qtd > 0 else 0.0

        # ── 2. Concentração de Carteira (Top 10 Clientes no Mês) ──
        cli_mes_m = {}
        for p in pedidos_mes_validos:
            cn = (p.get("cliente_nome") or "").strip()
            if cn:
                cli_mes_m[cn] = cli_mes_m.get(cn, 0.0) + float(p.get("quantidade_total") or 0)
        top10_cli_m = sum(sorted(cli_mes_m.values(), reverse=True)[:10])
        top10_cli_pct = (top10_cli_m / total_fat_qtd * 100) if total_fat_qtd > 0 else 0.0

        # ── 3. Vendas por Região / Estado (UF) no Mês (Regra Oficial PEDR037) ──
        vendas_uf = por_uf_pedr
        linhas_uf = "".join([
            f"<tr style='border-bottom: 1px solid #e2e8f0; font-size: 12px;'>"
            f"<td style='padding: 6px 10px; font-weight: 700; color: #0f172a;'>{uf}</td>"
            f"<td style='padding: 6px 10px; text-align: right; color: #64748b;'>{d['qtd']}</td>"
            f"<td style='padding: 6px 10px; text-align: right; font-weight: 700; color: #0284c7;'>{format_num(d['m'], 0)} m</td>"
            f"<td style='padding: 6px 10px; text-align: right; color: #475569;'>{format_brl(d['val'])}</td>"
            f"</tr>"
            for uf, d in sorted(vendas_uf.items(), key=lambda kv: kv[1]["m"], reverse=True)[:8]
        ]) or "<tr><td colspan='4' style='padding:10px;text-align:center;color:#64748b;'>Sem dados de UF no mês.</td></tr>"

        # ── 4. Representantes com Queda Brusca vs Média do Trimestre Anterior (Regra PEDR037) ──
        vendas_trim_rep = {rc_t: float(d.get("trim_m") or 0.0) for rc_t, d in por_rep_pedr.items()}

        quedas_rep = []
        for item in lista_ranking:
            media_trim_m = vendas_trim_rep.get(item["codigo"], 0.0) / 3.0
            if media_trim_m >= 1000.0 and item["vend_m"] < media_trim_m * 0.7:
                queda_pct = ((item["vend_m"] - media_trim_m) / media_trim_m) * 100
                quedas_rep.append({
                    "codigo": item["codigo"],
                    "nome": item["nome"],
                    "supervisor": item["supervisor"],
                    "media_trim": media_trim_m,
                    "atual": item["vend_m"],
                    "queda_pct": queda_pct,
                })
        quedas_rep.sort(key=lambda x: x["queda_pct"])
        linhas_queda_reps = "".join([
            f"<tr style='border-bottom: 1px solid #fee2e2; font-size: 12px; background: #fff5f5;'>"
            f"<td style='padding: 6px 10px; font-weight: 700; color: #0f172a;'>#{q['codigo']} {q['nome']}</td>"
            f"<td style='padding: 6px 10px; color: #64748b;'>{q['supervisor']}</td>"
            f"<td style='padding: 6px 10px; text-align: right; color: #64748b;'>{format_num(q['media_trim'], 0)} m/mês</td>"
            f"<td style='padding: 6px 10px; text-align: right; font-weight: 700; color: #dc2626;'>{format_num(q['atual'], 0)} m ({q['queda_pct']:.0f}%)</td>"
            f"</tr>"
            for q in quedas_rep[:5]
        ]) or "<tr><td colspan='4' style='padding:10px;text-align:center;color:#059669;'>🟢 Nenhum representante com queda brusca relevante no mês.</td></tr>"

        # ── 5. Pedidos em Atraso de Entrega (Fábrica vs Previsão) ──
        hoje_iso = agora.strftime("%Y-%m-%d")
        atrasados_fab = [
            p for p in pedidos_data
            if p.get("status") in ("InProgress", "Open")
            and (str(p.get("previsao_faturamento") or p.get("data_entrega_prev") or "")[:10] not in ("", "None"))
            and str(p.get("previsao_faturamento") or p.get("data_entrega_prev") or "")[:10] < hoje_iso
        ]
        atraso_qtd = len(atrasados_fab)
        atraso_m = sum(float(p.get("quantidade_total") or 0) for p in atrasados_fab)
        atraso_val = sum(float(p.get("valor_total") or 0) for p in atrasados_fab)

        corpo_html = f"""
        <div style="font-size: 14px; color: #334155; line-height: 1.6;">
          <p style="font-size: 15px; font-weight: 700; color: #0f172a; margin-top: 0;">
            Resumo Executivo Geral da Designtex Tecidos ({mes_str}) — Expectativa × Realizado e Ranking Comercial:
          </p>

          {bloco_ritmo_html}

          <!-- Mix de Vendas por Modalidade no Mês -->
          <div style="margin: 18px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #0f172a; text-transform: uppercase;">
              📦 MIX DE VENDAS NO MÊS POR MODALIDADE
            </h4>
            <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 10px;">
              <div style="background: #f8fafc; border: 1px solid #cbd5e1; padding: 12px; border-radius: 8px;">
                <span style="font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Programação</span>
                <strong style="font-size: 18px; color: #0f172a; display: block; margin-top: 3px;">{format_num(prog_m, 0)} m</strong>
                <span style="font-size: 11px; color: #64748b;">{prog_qtd} pedidos</span>
              </div>
              <div style="background: #f0fdf4; border: 1px solid #bbf7d0; padding: 12px; border-radius: 8px;">
                <span style="font-size: 11px; color: #166534; font-weight: 700; text-transform: uppercase;">Pronta Entrega (PE)</span>
                <strong style="font-size: 18px; color: #059669; display: block; margin-top: 3px;">{format_num(pe_m, 0)} m</strong>
                <span style="font-size: 11px; color: #15803d;">{pe_qtd} pedidos</span>
              </div>
              <div style="background: #eff6ff; border: 1px solid #bfdbfe; padding: 12px; border-radius: 8px;">
                <span style="font-size: 11px; color: #1e40af; font-weight: 700; text-transform: uppercase;">Exclusivos (EXC)</span>
                <strong style="font-size: 18px; color: #0284c7; display: block; margin-top: 3px;">{format_num(exc_m, 0)} m</strong>
                <span style="font-size: 11px; color: #1d4ed8;">{exc_qtd} pedidos</span>
              </div>
              <div style="background: #faf5ff; border: 1px solid #e9d5ff; padding: 12px; border-radius: 8px;">
                <span style="font-size: 11px; color: #6b21a8; font-weight: 700; text-transform: uppercase;">Pilotagens (PIL)</span>
                <strong style="font-size: 18px; color: #7c3aed; display: block; margin-top: 3px;">{pil_qtd} pedidos</strong>
                <span style="font-size: 11px; color: #6b21a8;">{format_num(pil_m, 0)} metros</span>
              </div>
            </div>
            <div style="background: #faf5ff; border-left: 4px solid #7c3aed; padding: 8px 12px; border-radius: 4px; margin-top: 8px; font-size: 12px; color: #4c1d95;">
              <strong>Artigos em Pilotagem no Mês:</strong> {lista_pil_artigos_txt}
            </div>
          </div>

          <!-- Comparativo Mês Anterior, Cancelamentos e Análise de Crédito -->
          <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin: 16px 0;">
            <div style="background: #f8fafc; border: 1px solid #e2e8f0; padding: 12px 14px; border-radius: 8px;">
              <span style="font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Comparativo vs Mês Anterior</span>
              <strong style="font-size: 17px; color: {'#059669' if var_mom_pct >= 0 else '#dc2626'}; display: block; margin-top: 3px;">{'+' if var_mom_pct >= 0 else ''}{var_mom_pct:.1f}%</strong>
              <span style="font-size: 11px; color: #64748b;">Mês ant.: {format_num(mes_ant_m, 0)} m ({format_brl(mes_ant_val)})</span>
            </div>
            <div style="background: #fff5f5; border: 1px solid #fecaca; padding: 12px 14px; border-radius: 8px;">
              <span style="font-size: 11px; color: #b91c1c; font-weight: 700; text-transform: uppercase;">Análise de Crédito (Bloqueados)</span>
              <strong style="font-size: 17px; color: #b91c1c; display: block; margin-top: 3px;">{format_brl(total_bloq_val)}</strong>
              <span style="font-size: 11px; color: #7f1d1d;">{total_bloq_qtd} pedidos bloqueados</span>
            </div>
            <div style="background: #fffbeb; border: 1px solid #fde68a; padding: 12px 14px; border-radius: 8px;">
              <span style="font-size: 11px; color: #92400e; font-weight: 700; text-transform: uppercase;">Cancelamentos no Mês</span>
              <strong style="font-size: 17px; color: #b45309; display: block; margin-top: 3px;">{canc_qtd} pedidos ({format_num(canc_m, 0)} m)</strong>
              <span style="font-size: 11px; color: #92400e;">{format_brl(canc_val)}</span>
            </div>
            <div style="background: #faf5ff; border: 1px solid #e9d5ff; padding: 12px 14px; border-radius: 8px;">
              <span style="font-size: 11px; color: #6b21a8; font-weight: 700; text-transform: uppercase;">Conversão Pilotagens (90d)</span>
              <strong style="font-size: 17px; color: #7c3aed; display: block; margin-top: 3px;">{conv_pil_pct:.1f}%</strong>
              <span style="font-size: 11px; color: #6b21a8;">{pil_convertidas} de {pil_ant_qtd} viraram pedido</span>
            </div>
            <div style="background: #f0f9ff; border: 1px solid #bae6fd; padding: 12px 14px; border-radius: 8px;">
              <span style="font-size: 11px; color: #0369a1; font-weight: 700; text-transform: uppercase;">Concentração Top 10 Clientes</span>
              <strong style="font-size: 17px; color: #0284c7; display: block; margin-top: 3px;">{top10_cli_pct:.1f}%</strong>
              <span style="font-size: 11px; color: #0369a1;">{format_num(top10_cli_m, 0)} m nos 10 maiores</span>
            </div>
            <div style="background: #fff7ed; border: 1px solid #fed7aa; padding: 12px 14px; border-radius: 8px;">
              <span style="font-size: 11px; color: #9a3412; font-weight: 700; text-transform: uppercase;">Atrasos Entrega (Fábrica)</span>
              <strong style="font-size: 17px; color: #c2410c; display: block; margin-top: 3px;">{atraso_qtd} pedidos ({format_num(atraso_m, 0)} m)</strong>
              <span style="font-size: 11px; color: #9a3412;">{format_brl(atraso_val)} pendente</span>
            </div>
          </div>

          <!-- Consolidado por Supervisor -->
          <div style="margin: 20px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #0f172a; text-transform: uppercase;">
              👔 RESULTADO POR SUPERVISOR
            </h4>
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden;">
              <thead>
                <tr style="background: #1e293b; color: #ffffff; font-size: 11px; text-transform: uppercase;">
                  <th style="padding: 8px 12px; text-align: left;">Supervisor</th>
                  <th style="padding: 8px 12px; text-align: right;">Expectativa</th>
                  <th style="padding: 8px 12px; text-align: right;">Vendido (m)</th>
                  <th style="padding: 8px 12px; text-align: right;">Valor (R$)</th>
                  <th style="padding: 8px 12px; text-align: right;">%</th>
                </tr>
              </thead>
              <tbody>{linhas_sup}</tbody>
            </table>
          </div>

          <!-- Ranking Geral por Quem Mais Vendeu -->
          <div style="margin: 20px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #0f172a; text-transform: uppercase;">
              🏆 RANKING GERAL DE REPRESENTANTES (ORDENADO POR QUEM MAIS VENDEU)
            </h4>
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden;">
              <thead>
                <tr style="background: #0f172a; color: #ffffff; font-size: 11px; text-transform: uppercase;">
                  <th style="padding: 8px 10px; text-align: left;">#</th>
                  <th style="padding: 8px 10px; text-align: left;">Representante</th>
                  <th style="padding: 8px 10px; text-align: left;">Sup.</th>
                  <th style="padding: 8px 10px; text-align: right;">Expectativa</th>
                  <th style="padding: 8px 10px; text-align: right;">Vendido (m)</th>
                  <th style="padding: 8px 10px; text-align: right;">Valor (R$)</th>
                  <th style="padding: 8px 10px; text-align: right;">%</th>
                </tr>
              </thead>
              <tbody>{linhas_ranking}</tbody>
            </table>
          </div>

          <!-- Clientes que Não Compravam Há Muito Tempo e Compraram Neste Mês -->
          <div style="margin: 20px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #059669; text-transform: uppercase;">
              🔄 CLIENTES REATIVADOS NO MÊS (60+ DIAS SEM COMPRAR QUE VOLTARAM A COMPRAR) — {len(clientes_reativados)} clientes
            </h4>
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden;">
              <thead>
                <tr style="background: #065f46; color: #ffffff; font-size: 11px; text-transform: uppercase;">
                  <th style="padding: 8px 10px; text-align: left;">Cliente</th>
                  <th style="padding: 8px 10px; text-align: left;">Representante</th>
                  <th style="padding: 8px 10px; text-align: center;">Compra Anterior</th>
                  <th style="padding: 8px 10px; text-align: right;">Comprou no Mês</th>
                </tr>
              </thead>
              <tbody>{linhas_reativados}</tbody>
            </table>
          </div>

          <!-- Top 10 Artigos Mais Vendidos no Mês -->
          <div style="margin: 20px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #0f172a; text-transform: uppercase;">
              🧵 TOP 10 ARTIGOS MAIS VENDIDOS DO MÊS ({mes_str})
            </h4>
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden;">
              <thead>
                <tr style="background: #1e293b; color: #ffffff; font-size: 11px; text-transform: uppercase;">
                  <th style="padding: 7px 10px; text-align: left;">#</th>
                  <th style="padding: 7px 10px; text-align: left;">Artigo</th>
                  <th style="padding: 7px 10px; text-align: right;">Metragem</th>
                  <th style="padding: 7px 10px; text-align: right;">Valor</th>
                </tr>
              </thead>
              <tbody>{linhas_art_mes}</tbody>
            </table>
          </div>

          <!-- Top 10 Artigos Mais Vendidos no Último Trimestre -->
          <div style="margin: 20px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #0284c7; text-transform: uppercase;">
              📈 TOP 10 ARTIGOS MAIS VENDIDOS NO ÚLTIMO TRIMESTRE (90 DIAS)
            </h4>
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden;">
              <thead>
                <tr style="background: #0369a1; color: #ffffff; font-size: 11px; text-transform: uppercase;">
                  <th style="padding: 7px 10px; text-align: left;">#</th>
                  <th style="padding: 7px 10px; text-align: left;">Artigo</th>
                  <th style="padding: 7px 10px; text-align: right;">Metragem</th>
                  <th style="padding: 7px 10px; text-align: right;">Valor</th>
                </tr>
              </thead>
              <tbody>{linhas_art_trim}</tbody>
            </table>
          </div>

          <!-- Vendas por Região / Estado (UF) -->
          <div style="margin: 20px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #0f172a; text-transform: uppercase;">
              🗺️ VENDAS POR REGIÃO / ESTADO (UF) NO MÊS
            </h4>
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden;">
              <thead>
                <tr style="background: #1e293b; color: #ffffff; font-size: 11px; text-transform: uppercase;">
                  <th style="padding: 7px 10px; text-align: left;">UF</th>
                  <th style="padding: 7px 10px; text-align: right;">Pedidos</th>
                  <th style="padding: 7px 10px; text-align: right;">Metragem</th>
                  <th style="padding: 7px 10px; text-align: right;">Valor</th>
                </tr>
              </thead>
              <tbody>{linhas_uf}</tbody>
            </table>
          </div>

          <!-- Alerta: Representantes com Queda Brusca vs Trimestre Anterior -->
          <div style="margin: 20px 0;">
            <h4 style="margin: 0 0 8px; font-size: 13px; font-weight: 800; color: #b91c1c; text-transform: uppercase;">
              ⚠️ ALERTA PREVENTIVO: REPRESENTANTES COM QUEDA VS MÉDIA DO TRIMESTRE ANTERIOR
            </h4>
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #fecaca; border-radius: 6px; overflow: hidden;">
              <thead>
                <tr style="background: #b91c1c; color: #ffffff; font-size: 11px; text-transform: uppercase;">
                  <th style="padding: 7px 10px; text-align: left;">Representante</th>
                  <th style="padding: 7px 10px; text-align: left;">Supervisor</th>
                  <th style="padding: 7px 10px; text-align: right;">Média Trim.</th>
                  <th style="padding: 7px 10px; text-align: right;">Mês Atual / Queda</th>
                </tr>
              </thead>
              <tbody>{linhas_queda_reps}</tbody>
            </table>
          </div>
        </div>
        """
        resumo_texto = f"Executivo Diretoria ({mes_str}): Vendido {format_num(total_fat_qtd, 0)}m ({format_brl(total_fat_val)}) — {atingimento_pct:.1f}% da expectativa."

    # ══════════════════════════════════════════════════════════════
    # CABEÇALHO CORPORATIVO DESIGNTEX
    # ══════════════════════════════════════════════════════════════
    html_template_final = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 680px; margin: 0 auto; background: #ffffff; border: 1px solid #cbd5e1; border-radius: 12px; overflow: hidden; box-shadow: 0 4px 16px rgba(0,0,0,0.08);">
      
      <!-- Topo Oficial Designtex -->
      <div style="background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); padding: 22px 28px; color: #ffffff;">
        <span style="display: inline-block; background: {badge_cor}; color: #ffffff; font-size: 11px; font-weight: 800; text-transform: uppercase; padding: 4px 10px; border-radius: 9999px; letter-spacing: 0.5px; margin-bottom: 8px;">
          {badge_txt}
        </span>
        <h2 style="margin: 0; font-size: 18px; font-weight: 700; color: #ffffff; letter-spacing: -0.3px;">{titulo_oficial}</h2>
        <p style="margin: 5px 0 0; font-size: 13px; color: #94a3b8;">Inteligência Comercial Designtex</p>
      </div>

      <!-- Tag de Identificação + Data e Horário de Fechamento dos Dados -->
      <div style="background: #f1f5f9; border-bottom: 1px solid #e2e8f0; padding: 12px 28px;">
        <table width="100%" cellpadding="0" cellspacing="0" border="0">
          <tr>
            <td align="left" valign="top">
              <span style="font-size: 11px; color: #64748b; font-weight: 600; text-transform: uppercase;">Destinatário / Escopo:</span>
              <strong style="display: block; font-size: 13px; color: #0f172a;">{rep_filtro_nome}</strong>
            </td>
            <td align="right" valign="top">
              <span style="font-size: 11px; color: #64748b; font-weight: 600; text-transform: uppercase;">Supervisor:</span>
              <span style="display: block; font-size: 13px; color: #0284c7; font-weight: 700;">{rep_supervisor}</span>
            </td>
          </tr>
        </table>
        <div style="margin-top: 8px; padding-top: 8px; border-top: 1px solid #e2e8f0; font-size: 11.5px; color: #334155;">
          📅 <strong>Período Apurado:</strong> {inicio_mes_br} a {dia_str} &nbsp;|&nbsp;
          🕒 <strong>Fechamento TOTVS:</strong> <strong style="color: #0369a1;">{fechamento_dados_str} (Horário de Brasília)</strong>
        </div>
      </div>

      <!-- Banner de Testes / Homologação -->
      <div style="background: #fef3c7; border-left: 4px solid #f59e0b; padding: 12px 28px; font-size: 12px; color: #92400e; line-height: 1.5;">
        <strong>🛡️ DISPARO EM MODO HOMOLOGAÇÃO / TESTES DO GESTOR:</strong><br>
        Relatório gerado para <strong>{rep_filtro_nome}</strong>.<br>
        <span style="color: #b45309;">Por segurança operacional, <strong>o destinatário oficial NÃO recebeu este e-mail</strong>. O disparo foi canalizado para o gestor Samuel para validação analítica.</span>
      </div>

      <!-- Conteúdo Analítico -->
      <div style="padding: 24px 28px;">
        {corpo_html}
      </div>

      <!-- Rodapé -->
      <div style="background: #f8fafc; border-top: 1px solid #e2e8f0; padding: 14px 28px; font-size: 11px; color: #64748b;">
        <table width="100%" cellpadding="0" cellspacing="0" border="0">
          <tr>
            <td align="left">Processado automaticamente pela <strong>Inteligência Comercial Designtex</strong></td>
            <td align="right" style="white-space: nowrap;">Emitido em {dia_str} às {hora_emissao_str} (Brasília)</td>
          </tr>
        </table>
      </div>
    </div>
    """

    metricas = {
        "ciclo": ciclo_tipo,
        "rep_codigo": rep_codigo,
        "rep_nome": _nome_rep(rep_info) if rep_info else ("Diretoria Gilberto" if ciclo_tipo == "D" else "Geral"),
        "supervisor": rep_supervisor,
        "vendido_mes_m": total_fat_qtd,
        "vendido_mes_val": total_fat_val,
        "atingimento_pct": atingimento_pct,
        "bloqueados_qtd": total_bloq_qtd,
        "bloqueados_valor": total_bloq_val,
    }

    return html_template_final, resumo_texto, metricas
