# STRATEGOS Core

**Matemática financeira determinística e auditável para apoio à decisão.**

> A IA pode organizar a intenção, mas a conta financeira precisa ser determinística e auditável.

O STRATEGOS é um aplicativo local em Python de apoio à decisão financeira, escrito por Lucas Coelho. Um assistente (uma pessoa ou uma IA) pode propor planos, cenários e observações em mensagens estruturadas. O STRATEGOS valida essas mensagens, faz as contas com aritmética decimal exata, guarda um histórico versionado em SQLite e recusa o que estiver desatualizado, contraditório ou sem autorização. A decisão continua sendo da pessoa.

Este repositório é o **núcleo determinístico** do STRATEGOS, separado para avaliação. Não tem interface gráfica, conexão com corretora nem estratégia de trading.

[Read in English](README.md)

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
    C --> D[Núcleo matemático determinístico<br/>Decimal, checagem de finitos<br/>__init__.py]
    C --> E[Tesouraria<br/>exposição, margem, compromissos<br/>treasury*.py]
    E --> F[Planejamento<br/>Matriz de Possibilidades<br/>Meta Restante<br/>Distribuição]
    C --> G[(SQLite<br/>BEGIN IMMEDIATE<br/>versionamento, backups)]
    E --> G
    H[Conciliação<br/>custos, resultados, provisão] --> G
    D --> I[A pessoa decide<br/>e executa]
    F --> I
```

## Recursos

- **Conta decimal exata.** Todo valor monetário é `decimal.Decimal`. Float, `NaN` e infinito são recusados na entrada. Preço precisa estar na grade de tick do instrumento, e quantidade na grade de lote.
- **Cinco modalidades de cálculo.** Por quantidade, por objetivo (quantidade necessária para uma meta líquida), por deslocamento, por risco e por capital (quantidade requerida, admissível e selecionada).
- **Validação de mensagens estruturadas.** As mensagens seguem um schema JSON. A mesma mensagem reenviada é reconhecida como já aplicada (idempotência). Revisão baseada em versão antiga é recusada (`STALE_REVISION`). Mesmo id com conteúdo diferente é conflito (`CONFLITO_DE_EVENTO`). Um lote com erro é desfeito inteiro.
- **Tesouraria.** Exposição, margem, compromissos e perdas consumidas, com evidências que carregam fonte, horário e validade. Evidência ausente ou vencida bloqueia novos compromissos em vez de supor um valor.
- **Planejamento.** *Matriz de Possibilidades* (projeções ideal, conservadora e adversa por cenário), *Meta Restante* e *Distribuição de Objetivos* (divisão igual da meta entre os ativos elegíveis, com o resto em centavos).
- **Conciliação.** Movimentos, cobranças e resultados informados, com rateio proporcional de custos e arredondamento em centavos. Um resultado líquido informado que contradiz o bruto e os custos conhecidos fica pendente, em vez de ser aceito.
- **Persistência em SQLite.** As escritas rodam em transações `BEGIN IMMEDIATE` com checagem de versão, então dois escritores concorrentes não conseguem usar a mesma última vaga. O histórico é reconstituído pelo diário, checkpoints detectam adulteração, e os backups são verificados com `quick_check` e `foreign_key_check`.

## Como rodar

Precisa de Python 3.11 ou mais novo. Não tem dependência externa.

```bash
git clone <url-do-repositorio>
cd strategos-core
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .

PYTHONPATH=src python examples/demo.py
```

A demo usa só dados sintéticos. Ela mostra o núcleo recusando entrada inválida, o protocolo tratando duplicata, revisão antiga e conflito, e as visões de planejamento gravadas em SQLite.

## Testes

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests -v
```

A suíte é a original desses módulos, com fixtures sintéticas. O GitHub Actions roda tudo em Python 3.11, 3.12 e 3.13.

## Status do projeto

- **Testado em engenharia.** Os módulos daqui passam nos testes unitários, incluindo rollback, reinício, concorrência e backup.
- **Não é um sistema de trading.** Não conecta em corretora, não envia ordem e não gera sinal de compra ou venda.
- **Sem promessa de lucro.** Nada aqui demonstra ou afirma vantagem financeira. Teste passando mostra que o código faz o que foi especificado, não que alguma estratégia dá dinheiro.
- **Não homologado para capital real.** O projeto original registra o uso com capital real como não homologado.
- **Edição extraída.** Interface, integrações com corretora e pesquisa de estratégia ficaram de fora de propósito.

As decisões de projeto estão em [DECISIONS.md](DECISIONS.md).

## Licença

MIT, como sugestão. A licença é escolha do autor e deve ser confirmada antes de publicar. Veja [LICENSE](LICENSE).

## Autor

Lucas Coelho — Belém, Brazil
