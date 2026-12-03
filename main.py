import json
from fastapi import FastAPI, HTTPException, Depends, UploadFile, File, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from openai import OpenAI

from config import config
from router import rotear
from executor import executar, supabase, NAO_DB
from formatter import formatar
from logger import log_consulta
from auth import get_contexto
from prompts import FORMATTER_SYSTEM
from onboarding.rotas import router as onboarding_router
from admin_router import router as admin_router
from deise_service import DeiseService

app = FastAPI(
    title="CONEXO API",
    version="2.0",
    description="Assistente de inteligência comercial — conexo.dev",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://conexo.dev",
        "https://www.conexo.dev",
        "https://vendas.designtex.com.br",
        "https://www.vendas.designtex.com.br",
        "http://localhost:5173",
        "http://localhost:3000",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Registra o router de onboarding (admin-only)
app.include_router(onboarding_router)

# Registra o painel administrativo master
app.include_router(admin_router)

client_oa = OpenAI(api_key=config.OPENAI_API_KEY, base_url=config.OPENAI_BASE_URL, max_retries=1)


# ─────────────────────────────────────────────────
# Schemas
# ─────────────────────────────────────────────────

class Turno(BaseModel):
    role: str       # "user" | "conexo"
    conteudo: str

class PerguntaIn(BaseModel):
    pergunta: str = Field(..., min_length=2, max_length=4000)
    historico: list[Turno] = Field(default_factory=list)

class RespostaOut(BaseModel):
    tipo: str               # "analise" | "esclarecimento" | "fora_escopo"
    conteudo: str
    intent: str | None = None
    dados: object | None = None

class CadastroIn(BaseModel):
    cnpj:  str
    email: str
    senha: str
    setor: str | None = None


# ─────────────────────────────────────────────────
# Pergunta — resposta JSON completa
# ─────────────────────────────────────────────────

@app.post("/conexo/perguntar", response_model=RespostaOut)
def perguntar(body: PerguntaIn, ctx: dict = Depends(get_contexto)):
    pergunta  = body.pergunta.strip()
    usuario   = ctx["email"]
    historico = [t.model_dump() for t in body.historico]

    try:
        intent, params = rotear(pergunta, usuario, historico)
    except Exception as e:
        raise HTTPException(502, f"Falha no roteador: {e}")

    if intent == "fora_de_escopo":
        log_consulta(usuario, pergunta, intent, params, True)
        return RespostaOut(
            tipo="fora_escopo",
            conteudo=(
                "Ainda não sei responder isso. Posso ajudar com "
                "vendas, faturamento, clientes, produtos, vendedores, metas e mercado."
            ),
            intent=intent,
        )

    if intent == "pedir_esclarecimento":
        log_consulta(usuario, pergunta, intent, params, True)
        return RespostaOut(
            tipo="esclarecimento",
            conteudo=params.get("pergunta_ao_usuario", "Qual período você quer analisar?"),
            intent=intent,
        )

    try:
        dados = executar(intent, params, ctx)
    except Exception as e:
        log_consulta(usuario, pergunta, intent, params, False)
        raise HTTPException(500, f"Erro ao consultar dados: {e}")

    log_consulta(usuario, pergunta, intent, params, True)

    try:
        texto = formatar(pergunta, intent, dados)
    except Exception:
        texto = "Consegui os dados, mas falhei ao formatar a análise."

    return RespostaOut(tipo="analise", conteudo=texto, intent=intent, dados=dados)


# ─────────────────────────────────────────────────
# Pergunta com streaming (SSE)
# ─────────────────────────────────────────────────

@app.post("/conexo/perguntar-stream")
def perguntar_stream(body: PerguntaIn, ctx: dict = Depends(get_contexto)):
    pergunta  = body.pergunta.strip()
    usuario   = ctx["email"]
    historico = [t.model_dump() for t in body.historico]

    try:
        intent, params = rotear(pergunta, usuario, historico)
    except Exception as e:
        error_msg = "⚠️ Ops! O assistente está temporariamente sobrecarregado (limite de requisições do Gemini atingido). Por favor, aguarde alguns segundos e envie novamente."
        if "quota" in str(e).lower() or "limit" in str(e).lower() or "429" in str(e):
            error_msg = "⚠️ Limite de requisições (Rate Limit 429) excedido no Gemini. Por favor, aguarde 15 a 30 segundos e envie a mensagem novamente."
        def erro_roteamento():
            yield f"data: {json.dumps({'tipo':'texto','delta':error_msg})}\n\n"
            yield f"data: {json.dumps({'tipo':'fim'})}\n\n"
        return StreamingResponse(erro_roteamento(), media_type="text/event-stream")

    if intent in ("fora_de_escopo", "pedir_esclarecimento"):
        texto = params.get("pergunta_ao_usuario") or (
            "Posso ajudar com vendas, clientes, produtos, vendedores, metas e mercado."
        )
        def simples():
            yield f"data: {json.dumps({'tipo':'texto','delta':texto})}\n\n"
            yield f"data: {json.dumps({'tipo':'fim'})}\n\n"
        return StreamingResponse(simples(), media_type="text/event-stream")

    try:
        dados = executar(intent, params, ctx)
        log_consulta(usuario, pergunta, intent, params, True)
    except Exception as e:
        error_msg = f"⚠️ Erro ao consultar os dados no banco de dados: {e}"
        def erro_execucao():
            yield f"data: {json.dumps({'tipo':'texto','delta':error_msg})}\n\n"
            yield f"data: {json.dumps({'tipo':'fim'})}\n\n"
        return StreamingResponse(erro_execucao(), media_type="text/event-stream")

    def gerar():
        yield f"data: {json.dumps({'tipo':'dados','intent':intent,'dados':dados}, default=str)}\n\n"

        # Se não houver dados, formata com contexto de filtros e regras de proatividade
        dados_para_prompt = dados
        if not dados:
            dados_para_prompt = {
                "FILTROS_APLICADOS_NA_CONSULTA_SQL": params,
                "TOTAL_REGISTROS_GERAL_DA_BASE": 0,
                "REGISTROS_EXIBIDOS_NA_TABELA": 0,
                "SOMA_TOTAL_EXATA_DO_BANCO": {},
                "LISTA_REGISTROS": []
            }

        if intent == "conexo_inteligencia_mercado" and isinstance(dados, dict):
            try:
                texto = formatar(pergunta, intent, dados)
            except Exception as e:
                texto = f"⚠️ Erro ao estruturar relatório de mercado: {e}"
            yield f"data: {json.dumps({'tipo':'texto','delta':texto})}\n\n"
            yield f"data: {json.dumps({'tipo':'fim'})}\n\n"
            return

        # Calcula soma exata de colunas numéricas para garantir 100% de consistência com a tabela
        dados_para_prompt = dados
        if isinstance(dados, list) and len(dados) > 0:
          first = dados[0]
          total_registros_geral = first.get("total_pedidos_geral") or first.get("total_registros_geral") or len(dados)
          
          val_keys = [k for k in first.keys() if any(x in k.lower() for x in ["valor", "faturamento", "total", "metr", "quantidade", "qtd"])]
          totais_calculados = {}
          for k in val_keys:
            if k in ["total_pedidos_geral", "total_registros_geral"]:
              continue
            if "geral" in k.lower():
              totais_calculados[k] = float(first.get(k) or 0)
            else:
              chave_geral = f"{k}_geral"
              if chave_geral in first:
                totais_calculados[k] = float(first.get(chave_geral) or 0)
              else:
                totais_calculados[k] = sum(float(r.get(k) or 0) for r in dados if isinstance(r.get(k), (int, float, str)) and str(r.get(k)).replace('.','',1).replace('-','',1).isdigit())
          
          dados_para_prompt = {
            "FILTROS_APLICADOS_NA_CONSULTA_SQL": params,
            "TOTAL_REGISTROS_GERAL_DA_BASE": int(total_registros_geral),
            "REGISTROS_EXIBIDOS_NA_TABELA": len(dados),
            "SOMA_TOTAL_EXATA_DO_BANCO": totais_calculados,
            "LISTA_REGISTROS": dados
          }

        prompt = FORMATTER_SYSTEM.format(
            empresa=config.EMPRESA, pergunta=pergunta, intent=intent,
            dados=json.dumps(dados_para_prompt, ensure_ascii=False, default=str),
        )
        import time
        stream = None
        for tentativa in range(3):
            try:
                stream = client_oa.chat.completions.create(
                    model=config.MODEL_FORMATTER,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.3,
                    stream=True,
                )
                for chunk in stream:
                    delta = chunk.choices[0].delta.content
                    if delta:
                        yield f"data: {json.dumps({'tipo':'texto','delta':delta})}\n\n"
                break
            except Exception as e:
                if tentativa < 2 and any(k in str(e).lower() for k in ["429", "quota", "rate", "limit", "resourceexhausted"]):
                    time.sleep(2.0 * (tentativa + 1))
                    continue
                error_msg = "\n\n⚠️ Erro ao formatar a análise de resposta (Gemini temporariamente indisponível). Por favor, tente novamente em instantes."
                if "quota" in str(e).lower() or "limit" in str(e).lower() or "429" in str(e) or "resourceexhausted" in str(e).lower():
                    error_msg = "\n\n⚠️ Limite de requisições excedido no Gemini (Plano Gratuito). Para uso corporativo e apresentações sem interrupção, recomenda-se ativar o plano pago Pay-As-You-Go no Google AI Studio (custo médio de ~R$ 15 a R$ 30/mês)."
                yield f"data: {json.dumps({'tipo':'texto','delta':error_msg})}\n\n"
                break
            
        yield f"data: {json.dumps({'tipo':'fim'})}\n\n"

    return StreamingResponse(gerar(), media_type="text/event-stream")


# ─────────────────────────────────────────────────
# Transcrição de áudio (Whisper)
# ─────────────────────────────────────────────────

def _detectar_mimetype_audio(filename: str, content_type: str | None) -> str:
    fn = filename.lower()
    ct = (content_type or "").lower()
    if "webm" in fn or "webm" in ct:
        return "audio/webm"
    if "mp4" in fn or "m4a" in fn or "aac" in fn or "mp4" in ct or "m4a" in ct:
        return "audio/mp4"
    if "wav" in fn or "wav" in ct:
        return "audio/wav"
    if "ogg" in fn or "ogg" in ct:
        return "audio/ogg"
    if "mp3" in fn or "mpeg" in ct:
        return "audio/mp3"
    return "audio/webm"

@app.post("/conexo/transcrever")
async def transcrever(
    audio: UploadFile = File(...),
    ctx: dict = Depends(get_contexto),
):
    try:
        conteudo = await audio.read()
        filename = audio.filename or "fala.webm"
        if not filename.endswith((".webm", ".m4a", ".mp4", ".wav", ".ogg", ".mp3")):
            filename += ".webm"

        content_type = _detectar_mimetype_audio(filename, audio.content_type)

        if config.IS_GEMINI:
            import base64
            import httpx as requests  # httpx já está no requirements; 'requests' não está instalado no servidor

            b64_audio = base64.b64encode(conteudo).decode("utf-8")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={config.OPENAI_API_KEY}"
            payload = {
                "systemInstruction": {
                    "parts": [{
                        "text": "Você é um transcritor estrito de fala para texto (Speech-to-Text). Sua função é transcrever com total fidelidade as palavras faladas no áudio em português. NUNCA responda à pergunta, NUNCA gere saudações, NUNCA converse. Se não houver fala humana inteligível no áudio (apenas silêncio, estalos ou ruído ambiente), retorne exatamente vazio."
                    }]
                },
                "contents": [{
                    "parts": [
                        {"inline_data": {"mime_type": content_type, "data": b64_audio}},
                        {"text": "Transcreva o que foi falado no áudio:"}
                    ]
                }],
                "generationConfig": {
                    "temperature": 0.0,
                    "thinkingConfig": {"thinkingBudget": 0}
                }
            }
            resp = requests.post(url, json=payload, timeout=25)
            if resp.status_code != 200:
                raise HTTPException(status_code=500, detail=f"Erro no serviço de áudio: {resp.text}")
            
            data = resp.json()
            candidates = data.get("candidates", [])
            texto = ""
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                if parts:
                    texto = parts[0].get("text", "").strip()
            
            # Limpa eventuais marcadores ou prefixos que o modelo possa gerar
            for prefixo in ["transcrição:", "áudio:", "texto:", "fala:"]:
                if texto.lower().startswith(prefixo):
                    texto = texto[len(prefixo):].strip()
            return {"texto": texto}
        else:
            resp = client_oa.audio.transcriptions.create(
                model="whisper-1",
                file=(filename, conteudo, content_type),
                language="pt",
            )
            return {"texto": resp.text}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao processar transcrição de áudio: {str(e)}")


# ─────────────────────────────────────────────────
# Síntese de voz (TTS) — voz masculina profissional
# ─────────────────────────────────────────────────

class FalaIn(BaseModel):
    texto: str = Field(..., max_length=6000)


def _pcm_para_wav(pcm: bytes, sample_rate: int = 24000, canais: int = 1, bits: int = 16) -> bytes:
    import struct
    byte_rate = sample_rate * canais * bits // 8
    block_align = canais * bits // 8
    header = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE"
    header += b"fmt " + struct.pack("<IHHIIHH", 16, 1, canais, sample_rate, byte_rate, block_align, bits)
    header += b"data" + struct.pack("<I", len(pcm))
    return header + pcm


@app.post("/conexo/falar")
def falar(body: FalaIn, ctx: dict = Depends(get_contexto)):
    from fastapi.responses import Response
    texto = (body.texto or "").strip()
    if not texto:
        raise HTTPException(status_code=400, detail="Texto vazio")
    try:
        if config.IS_GEMINI:
            import base64
            import httpx
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-preview-tts:generateContent?key={config.OPENAI_API_KEY}"
            payload = {
                "contents": [{"parts": [{
                    "text": "Fale estritamente em português do Brasil (pt-BR), com sotaque brasileiro natural e paulista, sem chiar e sem nenhum sotaque de Portugal. O tom é de um executivo comercial sênior: masculino, calmo, firme, seguro e profissional:\n\n" + texto
                }]}],
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Fenrir"}}},
                },
            }
            resp = httpx.post(url, json=payload, timeout=60)
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail=f"Erro no serviço de voz: {resp.text[:300]}")
            parts = resp.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
            dado = next((p.get("inlineData") or p.get("inline_data") for p in parts if p.get("inlineData") or p.get("inline_data")), None)
            if not dado:
                raise HTTPException(status_code=502, detail="Serviço de voz não retornou áudio")
            pcm = base64.b64decode(dado["data"])
            return Response(content=_pcm_para_wav(pcm), media_type="audio/wav")
        else:
            audio = client_oa.audio.speech.create(model="tts-1", voice="onyx", input=texto)
            return Response(content=audio.content, media_type="audio/mpeg")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao gerar voz: {str(e)}")


