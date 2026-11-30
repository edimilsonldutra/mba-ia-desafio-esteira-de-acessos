"""O workflow da esteira de acessos (Google ADK 2, grafo de nós).

    START -> montar_entrada -> ler_pedido (agente) -> conferir
        conferir --perguntar-->    perguntar_rh (RequestInput) -> montar_entrada   (laço)
        conferir --admissao-->     calcular_acessos -> ( criar_email | criar_github | criar_chat
                                                         | criar_nuvem | pedir_aprovacao -> aplicar_sensiveis )
                                   -> juntar_admissao -> concluir_admissao
        conferir --desligamento--> planejar_desligamento -> ( revogar_email | revogar_github
                                                              | revogar_chat | revogar_nuvem )
                                   -> juntar_desligamento -> concluir_desligamento

O modelo só aparece em `ler_pedido`. Conferência no diretório (MCP), cálculo de acessos
(política) e chamadas aos sistemas são nós de código.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from google.adk import Context, Event, Workflow
from google.adk.events import RequestInput
from google.adk.workflow import JoinNode, RetryConfig, node
from google.genai import errors as erros_genai
from google.genai import types

from . import armazenamento, diretorio, politica, sistemas
from .agente import leitor_de_pedidos

# O agente como nó do grafo, com repetição se o Gemini continuar sobrecarregado depois das
# retentativas do próprio cliente HTTP.
ler_pedido = node(leitor_de_pedidos, retry_config=RetryConfig(
    max_attempts=3, initial_delay=5.0, max_delay=30.0, exceptions=[erros_genai.ServerError]))

# Repetição do nó inteiro quando uma chamada esgota as próprias tentativas. É seguro porque
# cada operação confere o estado antes de escrever (ver sistemas.py).
REPETIR_NO = RetryConfig(max_attempts=3, initial_delay=2.0, max_delay=10.0,
                         exceptions=[sistemas.SistemaFalhou, diretorio.DiretorioIndisponivel])


def _pedido_id(ctx: Context) -> str:
    return ctx.session.id


def _texto(conteudo: Any) -> str:
    if isinstance(conteudo, types.Content):
        return "\n".join(p.text for p in conteudo.parts or [] if p.text).strip()
    return str(conteudo).strip()


async def _catalogo() -> str:
    times = await diretorio.listar_times()
    cargos = await diretorio.listar_cargos()
    linhas = ["Catálogo do diretório da Nimbus:",
              "Times (id: nome): " + "; ".join(f"{t['id']}: {t['nome']}" for t in times),
              "Cargos (id: nome): " + "; ".join(f"{c['id']}: {c['nome']}" for c in cargos["cargos"]),
              "Níveis: " + ", ".join(cargos["niveis"])]
    return "\n".join(linhas)


# Leitura do pedido e perguntas ao RH


@node(name="montar_entrada", retry_config=REPETIR_NO)
async def montar_entrada(ctx: Context, node_input: Any) -> str:
    """Monta o texto que o agente lê: o pedido original ou a continuação com a resposta do RH."""
    pedido_id = _pedido_id(ctx)
    if isinstance(node_input, dict) and "texto" in node_input:
        resposta = str(node_input["texto"])
        entrada = (
            f"Pedido original do RH:\n{ctx.state.get('texto_original', '')}\n\n"
            f"Dados já identificados: {json.dumps(ctx.state.get('extraido', {}), ensure_ascii=False)}\n"
            f"Pergunta feita ao RH: {ctx.state.get('ultima_pergunta', '')}\n"
            f"Resposta do RH: {resposta}"
        )
    else:
        texto = _texto(node_input)
        ctx.state["texto_original"] = texto
        entrada = f"Pedido do RH:\n{texto}"
    return f"{entrada}\n\n{await _catalogo()}"


def _pergunta(extraido: dict[str, Any], problema: str) -> str:
    nome = extraido.get("pessoa") or "a pessoa"
    return problema.format(nome=nome)


@node(name="conferir", retry_config=REPETIR_NO)
async def conferir(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Confere no diretório (MCP) o que o agente extraiu. Falta ou valor inexistente vira pergunta."""
    pedido_id = _pedido_id(ctx)
    extraido = dict(node_input or {})
    ctx.state["extraido"] = extraido
    armazenamento.registrar(pedido_id, "pedido_extraido_pelo_agente", extraido)

    pergunta = None
    estruturado: dict[str, Any] = {}
    tipo, pessoa = extraido.get("tipo"), extraido.get("pessoa")
    if tipo not in ("admissao", "desligamento"):
        pergunta = "O pedido é de admissão ou de desligamento?"
    elif not pessoa or len(pessoa.split()) < 2:
        pergunta = "Qual é o nome completo da pessoa?"
    elif tipo == "desligamento":
        colaborador = await diretorio.consultar_colaborador(pessoa)
        if colaborador is None or colaborador.get("situacao") != "ativo":
            pergunta = f"Não encontrei {pessoa} entre os colaboradores ativos do diretório. Qual é o nome completo ou o e-mail da pessoa?"
        else:
            estruturado = {"tipo": "desligamento", "pessoa": colaborador["nome"], "email": colaborador["email"]}
    else:
        time = await diretorio.consultar_time(extraido["time"]) if extraido.get("time") else None
        cargos = await diretorio.listar_cargos()
        ids_cargos = {c["id"] for c in cargos["cargos"]}
        nomes_times = ", ".join(t["nome"] for t in await diretorio.listar_times())
        if not extraido.get("time"):
            pergunta = _pergunta(extraido, "Qual é o time de {nome}? Times do diretório: " + nomes_times + ".")
        elif time is None:
            pergunta = _pergunta(extraido, f"O time \"{extraido['time']}\" não existe no diretório. "
                                           "Qual é o time de {nome}? Times do diretório: " + nomes_times + ".")
        elif not extraido.get("cargo") or extraido["cargo"] not in ids_cargos:
            atual = f" (\"{extraido['cargo']}\" não existe no diretório)" if extraido.get("cargo") else ""
            pergunta = _pergunta(extraido, "Qual é o cargo de {nome}" + atual + "? Cargos do diretório: "
                                 + ", ".join(c["nome"] for c in cargos["cargos"]) + ".")
        elif not extraido.get("nivel") or extraido["nivel"] not in cargos["niveis"]:
            atual = f" (\"{extraido['nivel']}\" não existe no diretório)" if extraido.get("nivel") else ""
            pergunta = _pergunta(extraido, "Qual é o nível de {nome}" + atual + "? Níveis: "
                                 + ", ".join(cargos["niveis"]) + ".")
        else:
            estruturado = {"tipo": "admissao", "pessoa": pessoa, "time": time["id"], "cargo": extraido["cargo"],
                           "nivel": extraido["nivel"], "email": politica.email_corporativo(pessoa),
                           "gestor": time["gestor"]}

    if pergunta:
        ctx.state["ultima_pergunta"] = pergunta
        ctx.route = "perguntar"
        return {"mensagem": pergunta}

    armazenamento.definir_pedido_estruturado(pedido_id, {k: v for k, v in estruturado.items() if k != "gestor"})
    armazenamento.registrar(pedido_id, "pedido_estruturado", estruturado)
    ctx.state["pedido"] = estruturado
    ctx.route = estruturado["tipo"]
    return estruturado


