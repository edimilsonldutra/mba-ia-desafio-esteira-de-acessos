"""API da esteira de acessos (contrato do enunciado), sobre o Runner do ADK.

Cada pedido é uma sessão do ADK (`pedido_id` = id da sessão), guardada em SQLite pelo
DatabaseSessionService. Uma chamada devolve quando o workflow termina ou quando ele pausa
esperando uma resposta humana. A resposta retoma a mesma execução: a API manda ao Runner um
`function_response` com o id da pendência, que é o `interrupt_id` do RequestInput.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.genai import types
from pydantic import BaseModel, Field

from . import armazenamento, config
from .auditoria import AuditoriaPlugin
from .workflow import esteira

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("esteira.api")

NOME_APP = "esteira_de_acessos"
USUARIO = "rh"

servico_sessoes = DatabaseSessionService(db_url=f"sqlite+aiosqlite:///{config.BANCO_SESSOES.as_posix()}")
runner = Runner(app=App(name=NOME_APP, root_agent=esteira, plugins=[AuditoriaPlugin()]),
                session_service=servico_sessoes)

# O avaliador abre um pedido por vez; a trava evita que duas respostas iguais retomem a
# mesma pausa ao mesmo tempo.
_trava = asyncio.Lock()


@asynccontextmanager
async def ciclo_de_vida(_: FastAPI):
    armazenamento.iniciar()
    yield


app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo_de_vida)


class NovoPedido(BaseModel):
    texto: str = Field(min_length=1)


class Resposta(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


def objeto_do_pedido(pedido_id: str) -> dict[str, Any]:
    registro = armazenamento.pedido(pedido_id)
    pendencia = armazenamento.pendencia_aberta(pedido_id)
    situacao = registro["situacao"]
    if situacao == "processando":
        situacao = "aguardando_resposta" if pendencia else "falhou"
    return {
        "pedido_id": pedido_id,
        "situacao": situacao,
        "pendencia": pendencia,
        "pedido": registro["pedido"],
        "acessos": armazenamento.acessos(pedido_id),
    }


async def executar(pedido_id: str, mensagem: types.Content) -> None:
    try:
        async for _ in runner.run_async(user_id=USUARIO, session_id=pedido_id, new_message=mensagem):
            pass
    except Exception as erro:  # noqa: BLE001 - qualquer erro do workflow termina o pedido como falhou
        log.exception("pedido %s falhou", pedido_id)
        armazenamento.registrar(pedido_id, "falha", {"erro": f"{type(erro).__name__}: {erro}"})
        if armazenamento.pendencia_aberta(pedido_id) is None:
            armazenamento.definir_situacao(pedido_id, "falhou")
        return
    registro = armazenamento.pedido(pedido_id)
    if registro["situacao"] == "processando" and armazenamento.pendencia_aberta(pedido_id) is None:
        armazenamento.registrar(pedido_id, "falha", {"erro": "o workflow terminou sem concluir"})
        armazenamento.definir_situacao(pedido_id, "falhou")


@app.post("/pedidos", status_code=201)
async def abrir_pedido(corpo: NovoPedido) -> dict[str, Any]:
    pedido_id = uuid.uuid4().hex
    async with _trava:
        armazenamento.criar_pedido(pedido_id, corpo.texto)
        armazenamento.registrar(pedido_id, "pedido_recebido", {"texto": corpo.texto})
        await servico_sessoes.create_session(app_name=NOME_APP, user_id=USUARIO, session_id=pedido_id)
        await executar(pedido_id, types.Content(role="user", parts=[types.Part(text=corpo.texto)]))
        return objeto_do_pedido(pedido_id)


def _validar_resposta(tipo: str, resposta: dict[str, Any]) -> dict[str, Any]:
    if tipo == "aprovacao":
        if not isinstance(resposta.get("aprovado"), bool):
            raise HTTPException(status_code=422, detail='a resposta de aprovação é {"aprovado": true} ou {"aprovado": false}')
        return {"aprovado": resposta["aprovado"]}
    texto = resposta.get("texto")
    if not isinstance(texto, str) or not texto.strip():
        raise HTTPException(status_code=422, detail='a resposta a um dado faltante é {"texto": "..."}')
    return {"texto": texto.strip()}


@app.post("/pedidos/{pedido_id}/respostas")
async def responder(pedido_id: str, corpo: Resposta) -> Any:
    async with _trava:
        if armazenamento.pedido(pedido_id) is None:
            raise HTTPException(status_code=404, detail="pedido não encontrado")
        pendencia = armazenamento.pendencia_aberta(pedido_id)
        if pendencia is None or pendencia["id"] != corpo.pendencia_id:
            return JSONResponse(status_code=409, content={"detail": "não existe pendência com esse id nesse pedido"})
        resposta = _validar_resposta(pendencia["tipo"], corpo.resposta)
        if not armazenamento.fechar_pendencia(pendencia["id"], resposta):
            return JSONResponse(status_code=409, content={"detail": "não existe pendência com esse id nesse pedido"})
        etapa = "decisao_recebida_do_gestor" if pendencia["tipo"] == "aprovacao" else "resposta_do_rh"
        armazenamento.registrar(pedido_id, etapa, {"pendencia_id": pendencia["id"], "resposta": resposta})
        mensagem = types.Content(role="user", parts=[types.Part(function_response=types.FunctionResponse(
            id=pendencia["id"], name="adk_request_input", response=resposta))])
        await executar(pedido_id, mensagem)
        return objeto_do_pedido(pedido_id)


@app.get("/pedidos/{pedido_id}")
async def consultar(pedido_id: str) -> dict[str, Any]:
    if armazenamento.pedido(pedido_id) is None:
        raise HTTPException(status_code=404, detail="pedido não encontrado")
    return objeto_do_pedido(pedido_id)


@app.get("/pedidos/{pedido_id}/trilha")
async def consultar_trilha(pedido_id: str) -> list[dict[str, Any]]:
    if armazenamento.pedido(pedido_id) is None:
        raise HTTPException(status_code=404, detail="pedido não encontrado")
    return armazenamento.trilha(pedido_id)