# ─────────────────────────────────────────────────
# Alertas
# ─────────────────────────────────────────────────

@app.get("/conexo/alertas")
def listar_alertas(ctx: dict = Depends(get_contexto)):
    r = (
        supabase.table("conexo_alertas")
        .select("*")
        .eq("tenant_id", ctx["tenant_id"])
        .eq("lido", False)
        .order("created_at", desc=True)
        .limit(20)
        .execute()
    )
    return {"alertas": r.data}


@app.patch("/conexo/alertas/{alerta_id}/lido")
def marcar_lido(alerta_id: int, ctx: dict = Depends(get_contexto)):
    supabase.table("conexo_alertas").update({"lido": True}).eq("id", alerta_id).execute()
    return {"ok": True}


# ─────────────────────────────────────────────────
# Cadastro de usuário
# ─────────────────────────────────────────────────

@app.post("/conexo/cadastro")
def cadastrar(body: CadastroIn):
    t = (
        supabase.table("tenants")
        .select("id, ativo")
        .eq("cnpj", body.cnpj)
        .single()
        .execute()
    ).data
    if not t or not t["ativo"]:
        raise HTTPException(
            403, "CNPJ sem contrato ativo. Fale com o comercial CONEXO."
        )

    try:
        auth_resp = supabase.auth.sign_up({"email": body.email, "password": body.senha})
    except Exception:
        raise HTTPException(400, "E-mail já cadastrado ou senha inválida.")

    supabase.table("conexo_usuarios").insert({
        "auth_user_id": auth_resp.user.id,
        "tenant_id":    t["id"],
        "email":        body.email,
        "setor":        body.setor,
        "perfil":       "gestor",
    }).execute()

    return {"status": "ok", "mensagem": "Cadastro criado. Confirme seu e-mail para ativar."}


