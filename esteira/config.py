"""Configuração da esteira, lida do ambiente (.env na raiz do projeto)."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

# Modelo do agente que lê o pedido. A escolha está no README (seção Arquitetura).
MODELO = os.environ.get("ESTEIRA_MODELO", "gemini-3.5-flash-lite")

SISTEMAS_URL = os.environ.get("NIMBUS_SISTEMAS_URL", "http://localhost:8100")
DIRETORIO_MCP_URL = os.environ.get("NIMBUS_DIRETORIO_URL", "http://localhost:8765/mcp")

API_HOST = os.environ.get("ESTEIRA_HOST", "127.0.0.1")
API_PORTA = int(os.environ.get("ESTEIRA_PORTA", "8000"))

# A política é lida do arquivo de dados do repositório; o diretório, nunca: só pelo MCP.
CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"

VAR = RAIZ / "var"
BANCO_PEDIDOS = VAR / "esteira.db"
BANCO_SESSOES = VAR / "esteira-sessoes.db"

DOMINIO_EMAIL = "nimbus.dev"

# Retentativa de cada chamada de escrita aos sistemas (garantia 3).
TENTATIVAS_POR_CHAMADA = int(os.environ.get("ESTEIRA_TENTATIVAS", "8"))
ESPERA_INICIAL_S = float(os.environ.get("ESTEIRA_ESPERA_INICIAL", "0.5"))
ESPERA_MAXIMA_S = 4.0
