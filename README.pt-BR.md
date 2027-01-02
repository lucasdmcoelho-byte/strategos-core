# STRATEGOS Core

**Matemática financeira determinística e auditável para apoio à decisão.**

> A IA pode organizar a intenção, mas a conta financeira precisa ser determinística e auditável.

O STRATEGOS é um aplicativo local em Python de apoio à decisão financeira, escrito por Lucas Coelho. Um assistente (uma pessoa ou uma IA) pode propor planos, cenários e observações em mensagens estruturadas. O STRATEGOS valida essas mensagens, faz as contas com aritmética decimal exata, guarda um histórico versionado em SQLite e recusa o que estiver desatualizado, contraditório ou sem autorização. A decisão continua sendo da pessoa.

Este repositório é o **núcleo determinístico** do STRATEGOS, separado para avaliação, com uma interface web local opcional. Não tem conexão com corretora nem estratégia de trading.

[Read in English](README.md)

## Demo

Vídeo da demo em breve.

## Por que existe

Modelos de linguagem são bons em ler contexto e organizar intenção. Não são um lugar confiável para calcular dinheiro. Arredondamento de ponto flutuante, entrada inválida aceita em silêncio, mensagem duplicada e histórico perdido são justamente as falhas que um registro financeiro não pode ter.

O STRATEGOS separa três coisas:

- **A intenção** pode vir de qualquer lugar, inclusive de uma IA.
- **Os números** são calculados por código comum e determinístico, que qualquer pessoa pode ler, testar e auditar.
- **A decisão** é tomada e autorizada por uma pessoa.

## Arquitetura

```mermaid
flowchart LR
    A[Pessoa ou assistente de IA<br/>propõe a intenção] -->|mensagem JSON estruturada| B[Validação de mensagens<br/>communication.py]
    B -->|prévia e autorização humana| C[Diário de operações<br/>operations.py / radar.py]
    C --> D[Núcleo matemático determinístico<br/>Decimal, checagem de finitos<br/>calculation.py]
    C --> E[Tesouraria<br/>exposição, margem, compromissos<br/>treasury.py]
    E --> F[Planejamento<br/>Matriz de Possibilidades<br/>Meta Restante<br/>Distribuição]
    C --> G[(SQLite<br/>comandos nomeados<br/>data_access.py)]
    E --> G
    H[Conciliação<br/>custos, resultados, provisão] --> G
    D --> I[A pessoa decide<br/>e executa]
    F --> I
```

## Recursos

- **Conta decimal exata.** Todo valor monetário é `decimal.Decimal`. Float, `NaN` e infinito são recusados na entrada. Preço precisa estar na grade de tick do instrumento, e quantidade na grade de lote.
- **Cinco modalidades de cálculo.** Por quantidade, por objetivo (quantidade necessária para uma meta líquida), por deslocamento, por risco e por capital (quantidade requerida, admissível e selecionada).
- **Validação de mensagens estruturadas.** As mensagens seguem um schema JSON. A mesma mensagem reenviada é reconhecida como já aplicada (idempotência). Revisão baseada em versão antiga é recusada (`STALE_REVISION`). Mesmo id com conteúdo diferente é conflito (`EVENT_CONFLICT`). Um lote com erro é desfeito inteiro.
- **Tesouraria.** Exposição, margem, compromissos e perdas consumidas, com evidências que carregam fonte, horário e validade. Evidência ausente ou vencida bloqueia novos compromissos em vez de supor um valor.
- **Planejamento.** *Matriz de Possibilidades* (projeções ideal, conservadora e adversa por cenário), *Meta Restante* e *Distribuição de Objetivos* (divisão igual da meta entre os ativos elegíveis, com o resto em centavos).
- **Conciliação.** Movimentos, cobranças e resultados informados, com rateio proporcional de custos e arredondamento em centavos. Um resultado líquido informado que contradiz o bruto e os custos conhecidos fica pendente, em vez de ser aceito.
- **Correções de lançamentos fechados.** Um lançamento fechado não pode ser substituído: registre um `Reversal` vinculado, reverta primeiro os lançamentos dependentes e depois registre a correção separadamente. O histórico anterior continua reproduzível.
- **Persistência em SQLite.** As escritas rodam em transações `BEGIN IMMEDIATE`, espera de até 15 segundos por bloqueio e checagem de versão, então dois escritores concorrentes não conseguem usar a mesma última vaga. Eventos financeiros e checkpoints recusam `UPDATE` e `DELETE` também na camada do banco. O histórico é reconstituído pelo diário, checkpoints detectam adulteração, e os backups são verificados com `quick_check` e `foreign_key_check`.

