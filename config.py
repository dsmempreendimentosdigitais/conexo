import os
from dotenv import load_dotenv

load_dotenv()

class Config:
    OPENAI_API_KEY   = os.environ.get("GEMINI_API_KEY") or os.environ.get("OPENAI_API_KEY", "")
    SUPABASE_URL     = os.environ.get("SUPABASE_URL", "")
    SUPABASE_KEY     = os.environ.get("SUPABASE_SERVICE_KEY", os.environ.get("SUPABASE_KEY", ""))  # service_role (backend)
    
    # Detecção automática de chave Gemini para usar a API de compatibilidade da Google
    IS_GEMINI        = OPENAI_API_KEY.startswith("AIzaSy") or OPENAI_API_KEY.startswith("AQ.")
    OPENAI_BASE_URL  = "https://generativelanguage.googleapis.com/v1beta/openai/" if IS_GEMINI else None
    
    MODEL_ROUTER     = os.environ.get("MODEL_ROUTER") or ("gemini-3.5-flash-lite" if IS_GEMINI else "gpt-4o-mini")
    MODEL_FORMATTER  = os.environ.get("MODEL_FORMATTER") or ("gemini-3.5-flash" if IS_GEMINI else "gpt-4o")

    EMPRESA          = os.environ.get("CONEXO_EMPRESA_PADRAO", "Designtex Tecidos")
    TIMEZONE         = "America/Sao_Paulo"

    # Chave de admin (só você tem — protege os endpoints de onboarding)
    ADMIN_KEY        = os.environ.get("CONEXO_ADMIN_KEY", "conexo-admin-key-segura-2026")

    # Tavily — web search para inteligência de mercado (fase 2)
    TAVILY_API_KEY   = os.environ.get("TAVILY_API_KEY", "")

    # Resend — disparos de e-mail transacionais e comunicados
    RESEND_API_KEY   = os.environ.get("RESEND_API_KEY", "")
    EMAIL_REMETENTE  = os.environ.get("EMAIL_REMETENTE", "Inteligência Comercial Designtex <comercial@designtextecidos.com.br>")

config = Config()