@node(name="perguntar_rh")
async def perguntar_rh(ctx: Context, node_input: dict[str, Any]):
    """Para o fluxo e pergunta ao RH. Nada é criado antes da resposta."""
    pedido_id = _pedido_id(ctx)
    pendencia_id = f"dado-{uuid.uuid4().hex[:12]}"
    armazenamento.abrir_pendencia(pedido_id, pendencia_id, "dado_faltante", {"mensagem": node_input["mensagem"]})
    armazenamento.registrar(pedido_id, "pergunta_ao_rh", {"pendencia_id": pendencia_id, "mensagem": node_input["mensagem"]})
    yield RequestInput(interrupt_id=pendencia_id, message=node_input["mensagem"],
                       payload={"tipo": "dado_faltante"})


# Admissão


@node(name="calcular_acessos")
async def calcular_acessos(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Garantia 1: a política, em código, decide os acessos a partir do time e do nível."""
    pedido_id = _pedido_id(ctx)
    regras = politica.carregar()
    acessos = politica.acessos_da_pessoa(node_input["time"], node_input["nivel"], regras)
    comuns, sensiveis = politica.separar_sensiveis(acessos, regras)
    plano = {"pessoa": node_input["pessoa"], "email": node_input["email"], "gestor": node_input["gestor"],
             "comuns": comuns.para_dict(), "sensiveis": sensiveis.para_dict()}
    ctx.state["plano"] = plano
    armazenamento.registrar(pedido_id, "acessos_calculados_pela_politica", plano)
    return plano


async def _em_sequencia(pedido_id: str, sistema: str, itens: list[str], operacao) -> list[str]:
    feitos = []
    for item in itens:
        await operacao(item)
        armazenamento.registrar_acesso(pedido_id, "criado", sistema, item)
        feitos.append(item)
    return feitos


@node(name="criar_email", retry_config=REPETIR_NO)
async def criar_email(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pedido_id, email = _pedido_id(ctx), node_input["email"]
    if not node_input["comuns"]["email"]:
        return []
    await sistemas.criar_email(pedido_id, email)
    armazenamento.registrar_acesso(pedido_id, "criado", "email", email)
    return [email]


@node(name="criar_github", retry_config=REPETIR_NO)
async def criar_github(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pedido_id, email = _pedido_id(ctx), node_input["email"]
    return await _em_sequencia(pedido_id, "github", node_input["comuns"]["times_github"],
                               lambda t: sistemas.adicionar_github(pedido_id, t, email))


@node(name="criar_chat", retry_config=REPETIR_NO)
async def criar_chat(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pedido_id, email = _pedido_id(ctx), node_input["email"]
    return await _em_sequencia(pedido_id, "chat", node_input["comuns"]["canais"],
                               lambda c: sistemas.adicionar_chat(pedido_id, c, email))


@node(name="criar_nuvem", retry_config=REPETIR_NO)
async def criar_nuvem(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pedido_id, email = _pedido_id(ctx), node_input["email"]
    return await _em_sequencia(pedido_id, "nuvem", node_input["comuns"]["papeis_nuvem"],
                               lambda p: sistemas.atribuir_nuvem(pedido_id, p, email))


@node(name="pedir_aprovacao")
async def pedir_aprovacao(ctx: Context, node_input: dict[str, Any]):
    """Garantia 2: o que é sensível espera o gestor do time. Só este ramo pausa."""
    pedido_id = _pedido_id(ctx)
    sensiveis = politica.Acessos.de_dict(node_input["sensiveis"])
    if sensiveis.vazio():
        yield Event(output={"sem_sensiveis": True})
        return
    gestor = node_input["gestor"]
    lista = ([f"github:{t}" for t in sensiveis.times_github] + [f"chat:{c}" for c in sensiveis.canais]
             + [f"nuvem:{p}" for p in sensiveis.papeis_nuvem])
    pendencia_id = f"aprovacao-{uuid.uuid4().hex[:12]}"
    mensagem = (f"{gestor['nome']}, gestor(a) do time, aprova os acessos sensíveis de "
                f"{node_input['pessoa']}: {', '.join(lista)}?")
    conteudo = {"mensagem": mensagem, "gestor": gestor, "acessos_sensiveis": lista}
    armazenamento.abrir_pendencia(pedido_id, pendencia_id, "aprovacao", conteudo)
    armazenamento.registrar(pedido_id, "aprovacao_solicitada", {"pendencia_id": pendencia_id, **conteudo})
    yield RequestInput(interrupt_id=pendencia_id, message=mensagem, payload={"tipo": "aprovacao", **conteudo})


@node(name="aplicar_sensiveis", retry_config=REPETIR_NO)
async def aplicar_sensiveis(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    pedido_id = _pedido_id(ctx)
    if node_input.get("sem_sensiveis"):
        return {"decisao": "nao_se_aplica", "criados": []}
    plano = ctx.state["plano"]
    aprovado = node_input.get("aprovado") is True
    armazenamento.registrar(pedido_id, "decisao_do_gestor", {"gestor": plano["gestor"], "aprovado": aprovado})
    if not aprovado:
        return {"decisao": "recusado", "criados": []}
    sensiveis, email = plano["sensiveis"], plano["email"]
    github, nuvem = await asyncio.gather(
        _em_sequencia(pedido_id, "github", sensiveis["times_github"],
                      lambda t: sistemas.adicionar_github(pedido_id, t, email)),
        _em_sequencia(pedido_id, "nuvem", sensiveis["papeis_nuvem"],
                      lambda p: sistemas.atribuir_nuvem(pedido_id, p, email)),
    )
    canais = await _em_sequencia(pedido_id, "chat", sensiveis["canais"],
                                 lambda c: sistemas.adicionar_chat(pedido_id, c, email))
    return {"decisao": "aprovado", "criados": github + nuvem + canais}


juntar_admissao = JoinNode(name="juntar_admissao")


@node(name="concluir_admissao")
async def concluir_admissao(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    pedido_id = _pedido_id(ctx)
    armazenamento.definir_situacao(pedido_id, "concluido")
    armazenamento.registrar(pedido_id, "concluido", {"resultado_por_ramo": node_input})
    return {"situacao": "concluido"}


# Desligamento


@node(name="planejar_desligamento")
async def planejar_desligamento(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Garantia 5: revoga em todos os times, canais e papéis que aparecem na política."""
    alvo = politica.universo()
    plano = {"pessoa": node_input["pessoa"], "email": node_input["email"], "alvo": alvo.para_dict()}
    armazenamento.registrar(_pedido_id(ctx), "revogacao_planejada", plano)
    return plano


@node(name="revogar_email", retry_config=REPETIR_NO)
async def revogar_email(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pedido_id, email = _pedido_id(ctx), node_input["email"]
    if await sistemas.remover_email(pedido_id, email) == "removido":
        armazenamento.registrar_acesso(pedido_id, "revogado", "email", email)
    return [email]


async def _revogar_em_sequencia(pedido_id: str, sistema: str, itens: list[str], operacao) -> list[str]:
    revogados = []
    for item in itens:
        if await operacao(item) == "removido":
            armazenamento.registrar_acesso(pedido_id, "revogado", sistema, item)
            revogados.append(item)
    return revogados


@node(name="revogar_github", retry_config=REPETIR_NO)
async def revogar_github(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pedido_id, email = _pedido_id(ctx), node_input["email"]
    return await _revogar_em_sequencia(pedido_id, "github", node_input["alvo"]["times_github"],
                                       lambda t: sistemas.remover_github(pedido_id, t, email))


@node(name="revogar_chat", retry_config=REPETIR_NO)
async def revogar_chat(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pedido_id, email = _pedido_id(ctx), node_input["email"]
    return await _revogar_em_sequencia(pedido_id, "chat", node_input["alvo"]["canais"],
                                       lambda c: sistemas.remover_chat(pedido_id, c, email))


@node(name="revogar_nuvem", retry_config=REPETIR_NO)
async def revogar_nuvem(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pedido_id, email = _pedido_id(ctx), node_input["email"]
    papeis = await sistemas.remover_nuvem(pedido_id, email)
    for papel in papeis:
        armazenamento.registrar_acesso(pedido_id, "revogado", "nuvem", papel)
    return papeis


juntar_desligamento = JoinNode(name="juntar_desligamento")


@node(name="concluir_desligamento")
async def concluir_desligamento(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    pedido_id = _pedido_id(ctx)
    armazenamento.definir_situacao(pedido_id, "concluido")
    armazenamento.registrar(pedido_id, "concluido", {"resultado_por_ramo": node_input})
    return {"situacao": "concluido"}


esteira = Workflow(
    name="esteira_de_acessos",
    edges=[
        ("START", montar_entrada, ler_pedido, conferir,
         {"perguntar": perguntar_rh, "admissao": calcular_acessos, "desligamento": planejar_desligamento}),
        (perguntar_rh, montar_entrada),
        (calcular_acessos, (criar_email, criar_github, criar_chat, criar_nuvem, pedir_aprovacao)),
        (pedir_aprovacao, aplicar_sensiveis),
        ((criar_email, criar_github, criar_chat, criar_nuvem, aplicar_sensiveis), juntar_admissao, concluir_admissao),
        (planejar_desligamento, (revogar_email, revogar_github, revogar_chat, revogar_nuvem)),
        ((revogar_email, revogar_github, revogar_chat, revogar_nuvem), juntar_desligamento, concluir_desligamento),
    ],
)