## Como rodar

Precisa de Python 3.11 ou mais novo. Não tem dependência externa.

```bash
git clone https://github.com/lucasdmcoelho-byte/strategos-core.git
cd strategos-core
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .

PYTHONPATH=src python examples/demo.py
```

A demo usa só dados sintéticos. Ela mostra o núcleo recusando entrada inválida, o protocolo tratando duplicata, revisão antiga e conflito, e as visões de planejamento gravadas em SQLite.

## Interface web local

Depois de instalar o pacote, inicie a interface no endereço local:

```bash
python -m strategos.ui
```

Abra `http://127.0.0.1:8765` no navegador. A interface disponibiliza as cinco modalidades determinísticas de cálculo e não exige dependências adicionais. Ela aceita conexões somente da própria máquina, não salva os dados do formulário e não conecta a corretoras nem envia ordens. Encerre com `Ctrl+C`.

## Testes

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests -v
```

A suíte é a original desses módulos, com fixtures sintéticas. O GitHub Actions roda `mypy --strict` e os testes em Python 3.11, 3.12 e 3.13.

```bash
pip install -e ".[dev]"
python -m mypy --strict src/strategos
```

O job de qualidade no CI também verifica o CRAP score (máximo 50 nas funções alteradas dos módulos de produção) e roda Mutmut no cálculo da linha do tesouro (mutation score mínimo de 75%). O escopo do teste de mutação é intencional; StrykerJS não oferece suporte a Python.

## Organização do projeto

```
src/strategos/
  settings.py              ids do aplicativo, versões, limites e outras constantes
  data_access.py           comandos SQLite nomeados e parametrizados
  codec.py                 codificação wire do diário
  json_types.py            acessores verificados para JSON decodificado
  calculation_types.py     registros de cálculo e validadores de entrada
  calculation.py           matemática determinística (quantidade, objetivo, risco, capital)
  __init__.py              API pública de cálculo
  ui.py, ui.html           interface web local opcional e endpoint de cálculo
  calculation_transfer_types.py, calculation_transfer.py
                           perfis locais e pedidos de cálculo
  communication_types.py, communication.py
                           registros de mensagem, validação e estado da sessão
  *.schema.json            schemas das mensagens
  radar.py, operations.py  diários de planejamento e operações em SQLite
  treasury_types.py, treasury.py
                           registros da tesouraria e projeções de exposição/margem
  store_types.py, treasury_store.py
                           registros do diário financeiro, versionamento, backup/restore
  reconciliation_types.py, reconciliation.py
                           movimentos, custos, resultados relatados
  tax_types.py, tax_provision.py
                           provisão gerencial de imposto
  tariff_types.py, tariff_profile.py
                           estimativas documentadas de tarifas
  integration_types.py, treasury_integration.py
                           ponte tesouraria + operações e visões de planejamento
  battle_trail.py, geometry_protocol.py, participation.py, desktop_adapter.py, interactive_proof.py
                           módulos de apoio mantidos porque o núcleo depende deles
  wire.py                  formato wire em inglês e compatibilidade com chaves em português depreciadas
tests/                     testes unitários e fixtures sintéticas de mensagens
examples/demo.py           demo executável
DECISIONS.md               decisões de projeto e correções
CHANGELOG.md               histórico de versões
```

## Status do projeto

- **Testado em engenharia.** Os módulos daqui passam nos testes unitários, incluindo rollback, reinício, concorrência e backup.
- **Não é um sistema de trading.** Não conecta em corretora, não envia ordem e não gera sinal de compra ou venda.
- **Sem promessa de lucro.** Nada aqui demonstra ou afirma vantagem financeira. Teste passando mostra que o código faz o que foi especificado, não que alguma estratégia dá dinheiro.
- **Não homologado para capital real.** O projeto original registra o uso com capital real como não homologado.
- **Edição extraída.** Integrações com corretora e pesquisa de estratégia ficaram de fora de propósito.

As decisões de projeto estão em [DECISIONS.md](DECISIONS.md).

## Licença

MIT. Veja [LICENSE](LICENSE).

## Autor

Lucas Coelho — Belém, Brazil