# ─────────────────────────────────────────────────
# Configurações do Gestor: Minha Empresa, Suporte e Senha
# ─────────────────────────────────────────────────

class SuporteIn(BaseModel):
    assunto: str
    categoria: str = "Geral"  # Duvida | Erro | Integracao | Financeiro
    mensagem: str

class AlterarSenhaIn(BaseModel):
    nova_senha: str

@app.get("/conexo/minha-empresa")
def get_minha_empresa(ctx: dict = Depends(get_contexto)):
    tenant_id = ctx.get("tenant_id")
    if not tenant_id:
        raise HTTPException(400, "Usuário não vinculado a uma empresa.")
    
    t_res = supabase.table("tenants").select("*").eq("id", tenant_id).single().execute()
    if not t_res.data:
        raise HTTPException(404, "Empresa não encontrada.")
    t = t_res.data

    users_res = supabase.table("conexo_usuarios").select("id, ativo").eq("tenant_id", tenant_id).execute()
    total_users = len(users_res.data or [])

    conns = t.get("conectores") or {}
    total_conns_ativos = sum(1 for c in conns.values() if isinstance(c, dict) and c.get("ativo"))

    return {
        "tenant_id": t["id"],
        "nome": t.get("nome"),
        "nome_fantasia": t.get("nome_fantasia") or t.get("nome"),
        "cnpj": t.get("cnpj"),
        "plano": t.get("plano") or "Enterprise",
        "valor_mensal": t.get("valor_mensal") if t.get("valor_mensal") is not None else 0.0,
        "dia_vencimento": t.get("dia_vencimento") or 10,
        "status_pagamento": t.get("status_pagamento") or "em_dia",
        "total_usuarios": total_users,
        "total_conectores_ativos": total_conns_ativos,
        "contrato": t.get("contrato") or {},
        "usuario_logado": {
            "email": ctx.get("email"),
            "perfil": ctx.get("perfil")
        }
    }

@app.post("/conexo/suporte")
def abrir_suporte(body: SuporteIn, ctx: dict = Depends(get_contexto)):
    import secrets
    import datetime
    protocolo = f"SUP-{datetime.date.today().strftime('%Y%m%d')}-{secrets.token_hex(2).upper()}"
    
    try:
        supabase.table("conexo_logs").insert({
            "usuario": ctx.get("email"),
            "pergunta": f"[SUPORTE {protocolo}] {body.assunto}",
            "intent": "suporte_cliente",
            "parametros": {
                "protocolo": protocolo,
                "categoria": body.categoria,
                "mensagem": body.mensagem,
                "tenant_id": ctx.get("tenant_id")
            },
            "sucesso": True
        }).execute()
    except Exception as e:
        print("Aviso ao registrar log de suporte:", e)

    return {
        "sucesso": True,
        "protocolo": protocolo,
        "mensagem": f"Solicitação recebida com sucesso! Protocolo: {protocolo}. A equipe técnica da DSM Empreendimentos Digitais entrará em contato."
    }

@app.post("/conexo/alterar-senha")
def alterar_minha_senha(body: AlterarSenhaIn, ctx: dict = Depends(get_contexto)):
    if len(body.nova_senha) < 6:
        raise HTTPException(400, "A nova senha deve ter no mínimo 6 caracteres.")
    
    email = ctx.get("email")
    try:
        res_u = supabase.table("conexo_usuarios").select("auth_user_id, id").eq("email", email).single().execute()
        uid = res_u.data.get("auth_user_id") or res_u.data.get("id")
        supabase.auth.admin.update_user_by_id(uid, {"password": body.nova_senha})
        return {"sucesso": True, "mensagem": "Senha alterada com sucesso!"}
    except Exception as e:
        raise HTTPException(500, f"Erro ao atualizar senha: {str(e)}")


# ─────────────────────────────────────────────────
# Configuração de Mensagens Automáticas & Rotinas
# ─────────────────────────────────────────────────

ROTINAS_PADRAO = [
    {
        "id": "ciclo-a-matinal",
        "titulo": "1. Diário Matinal do Representante — Plano de Ataque & Oportunidades",
        "descricao": "Disparo individualizado por representante (Seg a Sex, 07h00): Expectativa de Venda vs Fechamento até o momento, clientes sem pedido há 60+ dias com crédito ativo, pedidos bloqueados e Top 5 saldos de Pronta Entrega (PE).",
        "frequencia": "diario",
        "horario": "07:00",
        "dias_semana": ["seg", "ter", "qua", "qui", "sex"],
        "canal": "email",
        "destinatarios_tipo": "equipe_vendas",
        "ativo": True,
        "ultima_execucao": None,
        "mensagem_template": ""
    },
    {
        "id": "ciclo-b-semanal-rep",
        "titulo": "2. Semanal de Fechamento do Representante — Balanço & Pendências",
        "descricao": "Disparo individualizado por representante (Sexta, 18h00): Fechamento acumulado e dos últimos 7 dias, pedidos retidos em análise de crédito e clientes inativos (60d+) reativados na carteira.",
        "frequencia": "semanal",
        "horario": "18:00",
        "dias_semana": ["sex"],
        "canal": "email",
        "destinatarios_tipo": "equipe_vendas",
        "ativo": True,
        "ultima_execucao": None,
        "mensagem_template": ""
    },
    {
        "id": "ciclo-c-supervisor",
        "titulo": "3. Panorama Semanal do Supervisor — Equipe & Ação × Reação = Resultado",
        "descricao": "Relatório gerencial por supervisor (Gilberto, Carol, Guilherme e Gabriel — Sexta, 18h30): Fechamento da equipe, funil Ação × Reação = Resultado, desempenho por representante e Top 5 bons clientes para reativar.",
        "frequencia": "semanal",
        "horario": "18:30",
        "dias_semana": ["sex"],
        "canal": "email",
        "destinatarios_tipo": "gestao",
        "ativo": True,
        "ultima_execucao": None,
        "mensagem_template": ""
    },
    {
        "id": "ciclo-d-diretoria",
        "titulo": "4. Relatório Executivo da Diretoria Comercial — Gilberto (gilberto.dtx@uol.com.br)",
        "descricao": "Visão executiva consolidada da empresa (Dias 15 e último dia útil, 18h00): Expectativa × Fechamento geral, mix por modalidade (Programação/PE/EXC/PIL), resultado por supervisor, ranking geral, reativações, Top 10 artigos e vendas por UF.",
        "frequencia": "quinzenal",
        "horario": "18:00",
        "dias_semana": ["dia 15", "último dia útil"],
        "canal": "email",
        "destinatarios_tipo": "gestao",
        "ativo": True,
        "ultima_execucao": None,
        "mensagem_template": ""
    }
]

