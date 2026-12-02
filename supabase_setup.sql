-- ============================================================
-- CONEXO v2.0 — SQL completo de setup no Supabase
-- Execute no SQL Editor do seu projeto Supabase
-- ORDEM IMPORTA: meu_tenant() é criada antes das policies
-- ============================================================

-- -------------------------------------------------------
-- 1. TENANTS — empresas clientes
-- -------------------------------------------------------
CREATE TABLE IF NOT EXISTS tenants (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  cnpj            TEXT UNIQUE NOT NULL,
  nome            TEXT NOT NULL,
  ativo           BOOLEAN DEFAULT TRUE,
  perfil_mercado  JSONB,
  created_at      TIMESTAMPTZ DEFAULT NOW()
);

-- -------------------------------------------------------
-- 2. USUÁRIOS vinculados a um tenant
-- (sem RLS aqui — backend usa service_role que bypassa RLS)
-- -------------------------------------------------------
CREATE TABLE IF NOT EXISTS conexo_usuarios (
  id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  auth_user_id         UUID UNIQUE,
  tenant_id            UUID NOT NULL REFERENCES tenants(id),
  email                TEXT UNIQUE NOT NULL,
  setor                TEXT,
  perfil               TEXT NOT NULL DEFAULT 'gestor',
  representante_codigo TEXT,
  ativo                BOOLEAN DEFAULT TRUE,
  created_at           TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_conexo_usuarios_auth   ON conexo_usuarios(auth_user_id);
CREATE INDEX IF NOT EXISTS idx_conexo_usuarios_tenant ON conexo_usuarios(tenant_id);

-- -------------------------------------------------------
-- 3. FUNÇÃO meu_tenant() — criada ANTES das policies RLS
--    Lê o tenant do usuário logado via Supabase Auth
-- -------------------------------------------------------
CREATE OR REPLACE FUNCTION meu_tenant()
RETURNS UUID LANGUAGE SQL STABLE SECURITY DEFINER AS $$
  SELECT tenant_id FROM conexo_usuarios
  WHERE auth_user_id = auth.uid();
$$;

-- -------------------------------------------------------
-- 4. AUDITORIA de consultas
-- -------------------------------------------------------
CREATE TABLE IF NOT EXISTS conexo_logs (
  id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  usuario     TEXT,
  pergunta    TEXT,
  intent      TEXT,
  parametros  JSONB,
  sucesso     BOOLEAN,
  created_at  TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_conexo_logs_usuario    ON conexo_logs(usuario);
CREATE INDEX IF NOT EXISTS idx_conexo_logs_created_at ON conexo_logs(created_at DESC);

-- -------------------------------------------------------
-- 5. ALERTAS proativos (internos + mercado)
--    RLS usa meu_tenant() — precisa estar criada antes (passo 3)
-- -------------------------------------------------------
CREATE TABLE IF NOT EXISTS conexo_alertas (
  id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id   UUID REFERENCES tenants(id),
  tipo        TEXT,
  severidade  TEXT,
  mensagem    TEXT,
  dados       JSONB,
  lido        BOOLEAN DEFAULT FALSE,
  created_at  TIMESTAMPTZ DEFAULT NOW()
);

ALTER TABLE conexo_alertas ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_isolation ON conexo_alertas;
CREATE POLICY tenant_isolation ON conexo_alertas
  FOR SELECT USING (tenant_id = meu_tenant());

-- -------------------------------------------------------
-- 6. ONBOARDING técnico por IA
-- -------------------------------------------------------
CREATE TABLE IF NOT EXISTS conexo_onboarding (
  cnpj         TEXT PRIMARY KEY,
  mapeamento   JSONB,
  rpcs_geradas JSONB,
  status       TEXT DEFAULT 'aguardando_revisao',
  created_at   TIMESTAMPTZ DEFAULT NOW(),
  updated_at   TIMESTAMPTZ DEFAULT NOW()
);

-- -------------------------------------------------------
-- 7. RPCs das 11 ferramentas do CONEXO (Mapeadas para TOTVS Moda)
-- -------------------------------------------------------

-- 7.1 Vendas por período (Regra Oficial PEDR037 TOTVS)
CREATE OR REPLACE FUNCTION public.conexo_vendas_periodo(p_tenant uuid, inicio date, fim date, p_rep text DEFAULT NULL::text)
 RETURNS json
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
AS $function$
DECLARE
  v_carteira_valor NUMERIC := 0;
  v_carteira_metragem NUMERIC := 0;
  v_faturado_valor NUMERIC := 0;
  v_faturado_metragem NUMERIC := 0;
  v_total_pedidos INT := 0;
BEGIN
  -- 1. Pedidos comerciais inseridos no período (exclui cancelados e bonificação 2004)
  SELECT 
    COALESCE(SUM(valor_total), 0),
    COALESCE(SUM(quantidade_total), 0),
    COUNT(id)
  INTO v_carteira_valor, v_carteira_metragem, v_total_pedidos
  FROM pedidos_totvs p
  WHERE p.data_pedido::date BETWEEN inicio AND fim
    AND (p.status IS NULL OR LOWER(p.status) NOT LIKE '%canc%')
    AND COALESCE((p.raw_totvs->>'operationCode')::int, 0) <> 2004
    AND (p_rep IS NULL OR p.representante_codigo = p_rep);

  -- 2. Faturamento Comercial Real (PEDR037: NFs Issued, productValue, sem op 2004, deduplicado por NF)
  SELECT 
    ROUND(COALESCE(SUM(inv_val), 0), 2),
    ROUND(COALESCE(SUM(inv_qty), 0), 1)
  INTO v_faturado_valor, v_faturado_metragem
  FROM (
    SELECT DISTINCT ON (
      COALESCE(NULLIF(TRIM(inv->'electronic'->>'accessKey'), ''), NULLIF(TRIM(inv->>'code'), ''), NULLIF(TRIM(inv->>'transactionCode'), ''), gen_random_uuid()::text)
    )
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
    WHERE (p_rep IS NULL OR p.representante_codigo = p_rep)
      AND COALESCE((p.raw_totvs->>'operationCode')::int, 0) <> 2004
      AND (COALESCE(NULLIF(inv->>'issueDate', ''), NULLIF(inv->>'transactionDate', '')))::date BETWEEN inicio AND fim
      AND LOWER(TRIM(COALESCE(inv->>'status', ''))) = 'issued'
      AND LOWER(TRIM(COALESCE(inv->'electronic'->>'electronicInvoiceStatus', ''))) NOT IN ('canceled', 'cancelada')
  ) sub;

  RETURN JSON_BUILD_OBJECT(
    'carteira_valor',      v_carteira_valor,
    'carteira_metragem',   v_carteira_metragem,
    'faturado_valor',      v_faturado_valor,
    'faturado_metragem',   v_faturado_metragem,
    'total_pedidos',       v_total_pedidos
  );
END;
$function$;

-- 7.2 Comparativo mês vs mês anterior
CREATE OR REPLACE FUNCTION conexo_comparativo_mes(p_tenant UUID, mes_ref TEXT)
RETURNS JSON LANGUAGE SQL STABLE SECURITY DEFINER AS $$
  WITH
    ref AS (
      SELECT 
        COALESCE(SUM(valor_total),0) AS fat_val,
        COALESCE(SUM(quantidade_total),0) AS fat_met
      FROM pedidos_totvs
      WHERE TO_CHAR(data_faturamento, 'YYYY-MM') = mes_ref
    ),
    ant AS (
      SELECT 
        COALESCE(SUM(valor_total),0) AS fat_val,
        COALESCE(SUM(quantidade_total),0) AS fat_met
      FROM pedidos_totvs
      WHERE TO_CHAR(data_faturamento, 'YYYY-MM') =
            TO_CHAR((TO_DATE(mes_ref||'-01','YYYY-MM-DD') - INTERVAL '1 month'),'YYYY-MM')
    )
  SELECT JSON_BUILD_OBJECT(
    'mes_ref', mes_ref,
    'valor_ref', ref.fat_val,
    'metragem_ref', ref.fat_met,
    'valor_ant', ant.fat_val,
    'metragem_ant', ant.fat_met
  ) FROM ref, ant;
$$;

-- 7.3 Comparativo período vs mesmo período ano anterior
CREATE OR REPLACE FUNCTION conexo_comparativo_ano(p_tenant UUID, inicio DATE, fim DATE)
RETURNS JSON LANGUAGE SQL STABLE SECURITY DEFINER AS $$
  WITH
    atual AS (
      SELECT 
        COALESCE(SUM(valor_total),0) AS fat_val,
        COALESCE(SUM(quantidade_total),0) AS fat_met
      FROM pedidos_totvs
      WHERE data_faturamento::date BETWEEN inicio AND fim
    ),
    anterior AS (
      SELECT 
        COALESCE(SUM(valor_total),0) AS fat_val,
        COALESCE(SUM(quantidade_total),0) AS fat_met
      FROM pedidos_totvs
      WHERE data_faturamento::date BETWEEN
            (inicio - INTERVAL '1 year') AND (fim - INTERVAL '1 year')
    )
  SELECT JSON_BUILD_OBJECT(
    'valor_atual', atual.fat_val,
    'metragem_atual', atual.fat_met,
    'valor_anterior', anterior.fat_val,
    'metragem_anterior', anterior.fat_met
  ) FROM atual, anterior;
$$;

-- 7.4 Ranking de vendedores (Regra PEDR037: Faturamento Real por Representante)
CREATE OR REPLACE FUNCTION public.conexo_ranking_vendedores(p_tenant uuid, inicio date, fim date, p_rep text DEFAULT NULL::text, limite integer DEFAULT 10)
 RETURNS json
 LANGUAGE sql
 STABLE SECURITY DEFINER
AS $function$
  WITH nfs_validas AS (
    SELECT DISTINCT ON (
      COALESCE(NULLIF(TRIM(inv->'electronic'->>'accessKey'), ''), NULLIF(TRIM(inv->>'code'), ''), NULLIF(TRIM(inv->>'transactionCode'), ''), gen_random_uuid()::text)
    )
      p.representante_codigo,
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
    WHERE (p_rep IS NULL OR p.representante_codigo = p_rep)
      AND COALESCE((p.raw_totvs->>'operationCode')::int, 0) <> 2004
      AND (COALESCE(NULLIF(inv->>'issueDate', ''), NULLIF(inv->>'transactionDate', '')))::date BETWEEN inicio AND fim
      AND LOWER(TRIM(COALESCE(inv->>'status', ''))) = 'issued'
      AND LOWER(TRIM(COALESCE(inv->'electronic'->>'electronicInvoiceStatus', ''))) NOT IN ('canceled', 'cancelada')
  )
  SELECT COALESCE(JSON_AGG(r ORDER BY r.faturamento DESC), '[]'::json)
  FROM (
    SELECT
      rep.codigo AS representante_codigo,
      COALESCE(NULLIF(TRIM(rep.contato), ''), rep.nome) AS vendedor,
      ROUND(SUM(n.inv_val), 2) AS faturamento,
      ROUND(SUM(n.inv_qty), 1) AS metragem_vendida,
      COUNT(*) AS total_pedidos
    FROM nfs_validas n
    INNER JOIN representantes rep ON rep.codigo = n.representante_codigo
    WHERE rep.supervisor IS NOT NULL AND TRIM(rep.supervisor) <> ''
      AND rep.ativo IS TRUE
    GROUP BY rep.codigo, rep.contato, rep.nome
    ORDER BY faturamento DESC
    LIMIT limite
  ) r;
$function$;

-- 7.5 Vendedores abaixo da expectativa (Regra PEDR037)
CREATE OR REPLACE FUNCTION public.conexo_vendedores_abaixo_meta(p_tenant uuid, inicio date, fim date)
 RETURNS json
 LANGUAGE sql
 STABLE SECURITY DEFINER
AS $function$
  WITH nfs_validas AS (
    SELECT DISTINCT ON (
      COALESCE(NULLIF(TRIM(inv->'electronic'->>'accessKey'), ''), NULLIF(TRIM(inv->>'code'), ''), NULLIF(TRIM(inv->>'transactionCode'), ''), gen_random_uuid()::text)
    )
      p.representante_codigo,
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
      AND (COALESCE(NULLIF(inv->>'issueDate', ''), NULLIF(inv->>'transactionDate', '')))::date BETWEEN inicio AND fim
      AND LOWER(TRIM(COALESCE(inv->>'status', ''))) = 'issued'
      AND LOWER(TRIM(COALESCE(inv->'electronic'->>'electronicInvoiceStatus', ''))) NOT IN ('canceled', 'cancelada')
  )
  SELECT COALESCE(JSON_AGG(r ORDER BY r.percentual_atingido ASC), '[]'::json)
  FROM (
    SELECT
      rep.codigo AS vendedor,
      COALESCE(NULLIF(TRIM(rep.contato), ''), rep.nome) AS vendedor_nome,
      ROUND(COALESCE(SUM(n.inv_qty), 0), 1) AS metragem_vendida,
      ROUND(COALESCE(SUM(n.inv_val), 0), 2) AS faturado,
      COALESCE(rep.meta, 10000) AS expectativa_metros,
      ROUND(COALESCE(SUM(n.inv_qty), 0) / NULLIF(COALESCE(rep.meta, 10000), 0) * 100, 1) AS percentual_atingido
    FROM representantes rep
    LEFT JOIN nfs_validas n ON n.representante_codigo = rep.codigo
    WHERE rep.supervisor IS NOT NULL AND TRIM(rep.supervisor) <> ''
      AND rep.ativo IS TRUE
    GROUP BY rep.codigo, rep.contato, rep.nome, rep.meta
    HAVING COALESCE(SUM(n.inv_qty), 0) < COALESCE(rep.meta, 10000)
  ) r;
$function$;

-- 7.6 Top produtos (Metragem e Valor - Exclui bonificações 2004)
CREATE OR REPLACE FUNCTION public.conexo_top_produtos(p_tenant uuid, inicio date, fim date, p_rep text DEFAULT NULL::text, limite integer DEFAULT 10)
 RETURNS json
 LANGUAGE sql
 STABLE SECURITY DEFINER
AS $function$
  SELECT COALESCE(JSON_AGG(r ORDER BY r.metragem DESC), '[]'::json)
  FROM (
    SELECT
      item."referenceName" AS produto,
      ROUND(SUM(item.quantity), 1) AS metragem,
      ROUND(SUM(item.quantity * item.price), 2) AS faturamento
    FROM pedidos_totvs p,
    LATERAL jsonb_to_recordset(p.items_json) AS item(
      "referenceName" text, 
      quantity numeric, 
      price numeric
    )
    WHERE p.data_pedido::date BETWEEN inicio AND fim
      AND (p.status IS NULL OR LOWER(p.status) NOT LIKE '%canc%')
      AND COALESCE((p.raw_totvs->>'operationCode')::int, 0) <> 2004
      AND (p_rep IS NULL OR p.representante_codigo = p_rep)
    GROUP BY item."referenceName"
    ORDER BY metragem DESC
    LIMIT limite
  ) r;
$function$;

-- 7.7 Top clientes (Regra PEDR037)
CREATE OR REPLACE FUNCTION public.conexo_top_clientes(p_tenant uuid, inicio date, fim date, p_rep text DEFAULT NULL::text, limite integer DEFAULT 10)
 RETURNS json
 LANGUAGE sql
 STABLE SECURITY DEFINER
AS $function$
  WITH nfs_validas AS (
    SELECT DISTINCT ON (
      COALESCE(NULLIF(TRIM(inv->'electronic'->>'accessKey'), ''), NULLIF(TRIM(inv->>'code'), ''), NULLIF(TRIM(inv->>'transactionCode'), ''), gen_random_uuid()::text)
    )
      p.cliente_nome,
      p.totvs_order_code,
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
    WHERE (p_rep IS NULL OR p.representante_codigo = p_rep)
      AND COALESCE((p.raw_totvs->>'operationCode')::int, 0) <> 2004
      AND (COALESCE(NULLIF(inv->>'issueDate', ''), NULLIF(inv->>'transactionDate', '')))::date BETWEEN inicio AND fim
      AND LOWER(TRIM(COALESCE(inv->>'status', ''))) = 'issued'
      AND LOWER(TRIM(COALESCE(inv->'electronic'->>'electronicInvoiceStatus', ''))) NOT IN ('canceled', 'cancelada')
  )
  SELECT COALESCE(JSON_AGG(r ORDER BY r.faturamento DESC), '[]'::json)
  FROM (
    SELECT
      cliente_nome AS cliente,
      COUNT(*) AS total_pedidos,
      ROUND(SUM(inv_val), 2) AS faturamento,
      ROUND(SUM(inv_qty), 1) AS metragem_vendida
    FROM nfs_validas
    GROUP BY cliente_nome
    ORDER BY faturamento DESC
    LIMIT limite
  ) r;
$function$;

-- 7.8 Clientes inativos
CREATE OR REPLACE FUNCTION conexo_clientes_inativos(
  p_tenant UUID, dias_sem_comprar INT DEFAULT 90
)
RETURNS JSON LANGUAGE SQL STABLE SECURITY DEFINER AS $$
  SELECT JSON_AGG(r ORDER BY r.ultima_compra ASC)
  FROM (
    SELECT
      cliente_nome                              AS cliente,
      MAX(data_faturamento)::date               AS ultima_compra,
      SUM(valor_total)                          AS faturamento_historico,
      COUNT(*)                                  AS total_pedidos,
      (NOW()::date - MAX(data_faturamento)::date) AS dias_inativo
    FROM pedidos_totvs
    WHERE data_faturamento IS NOT NULL
    GROUP BY cliente_nome
    HAVING MAX(data_faturamento)::date < (NOW() - (dias_sem_comprar||' days')::INTERVAL)::date
  ) r;
$$;

-- 7.9 Vendas por região (UF - Regra PEDR037)
CREATE OR REPLACE FUNCTION public.conexo_vendas_regiao(p_tenant uuid, inicio date, fim date, p_rep text DEFAULT NULL::text)
 RETURNS json
 LANGUAGE sql
 STABLE SECURITY DEFINER
AS $function$
  WITH nfs_validas AS (
    SELECT DISTINCT ON (
      COALESCE(NULLIF(TRIM(inv->'electronic'->>'accessKey'), ''), NULLIF(TRIM(inv->>'code'), ''), NULLIF(TRIM(inv->>'transactionCode'), ''), gen_random_uuid()::text)
    )
      p.cliente_codigo,
      p.totvs_order_code,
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
    WHERE (p_rep IS NULL OR p.representante_codigo = p_rep)
      AND COALESCE((p.raw_totvs->>'operationCode')::int, 0) <> 2004
      AND (COALESCE(NULLIF(inv->>'issueDate', ''), NULLIF(inv->>'transactionDate', '')))::date BETWEEN inicio AND fim
      AND LOWER(TRIM(COALESCE(inv->>'status', ''))) = 'issued'
      AND LOWER(TRIM(COALESCE(inv->'electronic'->>'electronicInvoiceStatus', ''))) NOT IN ('canceled', 'cancelada')
  )
  SELECT COALESCE(JSON_AGG(r ORDER BY r.faturamento DESC), '[]'::json)
  FROM (
    SELECT
      COALESCE(NULLIF(TRIM(c.uf), ''), 'OUTROS') AS uf,
      COUNT(*) AS total_pedidos,
      ROUND(SUM(n.inv_val), 2) AS faturamento,
      ROUND(SUM(n.inv_qty), 1) AS metragem_vendida
    FROM nfs_validas n
    LEFT JOIN clientes c ON c.codigo = n.cliente_codigo
    GROUP BY COALESCE(NULLIF(TRIM(c.uf), ''), 'OUTROS')
    ORDER BY faturamento DESC
  ) r;
$function$;

-- 7.10 Cores mais vendidas (Exclui bonificações 2004)
CREATE OR REPLACE FUNCTION public.conexo_top_cores(p_tenant uuid, inicio date, fim date, p_rep text DEFAULT NULL::text, limite integer DEFAULT 10)
 RETURNS json
 LANGUAGE sql
 STABLE SECURITY DEFINER
AS $function$
  SELECT COALESCE(JSON_AGG(r ORDER BY r.metragem DESC), '[]'::json)
  FROM (
    SELECT
      item."colorName" AS cor,
      ROUND(SUM(item.quantity), 1) AS metragem,
      ROUND(SUM(item.quantity * item.price), 2) AS faturamento
    FROM pedidos_totvs p,
    LATERAL jsonb_to_recordset(p.items_json) AS item(
      "colorName" text, 
      quantity numeric, 
      price numeric
    )
    WHERE p.data_pedido::date BETWEEN inicio AND fim
      AND (p.status IS NULL OR LOWER(p.status) NOT LIKE '%canc%')
      AND COALESCE((p.raw_totvs->>'operationCode')::int, 0) <> 2004
      AND (p_rep IS NULL OR p.representante_codigo = p_rep)
    GROUP BY item."colorName"
    ORDER BY metragem DESC
    LIMIT limite
  ) r;
$function$;

-- 7.11 Relatório consolidado
CREATE OR REPLACE FUNCTION conexo_relatorio_periodo(p_tenant UUID, inicio DATE, fim DATE)
RETURNS JSON LANGUAGE SQL STABLE SECURITY DEFINER AS $$
  SELECT JSON_BUILD_OBJECT(
    'resumo',             conexo_vendas_periodo(p_tenant, inicio, fim),
    'top_clientes',       conexo_top_clientes(p_tenant, inicio, fim, NULL, 5),
    'top_produtos',       conexo_top_produtos(p_tenant, inicio, fim, NULL, 5),
    'ranking_vendedores', conexo_ranking_vendedores(p_tenant, inicio, fim, NULL, 5),
    'por_regiao',         conexo_vendas_regiao(p_tenant, inicio, fim)
  );
$$;

-- -------------------------------------------------------
-- 8. RPC de ALERTAS INTERNOS (job diário)
-- -------------------------------------------------------
CREATE OR REPLACE FUNCTION conexo_detectar_alertas(p_tenant UUID)
RETURNS TABLE(tipo TEXT, severidade TEXT, mensagem TEXT, dados JSONB)
LANGUAGE PLPGSQL STABLE SECURITY DEFINER AS $$
DECLARE
  fat_atual    NUMERIC;
  fat_anterior NUMERIC;
BEGIN
  SELECT COALESCE(SUM(valor_total),0) INTO fat_atual FROM pedidos_totvs
   WHERE data_faturamento::DATE >= CURRENT_DATE - 7;

  SELECT COALESCE(SUM(valor_total),0) INTO fat_anterior FROM pedidos_totvs
   WHERE data_faturamento::DATE BETWEEN CURRENT_DATE - 14 AND CURRENT_DATE - 8;

  IF fat_anterior > 0 AND fat_atual < fat_anterior * 0.85 THEN
    tipo       := 'queda_faturamento';
    severidade := 'alta';
    mensagem   := FORMAT('Faturamento caiu %s%% nesta semana vs a anterior.',
                         ROUND((1 - fat_atual / fat_anterior) * 100));
    dados      := JSONB_BUILD_OBJECT('atual', fat_atual, 'anterior', fat_anterior);
    RETURN NEXT;
  END IF;

  RETURN QUERY
    SELECT
      'cliente_inativo'::TEXT,
      'media'::TEXT,
      FORMAT('%s: sem comprar há mais de 60 dias.', cliente_nome),
      JSONB_BUILD_OBJECT('cliente', cliente_nome)
    FROM pedidos_totvs
    WHERE data_faturamento IS NOT NULL
    GROUP BY cliente_nome
    HAVING MAX(data_faturamento)::DATE BETWEEN CURRENT_DATE - 180 AND CURRENT_DATE - 60
       AND MAX(data_faturamento)::DATE < CURRENT_DATE - 60
    LIMIT 5;
END;
$$;

) ON CONFLICT (cnpj) DO UPDATE SET nome = EXCLUDED.nome, perfil_mercado = EXCLUDED.perfil_mercado;


-- -------------------------------------------------------
-- 10. Função para execução de consultas de leitura dinâmicas (Text-to-SQL)
-- -------------------------------------------------------
CREATE OR REPLACE FUNCTION conexo_executar_leitura(query_str text)
RETURNS json LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
  ret json;
BEGIN
  -- Bloqueio estrito de qualquer alteração de escrita por segurança
  IF LOWER(query_str) LIKE '%insert%' OR 
     LOWER(query_str) LIKE '%update%' OR 
     LOWER(query_str) LIKE '%delete%' OR 
     LOWER(query_str) LIKE '%drop%' OR 
     LOWER(query_str) LIKE '%alter%' OR 
     LOWER(query_str) LIKE '%truncate%' OR
     LOWER(query_str) LIKE '%create%' OR
     LOWER(query_str) LIKE '%grant%' THEN
    RAISE EXCEPTION 'Apenas consultas de leitura (SELECT) são permitidas.';
  END IF;
  
  EXECUTE 'SELECT json_agg(t) FROM (' || query_str || ') t' INTO ret;
  RETURN COALESCE(ret, '[]'::json);
END;
$$;


