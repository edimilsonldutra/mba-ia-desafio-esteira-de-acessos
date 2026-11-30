# Esteira de acessos da Nimbus

Um pedido do RH em texto livre vira exatamente os acessos previstos na política, criados uma única vez, com aprovação do gestor para o que é sensível. A solução usa Google ADK 2 (`google-adk[db]==2.15.1`): um agente Gemini lê o pedido, e um workflow em grafo confere o diretório pelo MCP, aplica a política em código, provisiona os quatro sistemas em paralelo e pausa para o gestor.

O enunciado original está no [repositório base](https://github.com/devfullcycle/mba-ia-desafio-esteira-de-acessos). O código da solução fica em [`esteira/`](esteira/); `dados/`, `nimbus/` e `testes/` estão como no base, e nada de `nimbus/` é importado.

## Arquitetura

### Peças

| Arquivo | Papel |
|---|---|
| [`esteira/api.py`](esteira/api.py) | API do contrato (FastAPI na porta 8000) sobre o `Runner` do ADK. Cada pedido é uma sessão do ADK (`pedido_id` = id da sessão). |
| [`esteira/workflow.py`](esteira/workflow.py) | O `Workflow` do ADK: o grafo, os nós de código, os ramos paralelos, as junções, a pausa com `RequestInput` e o `RetryConfig`. |
| [`esteira/agente.py`](esteira/agente.py) | O único agente (`LlmAgent` com `output_schema`): transforma o texto do RH em pedido estruturado. |
| [`esteira/diretorio.py`](esteira/diretorio.py) | Cliente MCP do diretório (`listar_times`, `consultar_time`, `listar_cargos`, `consultar_colaborador`). |
| [`esteira/politica.py`](esteira/politica.py) | Cálculo dos acessos a partir de `dados/politica.json`, separação dos sensíveis e regra do e-mail. |
| [`esteira/sistemas.py`](esteira/sistemas.py) | Chamadas idempotentes aos quatro sistemas, com retentativa e conferência. |
| [`esteira/armazenamento.py`](esteira/armazenamento.py) | SQLite com pedidos, pendências, acessos efetivados e trilha (`var/esteira.db`). |
| [`esteira/auditoria.py`](esteira/auditoria.py) | Plugin do ADK que grava na trilha o que o workflow emite. |

As sessões do ADK, com o progresso do workflow e a pausa, ficam em `var/esteira-sessoes.db` (`DatabaseSessionService`). Os dois bancos sobrevivem a um reinício da API.

### O grafo do workflow

```mermaid
flowchart LR
    START --> montar_entrada --> ler_pedido["ler_pedido (agente Gemini)"] --> conferir
    conferir -- perguntar --> perguntar_rh["perguntar_rh (RequestInput)"] --> montar_entrada
    conferir -- admissao --> calcular_acessos
    calcular_acessos --> criar_email & criar_github & criar_chat & criar_nuvem & pedir_aprovacao
    pedir_aprovacao["pedir_aprovacao (RequestInput)"] --> aplicar_sensiveis
    criar_email & criar_github & criar_chat & criar_nuvem & aplicar_sensiveis --> juntar_admissao["juntar_admissao (JoinNode)"] --> concluir_admissao
    conferir -- desligamento --> planejar_desligamento
    planejar_desligamento --> revogar_email & revogar_github & revogar_chat & revogar_nuvem
    revogar_email & revogar_github & revogar_chat & revogar_nuvem --> juntar_desligamento["juntar_desligamento (JoinNode)"] --> concluir_desligamento
```

### Os nós e o motivo de cada escolha

- **`montar_entrada`** (código) monta o texto que o agente lê: o pedido original ou, numa continuação, o pedido original, o que já foi extraído, a pergunta feita e a resposta do RH. Ele inclui o catálogo de times, cargos e níveis, lido do diretório pelo MCP. Assim o agente devolve ids do catálogo e não precisa chamar ferramentas, o que deixa a leitura mais rápida e menos sujeita às falhas dos modelos menores ao chamar ferramentas.
- **`ler_pedido`** é o agente: um `LlmAgent` com `output_schema` (`PedidoExtraido`: tipo, pessoa, time, cargo, nível). As instruções o proíbem de deduzir um dado que não foi escrito: o que falta vem `null`, e o que está fora do catálogo vem como foi escrito.
  - **Modelo:** `gemini-3.5-flash-lite`, configurável em `ESTEIRA_MODELO`. O desenvolvimento usou o `gemini-2.5-flash` e esgotou a cota diária dele no plano gratuito (20 requisições por dia por modelo). A validação final do roteiro inteiro foi feita com o `gemini-3.5-flash-lite`: cerca de 1 s por chamada, acertou cargo e nível no masculino e no feminino e não inventou o time do Rodrigo. Para validar com outro modelo, basta trocar a variável. O `gemini-2.5-flash-lite` não está disponível para chaves novas.
  - **Retentativa:** o cliente do Gemini repete `429` e `503` (`HttpRetryOptions`), e o nó ainda tem `RetryConfig`.
- **`conferir`** (código) confere no diretório, pelo MCP, tudo o que o agente extraiu: o time (`consultar_time`), o cargo e o nível (`listar_cargos`) e, no desligamento, a pessoa (`consultar_colaborador`, que precisa estar ativa). Faltou dado ou o valor não existe: ele roteia para `perguntar_rh`. Está completo: roteia para `admissao` ou `desligamento`. Conferir em código, e não pelo agente, garante que um valor inventado nunca passa adiante.
- **`perguntar_rh`** abre uma pendência `dado_faltante` e pausa com `RequestInput`. A resposta do RH volta para `montar_entrada` (laço): o agente relê com a resposta e `conferir` confere de novo. Nenhum nó de escrita está antes desse laço, então nada é criado até o pedido estar completo e conferido.
- **`calcular_acessos`** (código) aplica a política e separa os sensíveis.
- **`criar_email`, `criar_github`, `criar_chat`, `criar_nuvem`** são ramos paralelos, um por sistema.
- **`pedir_aprovacao` e `aplicar_sensiveis`:** `pedir_aprovacao` é um quinto ramo paralelo, que pausa com `RequestInput` à espera do gestor; `aplicar_sensiveis` recebe a decisão. No ADK, a pausa vale só para o próprio ramo: os quatro ramos de criação terminam enquanto o gestor não responde, e a primeira chamada à API devolve `aguardando_resposta` com os não sensíveis já criados.
- **`juntar_admissao`** (`JoinNode`) espera os cinco ramos; **`concluir_admissao`** marca o pedido como concluído.
- **`planejar_desligamento`, `revogar_*`, `juntar_desligamento` e `concluir_desligamento`:** o mesmo desenho para o desligamento, com quatro ramos paralelos de revogação.

### A API e a retomada

- **Abertura:** `POST /pedidos` cria a sessão e roda o workflow com o `Runner` até ele concluir ou pausar.
- **Resposta:** `POST /pedidos/{id}/respostas` confere se a pendência aberta é a informada (senão `409`), valida o corpo (`{"texto": ...}` ou `{"aprovado": bool}`) e fecha a pendência no banco antes de retomar. Assim, uma segunda resposta igual recebe `409` e não muda nada.
- **Retomada:** a API manda ao `Runner` uma mensagem com um `function_response` de nome `adk_request_input` e id igual ao `interrupt_id` do `RequestInput`, que é o id da pendência. O ADK encontra a execução pausada pela sessão salva em SQLite, inclusive depois de um reinício da API.
- **Consultas:** `GET /pedidos/{id}` e `GET /pedidos/{id}/trilha` leem o banco da esteira.

### Limitações do framework e como foram contornadas

- **A saída do agente não chega ao plugin como saída de nó.** O plugin `AuditoriaPlugin` (`on_event_callback`) registra as saídas dos nós de código e as pausas. O pedido extraído pelo agente e o pedido estruturado são gravados em código por `conferir`, na mesma trilha.
- **As chamadas HTTP feitas dentro dos nós não passam pelo plugin.** Cada chamada é gravada na trilha por `sistemas._escrever`.
- **Nada no ADK desfaz um efeito duplicado num sistema sem idempotência.** O `RetryConfig` repete o nó inteiro. Para isso ser seguro, cada operação confere o estado antes de escrever (ver a garantia 3).
- **O agente às vezes omite um campo em vez de mandar `null`.** Todos os campos do `PedidoExtraido` têm padrão `None`, e `conferir` trata a ausência como dado faltante.

## Garantias

### Garantia 1: quem decide acesso é a política

- **Onde:** [`esteira/politica.py`](esteira/politica.py), funções `acessos_da_pessoa` (soma `todos`, `por_time[time]` e `por_nivel[nivel]`) e `separar_sensiveis`. Elas são chamadas só pelo nó `calcular_acessos` em [`esteira/workflow.py`](esteira/workflow.py), que recebe o time e o nível já conferidos por `conferir`.
- **Por que não depende do modelo:** o agente devolve só tipo, pessoa, time, cargo e nível (`PedidoExtraido` em [`esteira/agente.py`](esteira/agente.py)). Nenhum campo do schema é um acesso, e os nós de criação recebem o plano montado em código.
- **E-mail:** sai de `email_corporativo` (regra 3), não do modelo.

### Garantia 2: nada sensível sem o gestor

- **Onde:** os nós `pedir_aprovacao` e `aplicar_sensiveis` em [`esteira/workflow.py`](esteira/workflow.py).
  - `pedir_aprovacao` abre a pendência `aprovacao` com o gestor do time (lido do diretório pelo MCP em `conferir`) e a lista dos sensíveis, e pausa com `RequestInput`.
  - `aplicar_sensiveis` só cria os sensíveis quando `node_input["aprovado"] is True`; com `false`, conclui sem eles. Os ramos de criação recebem só a parte `comuns` do plano.
- **Retomada depois de reinício:** `DatabaseSessionService` em [`esteira/api.py`](esteira/api.py), e as pendências em `var/esteira.db` ([`esteira/armazenamento.py`](esteira/armazenamento.py)).
- **Resposta repetida:** `fechar_pendencia` só fecha uma pendência aberta, e `responder` devolve `409` nos outros casos.
- **Por que não depende do modelo:** o que é sensível vem do bloco `sensiveis` da política, e a decisão vem do corpo da resposta do gestor, validado como booleano.

### Garantia 3: cada acesso acontece uma vez só

- **Onde:** [`esteira/sistemas.py`](esteira/sistemas.py). `_escrever` repete as falhas transitórias (`503`, `504`, timeout) com espera crescente e, antes de cada repetição, chama `ja_feito`, que confere se o efeito já aconteceu. Por sistema:
  - **e-mail** (`criar_email`): `409` na criação conta como feito.
  - **GitHub** (`adicionar_github`): `PUT` é idempotente.
  - **chat** (`adicionar_chat`): consulta antes de escrever e envia `Idempotency-Key` fixa por pedido, canal e pessoa.
  - **nuvem** (`atribuir_nuvem`): consulta as atribuições antes da primeira escrita e de novo depois de qualquer erro. O `504` que gravou é encontrado na conferência, e o `POST` não é repetido.
- **Repetição do nó inteiro:** o `RetryConfig` (`REPETIR_NO` em [`esteira/workflow.py`](esteira/workflow.py)) repete o nó quando uma operação esgota as tentativas. É seguro pelas mesmas conferências.
- **Por que não depende do modelo:** o modelo não participa das chamadas. No passo 8 do roteiro (chat indisponível três vezes, nuvem gravando e falhando uma vez), o registro não tem nenhum efeito `duplicado`.

### Garantia 4: os quatro sistemas em paralelo

- **Onde:** as arestas do `Workflow` em [`esteira/workflow.py`](esteira/workflow.py):
  - `(calcular_acessos, (criar_email, criar_github, criar_chat, criar_nuvem, pedir_aprovacao))` abre os ramos paralelos;
  - `((...), juntar_admissao, concluir_admissao)` junta tudo num `JoinNode`, que só segue quando todos terminam;
  - o desligamento faz o mesmo com `revogar_*` e `juntar_desligamento`.
- **No registro:** `GET /admin/registro` mostra as escritas de sistemas diferentes com intervalos sobrepostos.
- **Por que não depende do modelo:** o paralelismo é a forma do grafo, fixa em código.

### Garantia 5: desligamento não deixa sobra

- **Onde:**
  - `politica.universo` em [`esteira/politica.py`](esteira/politica.py) junta todos os times do GitHub, canais e papéis que aparecem na política.
  - Os nós `revogar_*` em [`esteira/workflow.py`](esteira/workflow.py) usam `remover_email`, `remover_github`, `remover_chat` e `remover_nuvem` de [`esteira/sistemas.py`](esteira/sistemas.py). Os de GitHub e chat consultam antes e só removem onde a pessoa está; o de nuvem lista as atribuições da pessoa e remove cada uma pelo id.
- **Sistema fora do ar:** as remoções repetem as falhas transitórias até concluir. `404` numa repetição conta como feito.
- **Outras pessoas:** todas as remoções levam o e-mail da pessoa, e na nuvem as atribuições são filtradas pelo e-mail dela, então ninguém mais é tocado.
- **Por que não depende do modelo:** a pessoa é confirmada no diretório pelo MCP, e o que revogar vem da política.

### A trilha de auditoria

- **Rota:** `GET /pedidos/{id}/trilha`.
- **Conteúdo, gravado em código:** o texto recebido, o pedido extraído pelo agente, o pedido estruturado, as perguntas ao RH e as respostas, os acessos calculados, a pendência de aprovação e a decisão do gestor, cada chamada aos sistemas (sistema, operação, recurso, tentativa, status e resultado) e a conclusão.
- **Conteúdo, gravado pelo plugin `AuditoriaPlugin`:** a saída de cada nó e as pausas.
- **Persistência:** tudo fica em `var/esteira.db` e continua disponível depois de reiniciar a API.

## Como rodar

**Pré-requisitos:**
- Python 3.12 e [uv](https://docs.astral.sh/uv/).
- Uma chave do Google AI Studio com acesso ao `gemini-3.5-flash-lite` (ou outro modelo em `ESTEIRA_MODELO`). O fluxo do avaliador faz uma chamada ao modelo por pedido e uma por resposta de dado faltante, cerca de dez no total.

**Variáveis do `.env`** (copie de `.env.example`):

| Variável | Obrigatória | Uso |
|---|---|---|
| `GOOGLE_API_KEY` | sim | chave do Google AI Studio |
| `GOOGLE_GENAI_USE_VERTEXAI` | não | `FALSE` (usa o AI Studio) |
| `ESTEIRA_MODELO` | não | modelo do agente; padrão `gemini-3.5-flash-lite` |
| `NIMBUS_SISTEMAS_URL`, `NIMBUS_DIRETORIO_URL` | não | padrões `http://localhost:8100` e `http://localhost:8765/mcp` |
| `ESTEIRA_PORTA` | não | padrão `8000` |

**Subir, a partir da raiz do projeto, cada serviço num terminal:**

```
cp .env.example .env        # e preencha GOOGLE_API_KEY
uv sync
uv run nimbus-sistemas      # terminal 1: sistemas simulados em http://localhost:8100
uv run nimbus-diretorio     # terminal 2: diretório MCP em http://localhost:8765/mcp
uv run python -m esteira    # terminal 3: a API da esteira em http://localhost:8000
```

Para reiniciar a API, use Ctrl+C e o mesmo comando. Os pedidos, as pendências e a trilha continuam em `var/`. Para começar do zero, apague `var/esteira.db` e `var/esteira-sessoes.db` com a API parada.

**Exemplo:**

```
curl -s localhost:8000/pedidos -H "Content-Type: application/json" \
  -d '{"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."}'
uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
```