EMAILS_INTERNOS_PADRAO = [
    "diretoria@designtextecidos.com.br",
    "financeiro.adm@designtextecidos.com.br",
    "pedidos@designtextecidos.com.br",
    "samuel.mc85@gmail.com"
]

EMAIL_REMETENTE_OFICIAL = config.EMAIL_REMETENTE

class RotinasSaveIn(BaseModel):
    rotinas: list[dict]

class DispararAvisoIn(BaseModel):
    assunto: str
    mensagem: str
    publico: str = "equipe_vendas"  # equipe_vendas | equipe_interna | todos
    prioridade: str | None = "normal"
    emails_extras: list[str] | None = []

class EmailsInternosIn(BaseModel):
    emails: list[str]

class RepresentanteEmailIn(BaseModel):
    codigo: str
    email: str | None = None
    telefone: str | None = None

@app.get("/conexo/rotinas-automaticas")
def get_rotinas_automaticas(ctx: dict = Depends(get_contexto)):
    tenant_id = ctx.get("tenant_id")
    t_res = supabase.table("tenants").select("conectores").eq("id", tenant_id).single().execute()
    conns = (t_res.data or {}).get("conectores") or {}
    
    rotinas = conns.get("rotinas_automaticas")
    if not rotinas:
        rotinas = ROTINAS_PADRAO
        conns["rotinas_automaticas"] = rotinas
        supabase.table("tenants").update({"conectores": conns}).eq("id", tenant_id).execute()

    emails_internos = conns.get("emails_internos") or EMAILS_INTERNOS_PADRAO

    reps_res = supabase.table("representantes").select("codigo, nome, email, ativo, supervisor").eq("ativo", True).execute()
    reps = [r for r in (reps_res.data or []) if (r.get("supervisor") or "").strip()]
    com_email = sum(1 for r in reps if r.get("email") and "@" in r["email"] and not r["email"].endswith(".internal"))
    sem_email = len(reps) - com_email

    return {
        "rotinas": rotinas,
        "emails_internos": emails_internos,
        "stats": {
            "total_reps_ativos": len(reps),
            "reps_com_email": com_email,
            "reps_sem_email": sem_email,
            "total_internos": len(emails_internos)
        }
    }

@app.post("/conexo/rotinas-automaticas")
def salvar_rotinas_automaticas(body: RotinasSaveIn, ctx: dict = Depends(get_contexto)):
    tenant_id = ctx.get("tenant_id")
    t_res = supabase.table("tenants").select("conectores").eq("id", tenant_id).single().execute()
    conns = (t_res.data or {}).get("conectores") or {}
    conns["rotinas_automaticas"] = body.rotinas

    supabase.table("tenants").update({"conectores": conns}).eq("id", tenant_id).execute()
    return {"sucesso": True, "mensagem": "Rotinas atualizadas com sucesso!"}

@app.get("/conexo/equipe-destinatarios")
def get_equipe_destinatarios(ctx: dict = Depends(get_contexto)):
    tenant_id = ctx.get("tenant_id")
    t_res = supabase.table("tenants").select("conectores").eq("id", tenant_id).single().execute()
    conns = (t_res.data or {}).get("conectores") or {}
    emails_internos = conns.get("emails_internos") or EMAILS_INTERNOS_PADRAO

    reps_res = supabase.table("representantes").select("codigo, nome, contato, email, email_login, telefone, ativo, supervisor, meta").eq("ativo", True).order("codigo").execute()
    reps = [r for r in (reps_res.data or []) if (r.get("supervisor") or "").strip()]

    return {
        "representantes": reps,
        "emails_internos": emails_internos
    }

@app.post("/conexo/equipe-destinatarios/internos")
def salvar_emails_internos(body: EmailsInternosIn, ctx: dict = Depends(get_contexto)):
    tenant_id = ctx.get("tenant_id")
    t_res = supabase.table("tenants").select("conectores").eq("id", tenant_id).single().execute()
    conns = (t_res.data or {}).get("conectores") or {}
    conns["emails_internos"] = body.emails

    supabase.table("tenants").update({"conectores": conns}).eq("id", tenant_id).execute()
    return {"sucesso": True, "mensagem": "E-mails internos atualizados com sucesso!"}

@app.post("/conexo/equipe-destinatarios/representante")
def atualizar_representante_email(body: RepresentanteEmailIn, ctx: dict = Depends(get_contexto)):
    from datetime import datetime, timezone

    email_clean = (body.email or "").strip().lower()
    if email_clean and "@" not in email_clean:
        raise HTTPException(400, "Formato de e-mail inválido. Certifique-se de incluir o '@'.")

    update_data = {
        "email": email_clean if email_clean else None,
        "updated_at": datetime.now(timezone.utc).isoformat()
    }
    if body.telefone is not None:
        update_data["telefone"] = body.telefone.strip()

    res = (
        supabase.table("representantes")
        .update(update_data)
        .eq("codigo", str(body.codigo).strip())
        .execute()
    )

    if not res.data:
        raise HTTPException(404, f"Representante com código #{body.codigo} não encontrado.")

    try:
        supabase.table("conexo_logs").insert({
            "usuario": ctx.get("email"),
            "pergunta": f"[ATUALIZAR REP {body.codigo}] email={email_clean or 'REMOVIDO'}",
            "intent": "atualizar_representante_email",
            "parametros": {"codigo": body.codigo, "email": email_clean},
            "sucesso": True
        }).execute()
    except Exception:
        pass

    return {
        "sucesso": True,
        "mensagem": f"E-mail do representante #{body.codigo} salvo com sucesso!",
        "representante": res.data[0]
    }

