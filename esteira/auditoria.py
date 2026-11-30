"""Trilha de auditoria pelo mecanismo de plugins do ADK.

O plugin registra, para cada pedido (a sessão do ADK), o que o workflow emite: a saída de cada
nó, os pedidos de resposta humana e os erros de nó. Ele não enxerga a saída do agente como
saída de nó nem as chamadas HTTP feitas dentro dos nós; por isso o pedido estruturado, as
perguntas, a decisão do gestor e cada chamada aos sistemas também são registrados em código
(workflow.py e sistemas.py), na mesma trilha.
"""

from __future__ import annotations

from typing import Any

from google.adk.plugins.base_plugin import BasePlugin

from . import armazenamento

_LIMITE = 2000


def _resumo(valor: Any) -> Any:
    texto = repr(valor)
    return valor if len(texto) <= _LIMITE else texto[:_LIMITE] + "..."


class AuditoriaPlugin(BasePlugin):
    def __init__(self) -> None:
        super().__init__(name="auditoria")

    async def on_event_callback(self, *, invocation_context, event):
        pedido_id = invocation_context.session.id
        for chamada in event.get_function_calls():
            if chamada.name == "adk_request_input":
                armazenamento.registrar(pedido_id, "workflow_pausado", {
                    "no": event.author, "pendencia_id": chamada.id, "mensagem": (chamada.args or {}).get("message")})
        saida = getattr(event, "output", None)
        if saida is not None:
            armazenamento.registrar(pedido_id, "saida_de_no", {"no": event.author, "saida": _resumo(saida)})
        if event.error_message:
            armazenamento.registrar(pedido_id, "erro_de_no", {"no": event.author, "erro": event.error_message})
        return None
