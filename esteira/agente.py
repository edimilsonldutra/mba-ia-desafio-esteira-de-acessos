"""O agente que lê o pedido do RH (único ponto em que o modelo participa).

Ele devolve um pedido estruturado (`PedidoExtraido`). Não decide acesso e não confere nada:
o nó `conferir` do workflow confere time, cargo, nível e pessoa no diretório pelo MCP, e a
política decide os acessos em código.
"""

from __future__ import annotations

from typing import Literal

from google.adk.agents import LlmAgent
from google.adk.models import Gemini
from google.genai import types
from pydantic import BaseModel, Field

from . import config


class PedidoExtraido(BaseModel):
    tipo: Literal["admissao", "desligamento"] | None = Field(
        default=None, description="admissao ou desligamento; null se o texto não deixa claro")
    pessoa: str | None = Field(default=None, description="nome completo da pessoa, como escrito no texto; null se ausente")
    time: str | None = Field(
        default=None, description="id do time no catálogo, se o texto citar um time do catálogo; o nome como escrito, "
                    "se citar um time fora do catálogo; null se o texto não citar time")
    cargo: str | None = Field(
        default=None, description="id do cargo no catálogo (masculino ou feminino não importa); o nome como escrito, "
                    "se não estiver no catálogo; null se ausente")
    nivel: str | None = Field(default=None, description="junior, pleno ou senior; o termo como escrito se for outro; null se ausente")


INSTRUCAO = """Você lê pedidos do RH da Nimbus, escritos em português, e devolve só os dados do pedido.

Regras:
- Use apenas o que está escrito no texto. Nunca deduza time, cargo ou nível a partir de outro dado
  (por exemplo, não escolha um time por causa do cargo). Se um dado não foi dito, devolva null.
- O texto traz um catálogo com os ids válidos de times, cargos e níveis. Quando o texto citar algo
  do catálogo, devolva o id do catálogo (por exemplo: "time de Risco" -> "risco", "engenheira de
  software" -> "engenheiro-de-software", "plena" -> "pleno", "sênior" -> "senior").
- Quando o texto citar um time, cargo ou nível que não está no catálogo, devolva o termo como foi
  escrito (por exemplo, "Jurídico"), sem trocar por outro parecido.
- Datas de início ou de último dia não são dados do pedido: ignore.
- Em uma continuação, você recebe os dados já identificados, a pergunta feita ao RH e a resposta.
  Devolva o pedido completo atualizado: mantenha os dados já identificados e preencha ou troque só
  o que a resposta do RH disser.
"""

# O Gemini responde 429/503 em picos de demanda. A chamada é repetida pelo próprio cliente,
# com espera crescente, antes de o nó falhar (e o nó ainda tem RetryConfig no workflow).
modelo = Gemini(
    model=config.MODELO,
    retry_options=types.HttpRetryOptions(attempts=6, initial_delay=2.0, max_delay=30.0, exp_base=2.0,
                                         http_status_codes=[429, 500, 502, 503, 504]),
)

leitor_de_pedidos = LlmAgent(
    name="ler_pedido",
    model=modelo,
    description="Transforma o pedido do RH em texto livre em um pedido estruturado.",
    instruction=INSTRUCAO,
    output_schema=PedidoExtraido,
)
