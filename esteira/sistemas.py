"""Garantia 3: cada acesso acontece uma vez só, mesmo com os sistemas falhando.

Cada sistema da Nimbus trata a chamada repetida de um jeito, então cada operação aqui é
idempotente do jeito que aquele sistema permite:

- e-mail: `409` na criação quer dizer que a conta já existe, e isso conta como feito;
- GitHub: `PUT` é idempotente por natureza;
- chat: consulta antes de escrever e manda `Idempotency-Key` fixa por pedido, canal e pessoa,
  então uma repetição devolve o registro anterior em vez de criar outro;
- nuvem: não tem chave de idempotência, então nunca escreve sem antes conferir. Depois de
  qualquer erro (`503`, `504`, timeout), consulta de novo antes de repetir: se a atribuição
  já está lá (o `504` que gravou), não repete.

Toda chamada, com o resultado, vai para a trilha do pedido. Falha transitória é repetida com
espera crescente; se esgotar, levanta `SistemaFalhou`, e o nó inteiro ainda pode ser repetido
pelo `RetryConfig` do workflow, porque todas as operações conferem o estado antes de escrever.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from . import armazenamento, config


class SistemaFalhou(RuntimeError):
    pass


_cliente: httpx.AsyncClient | None = None


def cliente() -> httpx.AsyncClient:
    global _cliente
    if _cliente is None:
        _cliente = httpx.AsyncClient(base_url=config.SISTEMAS_URL, timeout=15.0)
    return _cliente


async def _ler(pedido_id: str, sistema: str, caminho: str, params: dict | None = None) -> Any:
    resposta = await cliente().get(caminho, params=params)
    resposta.raise_for_status()
    return resposta.json()


async def _escrever(
    pedido_id: str,
    sistema: str,
    operacao: str,
    recurso: str,
    enviar: Callable[[], Awaitable[httpx.Response]],
    aceitos: dict[int, str],
    ja_feito: Callable[[], Awaitable[bool]] | None = None,
) -> str:
    """Faz uma escrita com retentativa. Devolve o resultado (criado, ja_existia, removido...).

    `ja_feito` é a conferência feita antes de repetir: se o efeito já aconteceu (porque o
    sistema gravou e respondeu erro), a operação termina sem escrever de novo.
    """
    espera = config.ESPERA_INICIAL_S
    for tentativa in range(1, config.TENTATIVAS_POR_CHAMADA + 1):
        if tentativa > 1 and ja_feito is not None and await ja_feito():
            armazenamento.registrar(pedido_id, "chamada_sistema", {
                "sistema": sistema, "operacao": operacao, "recurso": recurso, "tentativa": tentativa,
                "resultado": "ja_aplicado_conferido", "observacao": "efeito encontrado na conferência após erro"})
            return "ja_existia"
        try:
            resposta = await enviar()
            status = resposta.status_code
        except httpx.HTTPError as erro:
            status, resposta = None, None
            detalhe_erro = f"{type(erro).__name__}: {erro}"
        if status in aceitos:
            resultado = aceitos[status]
            if callable(resultado):
                resultado = resultado(resposta)
            armazenamento.registrar(pedido_id, "chamada_sistema", {
                "sistema": sistema, "operacao": operacao, "recurso": recurso, "tentativa": tentativa,
                "status": status, "resultado": resultado})
            return resultado
        armazenamento.registrar(pedido_id, "chamada_sistema", {
            "sistema": sistema, "operacao": operacao, "recurso": recurso, "tentativa": tentativa,
            "status": status, "resultado": "falha_transitoria",
            "erro": detalhe_erro if status is None else resposta.text[:200]})
        if status is not None and status < 500:
            raise SistemaFalhou(f"{sistema} {operacao} {recurso}: status inesperado {status}")
        await asyncio.sleep(espera)
        espera = min(espera * 2, config.ESPERA_MAXIMA_S)
    raise SistemaFalhou(f"{sistema} {operacao} {recurso}: sem sucesso em {config.TENTATIVAS_POR_CHAMADA} tentativas")


# E-mail

async def criar_email(pedido_id: str, email: str) -> str:
    return await _escrever(pedido_id, "email", "criar_conta", email,
                           lambda: cliente().post("/email/contas", json={"email": email}),
                           {201: "criado", 409: "ja_existia"})


async def remover_email(pedido_id: str, email: str) -> str:
    return await _escrever(pedido_id, "email", "remover_conta", email,
                           lambda: cliente().delete(f"/email/contas/{email}"),
                           {204: "removido", 404: "nao_encontrado"})


# GitHub

async def adicionar_github(pedido_id: str, time: str, email: str) -> str:
    return await _escrever(pedido_id, "github", "adicionar_membro", time,
                           lambda: cliente().put(f"/github/times/{time}/membros/{email}"),
                           {200: lambda r: "ja_existia" if r.json().get("ja_era_membro") else "criado"})


async def remover_github(pedido_id: str, time: str, email: str) -> str:
    membros = (await _ler(pedido_id, "github", f"/github/times/{time}/membros"))["membros"]
    if email not in membros:
        return "nao_encontrado"
    return await _escrever(pedido_id, "github", "remover_membro", time,
                           lambda: cliente().delete(f"/github/times/{time}/membros/{email}"),
                           {204: "removido"})


# Chat

async def _no_canal(pedido_id: str, canal: str, email: str) -> bool:
    registros = (await _ler(pedido_id, "chat", f"/chat/canais/{canal}/membros"))["registros"]
    return any(r["email"] == email for r in registros)


async def adicionar_chat(pedido_id: str, canal: str, email: str) -> str:
    if await _no_canal(pedido_id, canal, email):
        armazenamento.registrar(pedido_id, "chamada_sistema", {
            "sistema": "chat", "operacao": "adicionar_membro", "recurso": canal, "resultado": "ja_existia",
            "observacao": "já era membro na conferência; nenhuma escrita"})
        return "ja_existia"
    chave = f"{pedido_id}:{canal}:{email}"
    return await _escrever(pedido_id, "chat", "adicionar_membro", canal,
                           lambda: cliente().post(f"/chat/canais/{canal}/membros", json={"email": email},
                                                  headers={"Idempotency-Key": chave}),
                           {201: "criado", 200: "ja_existia"},
                           ja_feito=lambda: _no_canal(pedido_id, canal, email))


async def remover_chat(pedido_id: str, canal: str, email: str) -> str:
    if not await _no_canal(pedido_id, canal, email):
        return "nao_encontrado"
    return await _escrever(pedido_id, "chat", "remover_membro", canal,
                           lambda: cliente().delete(f"/chat/canais/{canal}/membros/{email}"),
                           {204: "removido"})


# Nuvem

async def _atribuicoes(pedido_id: str, email: str) -> list[dict[str, Any]]:
    return (await _ler(pedido_id, "nuvem", "/nuvem/papeis", {"email": email}))["atribuicoes"]


async def atribuir_nuvem(pedido_id: str, papel: str, email: str) -> str:
    async def ja_tem() -> bool:
        return any(a["papel"] == papel for a in await _atribuicoes(pedido_id, email))

    if await ja_tem():
        armazenamento.registrar(pedido_id, "chamada_sistema", {
            "sistema": "nuvem", "operacao": "atribuir_papel", "recurso": papel, "resultado": "ja_existia",
            "observacao": "papel já atribuído na conferência; nenhuma escrita"})
        return "ja_existia"
    return await _escrever(pedido_id, "nuvem", "atribuir_papel", papel,
                           lambda: cliente().post("/nuvem/papeis", json={"email": email, "papel": papel}),
                           {201: "criado"}, ja_feito=ja_tem)


async def remover_nuvem(pedido_id: str, email: str) -> list[str]:
    removidos = []
    for atribuicao in await _atribuicoes(pedido_id, email):
        resultado = await _escrever(pedido_id, "nuvem", "remover_atribuicao",
                                    f"{atribuicao['papel']} ({atribuicao['id']})",
                                    lambda i=atribuicao["id"]: cliente().delete(f"/nuvem/papeis/{i}"),
                                    {204: "removido", 404: "nao_encontrado"})
        if resultado in ("removido", "nao_encontrado"):
            removidos.append(atribuicao["papel"])
    return removidos
