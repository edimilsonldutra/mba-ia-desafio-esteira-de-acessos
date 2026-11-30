"""Estado dos pedidos e trilha de auditoria, em SQLite (var/esteira.db).

As sessões do ADK (o progresso do workflow, inclusive a pausa à espera de resposta humana)
ficam em outro banco, var/esteira-sessoes.db, no DatabaseSessionService. Os dois sobrevivem
a um reinício da API.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from . import config

_trava = threading.Lock()

ESQUEMA = """
CREATE TABLE IF NOT EXISTS pedidos (
    id         TEXT PRIMARY KEY,
    texto      TEXT NOT NULL,
    situacao   TEXT NOT NULL,
    pedido     TEXT,
    criado_em  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pendencias (
    id          TEXT PRIMARY KEY,
    pedido_id   TEXT NOT NULL,
    tipo        TEXT NOT NULL,
    conteudo    TEXT NOT NULL,
    aberta      INTEGER NOT NULL,
    criada_em   TEXT NOT NULL,
    resposta    TEXT
);
CREATE TABLE IF NOT EXISTS acessos (
    pedido_id  TEXT NOT NULL,
    acao       TEXT NOT NULL,
    sistema    TEXT NOT NULL,
    recurso    TEXT NOT NULL,
    PRIMARY KEY (pedido_id, acao, sistema, recurso)
);
CREATE TABLE IF NOT EXISTS trilha (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id  TEXT NOT NULL,
    horario    TEXT NOT NULL,
    etapa      TEXT NOT NULL,
    detalhe    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trilha_pedido ON trilha (pedido_id, seq);
"""


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _conectar() -> sqlite3.Connection:
    config.VAR.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(config.BANCO_PEDIDOS, timeout=10)
    conexao.row_factory = sqlite3.Row
    return conexao


def iniciar() -> None:
    with _trava, _conectar() as c:
        c.executescript(ESQUEMA)


def _executar(sql: str, parametros: tuple = ()) -> list[sqlite3.Row]:
    with _trava, _conectar() as c:
        return c.execute(sql, parametros).fetchall()


# Pedidos

def criar_pedido(pedido_id: str, texto: str) -> None:
    _executar("INSERT INTO pedidos (id, texto, situacao, criado_em) VALUES (?, ?, ?, ?)",
              (pedido_id, texto, "processando", agora()))


def pedido(pedido_id: str) -> dict[str, Any] | None:
    linhas = _executar("SELECT * FROM pedidos WHERE id = ?", (pedido_id,))
    if not linhas:
        return None
    linha = dict(linhas[0])
    linha["pedido"] = json.loads(linha["pedido"]) if linha["pedido"] else None
    return linha


def definir_situacao(pedido_id: str, situacao: str) -> None:
    _executar("UPDATE pedidos SET situacao = ? WHERE id = ?", (situacao, pedido_id))


def definir_pedido_estruturado(pedido_id: str, estruturado: dict[str, Any]) -> None:
    _executar("UPDATE pedidos SET pedido = ? WHERE id = ?",
              (json.dumps(estruturado, ensure_ascii=False), pedido_id))


# Pendências

def abrir_pendencia(pedido_id: str, pendencia_id: str, tipo: str, conteudo: dict[str, Any]) -> None:
    _executar("INSERT INTO pendencias (id, pedido_id, tipo, conteudo, aberta, criada_em) VALUES (?, ?, ?, ?, 1, ?)",
              (pendencia_id, pedido_id, tipo, json.dumps(conteudo, ensure_ascii=False), agora()))


def pendencia_aberta(pedido_id: str) -> dict[str, Any] | None:
    linhas = _executar("SELECT * FROM pendencias WHERE pedido_id = ? AND aberta = 1 ORDER BY criada_em LIMIT 1",
                       (pedido_id,))
    if not linhas:
        return None
    linha = dict(linhas[0])
    return {"id": linha["id"], "tipo": linha["tipo"], **json.loads(linha["conteudo"])}


def fechar_pendencia(pendencia_id: str, resposta: dict[str, Any]) -> bool:
    """Fecha a pendência se ainda estiver aberta. Devolve False se já estava fechada."""
    with _trava, _conectar() as c:
        cursor = c.execute("UPDATE pendencias SET aberta = 0, resposta = ? WHERE id = ? AND aberta = 1",
                           (json.dumps(resposta, ensure_ascii=False), pendencia_id))
        return cursor.rowcount == 1


def reabrir_pendencia(pendencia_id: str) -> None:
    _executar("UPDATE pendencias SET aberta = 1, resposta = NULL WHERE id = ?", (pendencia_id,))


# Acessos efetivados

def registrar_acesso(pedido_id: str, acao: str, sistema: str, recurso: str) -> None:
    _executar("INSERT OR IGNORE INTO acessos (pedido_id, acao, sistema, recurso) VALUES (?, ?, ?, ?)",
              (pedido_id, acao, sistema, recurso))


def acessos(pedido_id: str) -> dict[str, list[str]]:
    linhas = _executar("SELECT acao, sistema, recurso FROM acessos WHERE pedido_id = ? ORDER BY sistema, recurso",
                       (pedido_id,))
    resultado: dict[str, list[str]] = {"criados": [], "revogados": []}
    for linha in linhas:
        resultado["criados" if linha["acao"] == "criado" else "revogados"].append(
            f"{linha['sistema']}:{linha['recurso']}")
    return resultado


# Trilha

def registrar(pedido_id: str, etapa: str, detalhe: Any) -> None:
    _executar("INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
              (pedido_id, agora(), etapa, json.dumps(detalhe, ensure_ascii=False, default=str)))


def trilha(pedido_id: str) -> list[dict[str, Any]]:
    linhas = _executar("SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,))
    return [{"horario": l["horario"], "etapa": l["etapa"], "detalhe": json.loads(l["detalhe"])} for l in linhas]
