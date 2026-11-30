"""Cliente do diretório da Nimbus, sempre pelo servidor MCP (nunca lendo dados/diretorio.json).

Cada consulta abre uma sessão MCP por streamable HTTP e chama uma das ferramentas do servidor
(`listar_times`, `consultar_time`, `listar_cargos`, `consultar_colaborador`). O servidor
registra cada chamada em `var/diretorio-consultas.log`.
"""

from __future__ import annotations

import json
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from . import config


class DiretorioIndisponivel(RuntimeError):
    pass


async def _chamar(ferramenta: str, argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        async with streamablehttp_client(config.DIRETORIO_MCP_URL) as (leitura, escrita, _):
            async with ClientSession(leitura, escrita) as sessao:
                await sessao.initialize()
                resultado = await sessao.call_tool(ferramenta, argumentos or {})
    except Exception as erro:  # conexão recusada, timeout, protocolo
        raise DiretorioIndisponivel(f"diretório MCP indisponível em {config.DIRETORIO_MCP_URL}: {erro}") from erro
    if resultado.isError:
        raise DiretorioIndisponivel(f"a ferramenta {ferramenta} respondeu erro: {resultado.content}")
    dados = resultado.structuredContent
    if dados is None:
        dados = json.loads(resultado.content[0].text)
    if isinstance(dados, dict) and set(dados) == {"result"}:
        dados = dados["result"]
    return dados


async def listar_times() -> list[dict[str, Any]]:
    return (await _chamar("listar_times"))["times"]


async def consultar_time(nome_ou_id: str) -> dict[str, Any] | None:
    dados = await _chamar("consultar_time", {"nome_ou_id": nome_ou_id})
    return dados if dados.get("encontrado") else None


async def listar_cargos() -> dict[str, Any]:
    return await _chamar("listar_cargos")


async def consultar_colaborador(nome_ou_email: str) -> dict[str, Any] | None:
    dados = await _chamar("consultar_colaborador", {"nome_ou_email": nome_ou_email})
    return dados if dados.get("encontrado") else None