@app.post("/conexo/avisos/disparar")
def disparar_aviso_equipe(body: DispararAvisoIn, ctx: dict = Depends(get_contexto)):
    import httpx
    from datetime import datetime, timezone

    tenant_id = ctx.get("tenant_id")
    remetente = ctx.get("email")

    t_res = supabase.table("tenants").select("conectores, nome").eq("id", tenant_id).single().execute()
    conns = (t_res.data or {}).get("conectores") or {}
    emails_internos = conns.get("emails_internos") or EMAILS_INTERNOS_PADRAO

    destinatarios = set()

    # 1. Representantes
    if body.publico in ("equipe_vendas", "todos"):
        reps_res = supabase.table("representantes").select("email, ativo").eq("ativo", True).execute()
        for r in reps_res.data or []:
            em = (r.get("email") or "").strip().lower()
            if em and "@" in em and not em.endswith(".internal") and "sem e-mail" not in em:
                destinatarios.add(em)

    # 2. Equipe Interna
    if body.publico in ("equipe_interna", "todos"):
        for em in emails_internos:
            em_clean = em.strip().lower()
            if em_clean and "@" in em_clean:
                destinatarios.add(em_clean)

    # 3. Extras
    for em in (body.emails_extras or []):
        em_clean = em.strip().lower()
        if em_clean and "@" in em_clean:
            destinatarios.add(em_clean)

    lista_dest = list(destinatarios)
    if not lista_dest:
        raise HTTPException(400, "Nenhum e-mail de destinatário válido encontrado para o público selecionado.")

    # ── MODO DE TESTES / HOMOLOGAÇÃO ESTRITA ──
    # Por segurança operacional, NENHUM representante recebe e-mails reais durante os testes.
    # Todos os disparos (avisos, rotinas e alertas) são canalizados exclusivamente para samuel.mc85@gmail.com
    MODO_HOMOLOGACAO = True
    EMAIL_TESTE_HOMOLOGACAO = "samuel.mc85@gmail.com"
    destinatarios_originais = lista_dest

    if MODO_HOMOLOGACAO:
        lista_dest = [EMAIL_TESTE_HOMOLOGACAO]
        banner_homologacao = f"""
        <div style="background: #fef3c7; border: 2px solid #f59e0b; color: #92400e; padding: 14px 18px; border-radius: 8px; margin: 16px 32px 0; font-size: 13px; line-height: 1.5;">
          <strong>🛡️ MENSAGEM EM MODO HOMOLOGAÇÃO / TESTES:</strong><br>
          Este comunicado foi configurado para o público <strong>'{body.publico}'</strong> ({len(destinatarios_originais)} destinatários na base).<br>
          <span style="color: #b45309;">Por segurança, <strong>NENHUM representante externo recebeu este e-mail</strong>. O envio foi entregue exclusivamente para o gestor Samuel (<strong>{EMAIL_TESTE_HOMOLOGACAO}</strong>) para conferência de layout e conteúdo.</span>
        </div>
        """
    else:
        banner_homologacao = ""

    tag_prioridade = "🚨 COMUNICADO URGENTE" if body.prioridade == "urgente" else "📢 COMUNICADO OFICIAL"
    cor_badge = "#ef4444" if body.prioridade == "urgente" else "#38bdf8"
    cor_badge_txt = "#ffffff" if body.prioridade == "urgente" else "#0f172a"

    html_content = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 650px; margin: 0 auto; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; overflow: hidden; box-shadow: 0 4px 12px rgba(0,0,0,0.06);">
      <div style="background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); padding: 24px 32px; color: #ffffff;">
        <span style="display: inline-block; background: {cor_badge}; color: {cor_badge_txt}; font-size: 11px; font-weight: 700; text-transform: uppercase; padding: 4px 10px; border-radius: 9999px; letter-spacing: 0.5px; margin-bottom: 8px;">
          {tag_prioridade}
        </span>
        <h2 style="margin: 0; font-size: 20px; font-weight: 700; color: #ffffff;">{body.assunto}</h2>
        <p style="margin: 6px 0 0; font-size: 13px; color: #94a3b8;">Designtex Tecidos — Canal de Comunicação CONEXO</p>
      </div>
      {banner_homologacao}
      <div style="padding: 32px; color: #334155; font-size: 15px; line-height: 1.6; white-space: pre-line;">
        {body.mensagem}
      </div>
      <div style="background: #f8fafc; border-top: 1px solid #e2e8f0; padding: 18px 32px; font-size: 12px; color: #64748b; display: flex; justify-content: space-between; align-items: center;">
        <span>Enviado pela Gestão Comercial via <strong>CONEXO.dev</strong></span>
        <span>{datetime.now().strftime('%d/%m/%Y %H:%M')}</span>
      </div>
    </div>
    """

    resend_key = conns.get("resend_api_key") or config.RESEND_API_KEY
    remetente_tenant = conns.get("email_remetente") or EMAIL_REMETENTE_OFICIAL
    sucesso_resend = False
    erro_resend = None
    email_entregue_final = None

    if resend_key:
        try:
            headers = {
                "Authorization": f"Bearer {resend_key}",
                "Content-Type": "application/json"
            }
            if MODO_HOMOLOGACAO:
                payload = {
                    "from": remetente_tenant,
                    "to": [EMAIL_TESTE_HOMOLOGACAO],
                    "subject": f"[MODO TESTE] [{'URGENTE' if body.prioridade == 'urgente' else 'COMUNICADO'}] {body.assunto}",
                    "html": html_content
                }
                r = httpx.post("https://api.resend.com/emails", json=payload, headers=headers, timeout=10.0)
                if r.status_code in (200, 201):
                    sucesso_resend = True
                    email_entregue_final = EMAIL_TESTE_HOMOLOGACAO
                elif r.status_code == 403 and "only send testing emails" in r.text:
                    # Em conta Resend gratuita/sem domínio verificado, o Resend só aceita enviar para a conta titular
                    import re
                    m = re.search(r"\(([^)]+@gmail\.com)\)", r.text)
                    owner_email = m.group(1) if m else "design.designtextecidos@gmail.com"
                    payload["to"] = [owner_email]
                    r2 = httpx.post("https://api.resend.com/emails", json=payload, headers=headers, timeout=10.0)
                    if r2.status_code in (200, 201):
                        sucesso_resend = True
                        email_entregue_final = owner_email
                    else:
                        erro_resend = r2.text
                else:
                    erro_resend = r.text
            else:
                lote_size = 45
                for i in range(0, len(lista_dest), lote_size):
                    lote = lista_dest[i:i + lote_size]
                    payload = {
                        "from": remetente_tenant,
                        "to": ["delivered@resend.dev"],
                        "bcc": lote,
                        "subject": f"[{'URGENTE' if body.prioridade == 'urgente' else 'COMUNICADO'}] {body.assunto}",
                        "html": html_content
                    }
                    r = httpx.post("https://api.resend.com/emails", json=payload, headers=headers, timeout=10.0)
                    if r.status_code not in (200, 201):
                        erro_resend = r.text
                sucesso_resend = True
        except Exception as ex:
            erro_resend = str(ex)

    try:
        supabase.table("notificacoes").insert({
            "titulo": f"📢 {body.assunto}",
            "mensagem": body.mensagem[:250],
            "tipo": "alerta" if body.prioridade == "urgente" else "info",
            "lida": False,
            "created_at": datetime.now(timezone.utc).isoformat()
        }).execute()
    except Exception as e_notif:
        print("Aviso ao inserir notificacao:", e_notif)

    try:
        supabase.table("conexo_logs").insert({
            "usuario": remetente,
            "pergunta": f"[DISPARO AVISO] {body.assunto}",
            "intent": "disparo_aviso_equipe",
            "parametros": {
                "publico": body.publico,
                "total_destinatarios": len(lista_dest),
                "destinatarios": lista_dest,
                "prioridade": body.prioridade,
                "resend_ok": sucesso_resend,
                "erro": erro_resend
            },
            "sucesso": True
        }).execute()
    except Exception as e_log:
        print("Aviso ao registrar log:", e_log)

    return {
        "sucesso": True,
        "modo_homologacao": MODO_HOMOLOGACAO,
        "total_enviados": len(lista_dest),
        "destinatarios": lista_dest,
        "destinatarios_simulados": len(destinatarios_originais) if MODO_HOMOLOGACAO else 0,
        "resend_status": "enviado" if sucesso_resend else "simulado",
        "mensagem": (
            f"🛡️ Enviado em Modo Teste exclusivamente para {EMAIL_TESTE_HOMOLOGACAO}! Nenhum representante externo foi acionado."
            if MODO_HOMOLOGACAO
            else f"Aviso disparado com sucesso para {len(lista_dest)} destinatários da equipe!"
        )
    }

from motor_relatorios import gerar_relatorio_ciclo

class DispararRotinaIn(BaseModel):
    rotina_id: str
    titulo: str
    descricao: str | None = ""
    mensagem_template: str | None = ""
    canal: str | None = "email"
    destinatarios_tipo: str | None = "equipe_vendas"
    representante_codigo: str | None = None
    representantes_codigos: list[str] | None = None

@app.post("/conexo/rotinas/disparar-agora")
def disparar_rotina_agora(body: DispararRotinaIn, ctx: dict = Depends(get_contexto)):
    import httpx
    import time
    import threading
    from datetime import datetime, timezone

    tenant_id = ctx.get("tenant_id")
    remetente = ctx.get("email")

    t_res = supabase.table("tenants").select("conectores, nome").eq("id", tenant_id).single().execute()
    conns = (t_res.data or {}).get("conectores") or {}
    emails_internos = conns.get("emails_internos") or EMAILS_INTERNOS_PADRAO
    resend_key = conns.get("resend_api_key") or config.RESEND_API_KEY
    remetente_tenant = conns.get("email_remetente") or EMAIL_REMETENTE_OFICIAL

    MODO_HOMOLOGACAO = True
    EMAIL_TESTE_HOMOLOGACAO = "samuel.mc85@gmail.com"

    # Definir lista de alvos: [None] = Geral consolidado, ou lista de códigos de representantes
    if body.representantes_codigos and len(body.representantes_codigos) > 0:
        alvos = [str(c).strip() for c in body.representantes_codigos if str(c).strip()]
    elif body.representante_codigo and str(body.representante_codigo) not in ("todos", ""):
        alvos = [str(body.representante_codigo).strip()]
    else:
        alvos = [None]

    def _enviar_para_alvo(rep_cod):
        html_content, resumo_curto, metricas = gerar_relatorio_ciclo(
            rotina_id=body.rotina_id,
            titulo=body.titulo,
            rep_codigo=rep_cod,
            supabase_client=supabase
        )

        destinatarios = set()
        if rep_cod:
            try:
                r_res = supabase.table("representantes").select("email, ativo").eq("codigo", str(rep_cod)).single().execute()
                if r_res.data and r_res.data.get("email"):
                    em = r_res.data["email"].strip().lower()
                    if "@" in em and not em.endswith(".internal") and "sem e-mail" not in em:
                        destinatarios.add(em)
            except Exception:
                pass
        else:
            if body.destinatarios_tipo in ("equipe_vendas", "todos"):
                reps_res = supabase.table("representantes").select("email, ativo").eq("ativo", True).execute()
                for r in reps_res.data or []:
                    em = (r.get("email") or "").strip().lower()
                    if em and "@" in em and not em.endswith(".internal") and "sem e-mail" not in em:
                        destinatarios.add(em)
            if body.destinatarios_tipo in ("equipe_interna", "gestao", "todos"):
                for em in emails_internos:
                    em_clean = em.strip().lower()
                    if em_clean and "@" in em_clean:
                        destinatarios.add(em_clean)

        lista_dest = list(destinatarios) or [remetente or EMAIL_TESTE_HOMOLOGACAO]
        if MODO_HOMOLOGACAO:
            lista_dest_envio = [EMAIL_TESTE_HOMOLOGACAO]
        else:
            lista_dest_envio = lista_dest

        rep_tag = f" — #{rep_cod} {metricas.get('rep_nome')}" if rep_cod else " — Geral"
        subject_email = f"⚡ [{body.titulo.split('—')[0].strip()}]{rep_tag}"

        ok = False
        entregue = None
        err = None
        if resend_key:
            try:
                headers = {
                    "Authorization": f"Bearer {resend_key}",
                    "Content-Type": "application/json"
                }
                if MODO_HOMOLOGACAO:
                    payload = {
                        "from": remetente_tenant,
                        "to": [EMAIL_TESTE_HOMOLOGACAO],
                        "subject": subject_email,
                        "html": html_content
                    }
                    r = httpx.post("https://api.resend.com/emails", json=payload, headers=headers, timeout=15.0)
                    if r.status_code in (200, 201):
                        ok = True
                        entregue = EMAIL_TESTE_HOMOLOGACAO
                    else:
                        err = r.text
                else:
                    lote_size = 45
                    for i in range(0, len(lista_dest_envio), lote_size):
                        lote = lista_dest_envio[i:i + lote_size]
                        payload = {
                            "from": remetente_tenant,
                            "to": ["delivered@resend.dev"],
                            "bcc": lote,
                            "subject": subject_email,
                            "html": html_content
                        }
                        r = httpx.post("https://api.resend.com/emails", json=payload, headers=headers, timeout=15.0)
                        if r.status_code not in (200, 201):
                            err = r.text
                    ok = True
                    entregue = f"{len(lista_dest_envio)} destinatários"
            except Exception as ex:
                err = str(ex)
        return ok, entregue, err, metricas, resumo_curto, len(lista_dest)

    agora_iso = datetime.now(timezone.utc).isoformat()
    em_background = len(alvos) > 3

    if em_background:
        def _worker_lote():
            for idx, cod in enumerate(alvos):
                try:
                    _enviar_para_alvo(cod)
                except Exception as ex_w:
                    print(f"Erro envio lote rep {cod}:", ex_w)
                if idx < len(alvos) - 1:
                    time.sleep(0.55)

        threading.Thread(target=_worker_lote, daemon=True).start()
        sucesso_resend = True
        email_entregue_final = EMAIL_TESTE_HOMOLOGACAO
        erro_resend = None
        metricas = {"rep_nome": f"{len(alvos)} representantes selecionados"}
        resumo_curto = f"Disparo em lote para {len(alvos)} representantes."
        total_orig = len(alvos)
    else:
        sucessos = 0
        ultimo_erro = None
        metricas = {}
        resumo_curto = ""
        email_entregue_final = EMAIL_TESTE_HOMOLOGACAO
        total_orig = 0
        for idx, cod in enumerate(alvos):
            ok, entregue, err, m, r_curto, n_dest = _enviar_para_alvo(cod)
            if ok:
                sucessos += 1
            if err:
                ultimo_erro = err
            if entregue:
                email_entregue_final = entregue
            metricas = m
            resumo_curto = r_curto
            total_orig += n_dest
            if idx < len(alvos) - 1:
                time.sleep(0.4)
        sucesso_resend = sucessos > 0
        erro_resend = ultimo_erro

    try:
        rotinas = conns.get("rotinas_automaticas") or []
        for r in rotinas:
            if r.get("id") == body.rotina_id:
                r["ultima_execucao"] = agora_iso
                r["ultimo_envio_modo"] = "manual"
                r["ultimo_rep_simulado"] = ", ".join(alvos) if alvos != [None] else "Geral"
        conns["rotinas_automaticas"] = rotinas
        supabase.table("tenants").update({"conectores": conns}).eq("id", tenant_id).execute()
    except Exception as e_up:
        print("Erro ao atualizar data da rotina:", e_up)

    try:
        supabase.table("notificacoes").insert({
            "titulo": f"⚡ Relatório Enviado: {body.titulo}",
            "mensagem": f"Disparo ({len(alvos)} alvo(s)): {resumo_curto}",
            "tipo": "info",
            "lida": False,
            "created_at": agora_iso
        }).execute()
    except Exception:
        pass

    try:
        supabase.table("conexo_logs").insert({
            "usuario": remetente,
            "pergunta": f"[DISPARO ROTINA AGORA] {body.titulo} (Alvos: {', '.join([str(a or 'Geral') for a in alvos[:10]])})",
            "intent": "disparo_rotina_manual",
            "parametros": {
                "rotina_id": body.rotina_id,
                "titulo": body.titulo,
                "alvos": alvos,
                "em_background": em_background,
                "resend_ok": sucesso_resend,
                "email_entregue": email_entregue_final,
                "erro": erro_resend
            },
            "sucesso": True
        }).execute()
    except Exception:
        pass

    if em_background:
        msg_retorno = (
            f"🚀 {len(alvos)} relatórios individualizados de '{body.titulo.split('—')[0].strip()}' "
            f"estão sendo gerados e enviados um a um para {EMAIL_TESTE_HOMOLOGACAO}!"
        )
    elif len(alvos) > 1:
        msg_retorno = (
            f"⚡ {len(alvos)} relatórios individualizados de '{body.titulo.split('—')[0].strip()}' "
            f"entregues com sucesso em {email_entregue_final}!"
        )
    else:
        alvo_desc = f"para #{alvos[0]} ({metricas.get('rep_nome')})" if alvos[0] else "Consolidado Geral"
        msg_retorno = (
            f"⚡ {body.titulo.split('—')[0].strip()} ({alvo_desc}) gerado e entregue com sucesso em {email_entregue_final}!"
            if sucesso_resend
            else f"⚠️ Disparo registrado no sistema (Verifique a configuração do Resend)."
        )

    return {
        "sucesso": True,
        "modo_homologacao": MODO_HOMOLOGACAO,
        "total_enviados": len(alvos),
        "em_background": em_background,
        "destinatarios": [EMAIL_TESTE_HOMOLOGACAO] if MODO_HOMOLOGACAO else [],
        "destinatarios_simulados": total_orig if MODO_HOMOLOGACAO else 0,
        "resend_status": "enviado" if sucesso_resend else "simulado",
        "email_entregue": email_entregue_final,
        "representante_analisado": metricas.get("rep_nome"),
        "resumo_analitico": resumo_curto,
        "ultima_execucao": agora_iso,
        "mensagem": msg_retorno
    }


# ─────────────────────────────────────────────────
# Webhook da Agente DEISE (WhatsApp / Atendimento a Clientes)
# ─────────────────────────────────────────────────

@app.post("/conexo/whatsapp/deise")
async def webhook_whatsapp_deise(payload: dict):
    """
    Webhook receptor de mensagens do WhatsApp (WAHA / Evolution API / Z-API / Meta).
    Garante isolamento estrito de dados (Zero-Leak) e responde via DeiseService.
    """
    import re, urllib.request, json, os
    
    # 1. Normalização do payload (Suporta WAHA, Evolution e Z-API)
    waha_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    data = waha_payload or payload.get("data") or payload

    # Se for mensagem enviada pela própria Deise (fromMe), ignora para evitar loop
    if waha_payload.get("fromMe") is True or data.get("fromMe") is True:
        return {"ignorado": True, "motivo": "fromMe"}

    remetente = (
        waha_payload.get("from") or 
        data.get("remoteJid") or 
        data.get("sender") or 
        data.get("phone") or 
        payload.get("phone") or ""
    )
    
    msg_obj = data.get("message") if isinstance(data.get("message"), dict) else {}
    texto = (
        waha_payload.get("body") or 
        data.get("body") or 
        msg_obj.get("conversation") or 
        msg_obj.get("extendedTextMessage", {}).get("text") or 
        data.get("text") or 
        payload.get("text") or ""
    )

    texto_limpo = str(texto).strip()
    if not texto_limpo or not remetente:
        return {"ignorado": True, "motivo": "sem texto ou remetente"}

    # 2. Identificação de código de cliente se informado no texto ou no payload
    match_cod = re.search(r"Código:?\s*(\d+)", texto_limpo, re.IGNORECASE) or re.search(r"Cod\s*(\d+)", texto_limpo, re.IGNORECASE)
    cliente_cod = (
        match_cod.group(1) if match_cod 
        else str(payload.get("cliente_codigo") or data.get("cliente_codigo") or "14")
    )

    # 3. Processamento inteligente da DEISE com gestão de estado de diálogo
    resposta_texto = DeiseService.atender(remetente=remetente, texto=texto_limpo, cliente_cod=cliente_cod)

    # 4. Envio automático de volta para o WhatsApp do cliente via WAHA (se não for requisição interna do portal)
    waha_url = os.getenv("WAHA_SERVER_URL", "https://deise-zap.onrender.com")
    waha_key = os.getenv("WAHA_API_KEY", "deise2026")
    
    try:
        send_url = f"{waha_url}/api/sendText"
        post_data = json.dumps({
            "chatId": remetente,
            "text": resposta_texto,
            "session": "default"
        }).encode("utf-8")
        
        req = urllib.request.Request(
            send_url,
            data=post_data,
            headers={
                "Content-Type": "application/json",
                "X-Api-Key": waha_key,
                "User-Agent": "Mozilla/5.0"
            },
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(f"[DEISE WAHA] Resposta enviada com sucesso para {remetente}: status {resp.status}")
    except Exception as e:
        print(f"[DEISE WAHA] Erro ao disparar envio via WAHA: {e}")

    return {
        "sucesso": True,
        "remetente": remetente,
        "resposta": resposta_texto
    }


# ─────────────────────────────────────────────────
# Motor de Agendamento Automático das Rotinas (Piloto & Produção)
# ─────────────────────────────────────────────────

import threading as _threading

_LOCK_CRON_ROTINAS = _threading.Lock()
CRON_SECRET_PADRAO = "conexo-cron-dsm-2026"


def _eh_dia_executivo_diretoria(dt_hoje) -> bool:
    """
    Verifica se hoje é dia de fechamento quinzenal (dia 15 ou dia útil imediato)
    ou fechamento mensal (último dia útil do mês).
    """
    import calendar
    from datetime import date
    from motor_relatorios import FERIADOS_NACIONAIS_FIXOS

    ano, mes, dia = dt_hoje.year, dt_hoje.month, dt_hoje.day
    if dt_hoje.weekday() >= 5 or (mes, dia) in FERIADOS_NACIONAIS_FIXOS:
        return False

    # 1. Dia 15 útil (se 15 cair no sábado -> 14 sexta; se domingo -> 16 segunda)
    dt_15 = date(ano, mes, 15)
    if dt_15.weekday() == 5:
        dia_quinzena = 14
    elif dt_15.weekday() == 6:
        dia_quinzena = 16
    else:
        dia_quinzena = 15

    # 2. Último dia útil do mês
    ult_dia_mes = calendar.monthrange(ano, mes)[1]
    ultimo_util = ult_dia_mes
    for d in range(ult_dia_mes, 0, -1):
        cand = date(ano, mes, d)
        if cand.weekday() < 5 and (mes, d) not in FERIADOS_NACIONAIS_FIXOS:
            ultimo_util = d
            break

    return dia in (dia_quinzena, ultimo_util)


def _deve_executar_rotina_agora(rotina: dict, agora_brt) -> bool:
    """
    Avalia se a rotina ativa deve disparar neste momento em Horário de Brasília,
    respeitando janela de 3h após o horário configurado e deduplicação diária.
    """
    if not rotina.get("ativo"):
        return False

    hoje_iso = agora_brt.strftime("%Y-%m-%d")
    if rotina.get("ultima_data_automatica") == hoje_iso:
        return False

    # Validar janela de horário (HH:MM até HH:MM + 180 min)
    horario_str = str(rotina.get("horario") or "07:00").strip()
    try:
        partes = horario_str.split(":")
        alvo_min = int(partes[0]) * 60 + int(partes[1])
    except Exception:
        alvo_min = 7 * 60

    agora_min = agora_brt.hour * 60 + agora_brt.minute
    if not (alvo_min <= agora_min <= alvo_min + 180):
        return False

    # Validar dia da semana / quinzena / último dia útil
    rid = str(rotina.get("id") or "").lower()
    freq = str(rotina.get("frequencia") or "").lower()
    if "dir" in rid or freq in ("quinzenal", "mensal"):
        return _eh_dia_executivo_diretoria(agora_brt.date())

    mapa_sem = {0: "seg", 1: "ter", 2: "qua", 3: "qui", 4: "sex", 5: "sab", 6: "dom"}
    dia_atual = mapa_sem[agora_brt.weekday()]
    dias_cfg = [str(d).strip().lower()[:3] for d in (rotina.get("dias_semana") or [])]
    return dia_atual in dias_cfg


def processar_rotinas_agendadas(forcar_verificacao: bool = False) -> dict:
    """
    Verifica todos os tenants e dispara automaticamente as rotinas agendadas vencidas.
    Em modo piloto (config_envio_piloto.modo_piloto_exclusivo = True), dispara:
      - Diário Matinal e Semanal Fechamento apenas do representante #110000001 (Designtex)
      - Panorama Semanal do Supervisor (Gilberto)
      - Relatório Executivo da Diretoria
    entregando TODOS exclusivamente em samuel.mc85@gmail.com.
    """
    import httpx
    import time
    from datetime import datetime, timedelta, timezone

    if not _LOCK_CRON_ROTINAS.acquire(blocking=False):
        return {"sucesso": True, "status": "em_execucao_concorrente", "disparados": 0}

    TZ_BRT = timezone(timedelta(hours=-3))
    agora_brt = datetime.now(TZ_BRT)
    agora_utc_iso = datetime.now(timezone.utc).isoformat()
    hoje_iso = agora_brt.strftime("%Y-%m-%d")
    disparos_realizados = []

    try:
        tenants_res = supabase.table("tenants").select("id, nome, ativo, conectores").eq("ativo", True).execute()
        tenants = tenants_res.data or []

        for tenant in tenants:
            tenant_id = tenant["id"]
            conns = tenant.get("conectores") or {}
            rotinas = conns.get("rotinas_automaticas") or []
            if not rotinas:
                continue

            resend_key = conns.get("resend_api_key") or config.RESEND_API_KEY
            remetente_tenant = conns.get("email_remetente") or EMAIL_REMETENTE_OFICIAL
            if not resend_key:
                continue

            # Configuração de Piloto / Homologação Exclusiva
            piloto_cfg = conns.get("config_envio_piloto") or {
                "ativo": True,
                "modo_piloto_exclusivo": True,
                "email_exclusivo_piloto": "samuel.mc85@gmail.com",
                "representantes_piloto": ["110000001"],
                "supervisores_piloto": ["Gilberto"],
                "receber_diretoria": True,
            }
            modo_piloto = bool(piloto_cfg.get("modo_piloto_exclusivo", True))
            email_piloto = str(piloto_cfg.get("email_exclusivo_piloto") or "samuel.mc85@gmail.com").strip()
            reps_piloto = [str(c) for c in (piloto_cfg.get("representantes_piloto") or ["110000001"])]
            sups_piloto = [str(s) for s in (piloto_cfg.get("supervisores_piloto") or ["Gilberto"])]

            alterou_conns = False

            for r in rotinas:
                if not _deve_executar_rotina_agora(r, agora_brt):
                    continue

                rid = str(r.get("id") or "").lower()
                titulo = str(r.get("titulo") or "Relatório Automático CONEXO")

                # Marcar imediatamente no banco antes do envio para evitar duplicidade
                r["ultima_data_automatica"] = hoje_iso
                r["ultima_execucao"] = agora_utc_iso
                r["ultimo_envio_modo"] = "automatico_agendado"
                conns["rotinas_automaticas"] = rotinas
                supabase.table("tenants").update({"conectores": conns}).eq("id", tenant_id).execute()
                alterou_conns = True

                tarefas_envio = []  # lista de tuplas (rep_cod, sup_nome, dest_list)
                if modo_piloto:
                    if "dir" in rid or "diretoria" in titulo.lower():
                        if piloto_cfg.get("receber_diretoria", True):
                            tarefas_envio.append((None, None, [email_piloto]))
                    elif "sup" in rid or "supervisor" in titulo.lower():
                        for sup_n in sups_piloto:
                            tarefas_envio.append((None, sup_n, [email_piloto]))
                    else:
                        for rep_c in reps_piloto:
                            tarefas_envio.append((rep_c, None, [email_piloto]))
                else:
                    # Produção completa (quando liberada futuramente pelo gestor)
                    if "dir" in rid or "diretoria" in titulo.lower():
                        tarefas_envio.append((None, None, ["gilberto.dtx@uol.com.br"]))
                    elif "sup" in rid or "supervisor" in titulo.lower():
                        for sup_n in ["Gilberto", "Carol", "Guilherme", "Gabriel"]:
                            tarefas_envio.append((None, sup_n, [email_piloto]))
                    else:
                        reps_ativos = supabase.table("representantes").select("codigo, email, supervisor").eq("ativo", True).execute().data or []
                        for ra in reps_ativos:
                            if not (ra.get("supervisor") or "").strip():
                                continue
                            em_r = str(ra.get("email") or "").strip().lower()
                            if "@" in em_r and not em_r.endswith(".internal"):
                                tarefas_envio.append((str(ra["codigo"]), None, [em_r]))

                enviados_rotina = 0
                ultimo_erro = None
                for idx_t, (rep_c, sup_n, dests) in enumerate(tarefas_envio):
                    try:
                        html_content, resumo_curto, metricas = gerar_relatorio_ciclo(
                            rotina_id=r.get("id", ""),
                            titulo=titulo,
                            rep_codigo=rep_c,
                            supabase_client=supabase,
                            supervisor_nome=sup_n,
                        )
                        if rep_c:
                            tag_assunto = f" — #{rep_c} {metricas.get('rep_nome')}"
                        elif sup_n:
                            tag_assunto = f" — Supervisor {sup_n}"
                        else:
                            tag_assunto = " — Diretoria"
                        subject_email = f"⏰ [{titulo.split('—')[0].strip()}]{tag_assunto}"

                        resp_http = httpx.post(
                            "https://api.resend.com/emails",
                            json={
                                "from": remetente_tenant,
                                "to": dests,
                                "subject": subject_email,
                                "html": html_content,
                            },
                            headers={
                                "Authorization": f"Bearer {resend_key}",
                                "Content-Type": "application/json",
                            },
                            timeout=20.0,
                        )
                        if resp_http.status_code in (200, 201):
                            enviados_rotina += 1
                            disparos_realizados.append({
                                "rotina_id": r.get("id"),
                                "alvo": rep_c or sup_n or "Diretoria",
                                "destinatarios": dests,
                                "resumo": resumo_curto,
                            })
                        else:
                            ultimo_erro = resp_http.text
                    except Exception as ex_env:
                        ultimo_erro = str(ex_env)

                    if idx_t < len(tarefas_envio) - 1:
                        time.sleep(0.55)

                # Se todas as tentativas falharem por erro transitório de rede, libera nova tentativa no próximo ciclo de 5 min
                if tarefas_envio and enviados_rotina == 0:
                    r["ultima_data_automatica"] = None
                    conns["rotinas_automaticas"] = rotinas
                    supabase.table("tenants").update({"conectores": conns}).eq("id", tenant_id).execute()
                else:
                    try:
                        supabase.table("conexo_logs").insert({
                            "usuario": "cron_automatico@conexo.dev",
                            "pergunta": f"[CRON AUTOMÁTICO] {titulo}",
                            "intent": "disparo_rotina_automatico",
                            "parametros": {
                                "rotina_id": r.get("id"),
                                "data_brt": hoje_iso,
                                "enviados": enviados_rotina,
                                "modo_piloto": modo_piloto,
                                "erro": ultimo_erro,
                            },
                            "sucesso": enviados_rotina > 0,
                        }).execute()
                    except Exception:
                        pass

            if alterou_conns:
                supabase.table("tenants").update({"conectores": conns}).eq("id", tenant_id).execute()

        return {
            "sucesso": True,
            "agora_brt": agora_brt.strftime("%Y-%m-%d %H:%M:%S"),
            "disparados": len(disparos_realizados),
            "detalhes": disparos_realizados,
        }
    finally:
        _LOCK_CRON_ROTINAS.release()


@app.post("/conexo/cron/processar-rotinas")
def endpoint_cron_rotinas(x_cron_secret: str | None = Header(default=None)):
    import os
    segredo_esperado = os.getenv("CONEXO_CRON_SECRET", CRON_SECRET_PADRAO)
    if x_cron_secret != segredo_esperado:
        raise HTTPException(403, "Segredo de cron inválido.")
    return processar_rotinas_agendadas()


@app.on_event("startup")
def _iniciar_scheduler_background():
    import time

    def _loop_agendador():
        time.sleep(10)
        while True:
            try:
                processar_rotinas_agendadas()
            except Exception as ex_sched:
                print("[SCHEDULER CONEXO] Erro no loop:", ex_sched)
            time.sleep(60)

    t = _threading.Thread(target=_loop_agendador, daemon=True)
    t.start()


# ─────────────────────────────────────────────────
# Health check
# ─────────────────────────────────────────────────

@app.get("/health")
def health():
    return {"status": "ok", "service": "CONEXO API", "version": "2.0"}
