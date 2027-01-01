"""Candidate offline JSON boundary and in-memory protocol proof."""

from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import re

from .calculation_transfer import calculate


VERSION = 'strategos/1'
RADAR_VERSION = 'strategos/1.1'
OPERATIONS_VERSION = 'strategos/1.2'
_VERSIONS = (VERSION, RADAR_VERSION, OPERATIONS_VERSION)
_OPERATIONAL_TYPES = {'INTENCAO', 'ORDEM', 'FILL', 'ENCERRAMENTO_PL'}
_SCHEMA = json.loads(Path(__file__).with_name('communication.schema.json').read_text(encoding='utf-8'))
_TYPES = {
    _SCHEMA['$defs'][entry['$ref'].rsplit('/', 1)[-1]]['properties']['tipo']['const']
    for entry in _SCHEMA['oneOf']
}
_OUTBOUND = {'ESTADO', 'RELATORIO', 'PENDENCIA', 'CALCULO_RESULTADO'}
_FACTS = {'ORDEM', 'FILL', 'ENCERRAMENTO_PL'}
_FENCE = re.compile(r'```json[^\S\r\n]*\r?\n(.+?)\r?\n```', re.DOTALL)
_JSON_TYPES = {'object': dict, 'array': list, 'integer': int, 'string': str,
               'boolean': bool, 'null': type(None)}


class CommunicationError(ValueError):
    def __init__(self, code, path, detail):
        self.code = code
        self.path = path
        self.detail = detail
        super().__init__(f'{code} {path} {detail}')


def _error(code, path, detail):
    raise CommunicationError(code, path, detail)


def _time(value, path):
    if (type(value) is not str or not re.fullmatch(_SCHEMA['$defs']['time']['pattern'], value)
            or value.endswith('-00:00')):
        _error('HORARIO_INVALIDO', path, 'Informe data e hora com fuso conhecido.')
    if value[-1] != 'Z' and (int(value[-5:-3]) >= 24 or int(value[-2:]) >= 60):
        _error('HORARIO_INVALIDO', path, 'Deslocamento de fuso inválido.')
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        _error('HORARIO_INVALIDO', path, 'Data, hora ou fuso inválido.')


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _error('JSON_INVALIDO', '$', f'Chave JSON repetida: {key!r}.')
        result[key] = value
    return result


def _constant(value):
    _error('JSON_INVALIDO', '$', f'Constante JSON inválida: {value}.')


def _decode(raw):
    if type(raw) is not str:
        _error('JSON_INVALIDO', '$', 'Informe texto JSON.')
    text = raw.strip()
    block = _FENCE.fullmatch(text)
    if block:
        text = block[1]
    try:
        message = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
        json.dumps(message, ensure_ascii=False, allow_nan=False).encode('utf-8')
        return message
    except CommunicationError:
        raise
    except (ValueError, OverflowError, RecursionError) as error:
        _error('JSON_INVALIDO', '$', str(error))


def _check(value, spec, path='$'):
    """Evaluate the JSON Schema keywords used by the bundled candidate."""
    if '$ref' in spec:
        _check(value, _SCHEMA['$defs'][spec['$ref'].rsplit('/', 1)[-1]], path)
        return
    if 'anyOf' in spec:
        if value is not None:
            _check(value, spec['anyOf'][0], path)
        return
    if 'oneOf' in spec:
        for branch in spec['oneOf']:
            try:
                _check(value, branch, path)
                return
            except CommunicationError:
                continue
        _error('VALOR_INVALIDO', path, 'Nenhuma variante do esquema corresponde.')
    if 'type' in spec and type(value) is not _JSON_TYPES[spec['type']]:
        _error('TIPO_INVALIDO', path, f'Tipo esperado: {spec["type"]}.')
    if 'const' in spec and (type(value) is not type(spec['const']) or value != spec['const']):
        _error('VALOR_INVALIDO', path, 'Valor incompatível com a versão ou a categoria.')
    if 'enum' in spec and value not in spec['enum']:
        _error('VALOR_INVALIDO', path, f'Valores permitidos: {spec["enum"]}.')
    if 'properties' in spec:
        for key in value:
            if key not in spec['properties']:
                _error('CAMPO_DESCONHECIDO', f'{path}.{key}', 'Campo fora do contrato candidato.')
        for key in spec['required']:
            if key not in value:
                _error('CAMPO_OBRIGATORIO', f'{path}.{key}', 'Campo obrigatório ausente.')
        for key, child in value.items():
            _check(child, spec['properties'][key], f'{path}.{key}')
    if 'items' in spec:
        if len(value) < spec['minItems']:
            _error('VALOR_INVALIDO', path, 'Quantidade insuficiente de itens.')
        for index, child in enumerate(value):
            _check(child, spec['items'], f'{path}[{index}]')
    if ('minimum' in spec and value < spec['minimum']
            or 'maximum' in spec and value > spec['maximum']):
        _error('VALOR_INVALIDO', path, 'Inteiro fora do domínio.')
    if 'format' in spec:
        _time(value, path)
    if 'pattern' in spec:
        pattern = spec['pattern']
        matches = re.fullmatch(pattern, value) if pattern.startswith('^') else re.search(pattern, value)
        if not matches:
            _error('VALOR_INVALIDO', path, 'Formato incompatível com o esquema.')
    if ('minLength' in spec and len(value) < spec['minLength']
            or 'maxLength' in spec and len(value) > spec['maxLength']):
        _error('VALOR_INVALIDO', path, 'Comprimento fora do domínio.')


def _required(data, keys):
    for key in keys:
        if key not in data:
            _error('CAMPO_OBRIGATORIO', f'$.dados.{key}', 'Campo exigido nesta operação.')


def _compare_limits(lower, upper):
    if Decimal(lower) > Decimal(upper):
        _error('INTERVALO_INVALIDO', '$.dados', 'Limite inferior maior que o superior.')


def _validate_values(message):
    kind, data = message['tipo'], message['dados']
    if kind == 'ESTADO' and 'operacional' in data and message['schema'] != OPERATIONS_VERSION:
        _error('VERSAO_OPERACIONAL_EXIGIDA', '$.schema', 'O contexto operacional exige a versão 1.2.')
    for region in data.get('regioes', ()):
        if region is not None:
            _compare_limits(region['minimo'], region['maximo'])
    scenarios = set()
    for scenario in data.get('cenarios', ()):
        if scenario['id'] in scenarios:
            _error('ID_DUPLICADO', '$.dados.cenarios', 'ID de cenário repetido no plano.')
        scenarios.add(scenario['id'])
        region = scenario['entrada']
        if region is not None:
            _compare_limits(region['minimo'], region['maximo'])
        conditions = set()
        for condition in scenario['condicoes']:
            if condition['id'] in conditions:
                _error('ID_DUPLICADO', '$.dados.cenarios.condicoes', 'ID de condição repetido.')
            conditions.add(condition['id'])
            if condition.get('operador') == 'intervalo':
                _compare_limits(condition['minimo'], condition['maximo'])
    for strategy in [data.get('estrategia', {}), *(
        item.get('estrategia', {}) for item in data.get('cenarios', ())
    )]:
        if 'corte_informacional' in strategy:
            _timestamp_order(_time(strategy['corte_informacional'], '$.dados.estrategia.corte_informacional'),
                             _time(message['criado_em'], '$.criado_em'),
                             '$.dados.estrategia.corte_informacional')
        if any(strategy.get(key) is not None for key in ('preco_saida', 'stop_financeiro')):
            if 'unidade_preco' not in strategy:
                _error('CAMPO_OBRIGATORIO', '$.dados.estrategia.unidade_preco', 'Informe BRL/acao.')
    if kind == 'INTENCAO':
        if data['tipo_ordem'] == 'limitada' and data.get('preco_limite') is None:
            _error('DADOS_INSUFICIENTES', '$.dados.preco_limite', 'Informe o preço limite da proposta.')
        if data['tipo_ordem'] == 'mercado' and data.get('preco_limite') is not None:
            _error('VALOR_INVALIDO', '$.dados.preco_limite', 'Intenção a mercado não usa preço limite.')
        if (('plano_id' in message) != ('revisao_base' in message)
                or ('plano_id' not in message and 'cenario_id' in data)):
            _error('DADOS_INSUFICIENTES', '$.plano_id', 'Referência exige plano e revisão base.')
    if kind == 'ORDEM' and data['acao'] == 'registrar':
        _required(data, ('ativo', 'lado', 'quantidade', 'preco_limite', 'unidade'))
    if kind == 'ORDEM' and message['schema'] == OPERATIONS_VERSION:
        metadata = {'posicao_id', 'operacao_id', 'efeito_posicao', 'ativo', 'lado', 'intencao_id'}
        if data['acao'] == 'registrar':
            _required(data, ('posicao_id', 'operacao_id', 'efeito_posicao'))
        elif metadata.intersection(data):
            _error('CAMPO_NAO_PERMITIDO', '$.dados', 'A atualização preserva a identidade da ordem.')
        else:
            changing = {'quantidade', 'preco_limite'}.intersection(data)
            if (data['acao'] == 'alterar') != bool(changing):
                _error('VALOR_INVALIDO', '$.dados', 'Quantidade ou preço só se aplica à alteração.')
    if kind in {'FILL', 'ENCERRAMENTO_PL'} and 'custos' in data:
        _required(data, ('moeda',))
        if data['custos'] is not None and Decimal(data['custos']) < 0:
            _error('VALOR_INVALIDO', '$.dados.custos', 'Custo informado deve ser não negativo.')


def validate(raw: str) -> dict:
    """Validate a standalone message. Session and authority checks follow in preview."""
    message = _decode(raw)
    if type(message) is not dict:
        _error('INVALID_SCHEMA', '$', 'O pacote deve ser um objeto JSON único.')
    if message.get('schema') not in _VERSIONS:
        _error('INVALID_SCHEMA', '$.schema', 'Versão incompatível.')
    kind = message.get('tipo')
    if type(kind) is not str or kind not in _TYPES:
        _error('INVALID_SCHEMA', '$.tipo', 'Categoria desconhecida.')
    definition = f'v12{kind}' if message['schema'] == OPERATIONS_VERSION and kind in _OPERATIONAL_TYPES else kind
    _check(message, _SCHEMA['$defs'][definition])
    _validate_values(message)
    return message


@dataclass(frozen=True)
class ReviewItem:
    original: str
    status: str
    message: dict | None = None
    code: str | None = None
    path: str | None = None
    detail: str | None = None
    effects: tuple[str, ...] = ()


@dataclass(frozen=True)
class Preview:
    items: tuple[ReviewItem, ...]
    base_version: int

    @property
    def valid(self):
        return bool(self.items) and all(item.code is None for item in self.items)


@dataclass(frozen=True)
class Application:
    applied: bool
    items: tuple[ReviewItem, ...]


@dataclass
class _State:
    plans: dict = field(default_factory=dict)
    observations: dict = field(default_factory=dict)
    events: dict = field(default_factory=dict)
    queries: dict = field(default_factory=dict)
    calculations: dict = field(default_factory=dict)
    abc: dict = field(default_factory=dict)
    priorities: dict = field(default_factory=dict)
    orders: set = field(default_factory=set)
    fills: dict = field(default_factory=dict)
    version: int = 0

    @property
    def snapshot_id(self):
        return f'snapshot-{self.version}'


def _timestamp_order(earlier, later, path):
    if earlier > later:
        _error('ORDEM_TEMPORAL_INVALIDA', path, 'Data posterior ao marco permitido.')


def _reference(value, collection, path):
    if value not in collection:
        _error('UNKNOWN_REFERENCE', path, f'Referência desconhecida: {value}.')
    return collection[value] if isinstance(collection, dict) else value


def _check_temporality(message, now):
    data = message['dados']
    created = _time(message['criado_em'], '$.criado_em')
    if created > now:
        _error('DADO_FUTURO', '$.criado_em', 'Mensagem posterior ao horário de validação.')
    if 'observado_em' in data:
        _timestamp_order(_time(data['observado_em'], '$.dados.observado_em'), created,
                         '$.dados.observado_em')
    if 'horario' in data:
        _timestamp_order(_time(data['horario'], '$.dados.horario'), created, '$.dados.horario')
    if 'validade' in data:
        validity = _time(data['validade'], '$.dados.validade')
        _timestamp_order(created, validity, '$.dados.validade')
        if validity <= now:
            _error('DADO_VENCIDO', '$.dados.validade', 'Validade da mensagem expirada.')
    return created


def _strategy_updates(state, plan_id, data, *, frozen_originals):
    """Stage explicit A/B/C updates and retain the latest revision per namespace."""
    updates = {}
    scopes = [(None, data.get('estrategia', {}))]
    scopes.extend((row['id'], row.get('estrategia', {})) for row in data.get('cenarios', ()))
    for scenario_id, strategy in scopes:
        for record in strategy.get('registros_abc', ()):
            key = (plan_id, scenario_id, record['id'])
            if key in updates:
                _error('ID_DUPLICADO', '$.dados.estrategia.registros_abc', 'ID A/B/C repetido.')
            previous = state.abc.get(key)
            if frozen_originals and previous is not None and previous['tipo'] in {'A', 'B'}:
                if record != previous:
                    _error('ORIGINAL_ABC_CONGELADO', '$.dados.estrategia.registros_abc',
                           'Preserve o original A/B e registre atualizações como C.')
                updates[key] = previous
                continue
            if previous is None:
                valid = record['revisao'] == 1 and 'revisao_anterior' not in record
            else:
                valid = (record['tipo'] == previous['tipo']
                         and record.get('revisao_anterior') == previous['revisao']
                         and record['revisao'] == previous['revisao'] + 1)
            if not valid:
                _error('REVISAO_ABC_INCOMPATIVEL', '$.dados.estrategia.registros_abc',
                       'Use revisão inicial 1 ou vincule a revisão imediatamente anterior.')
            updates[key] = record
    state.abc.update(updates)


def _merge_strategy(state, plan_id, scenario_id, previous, update):
    strategy = previous | update
    if 'registros_abc' in update:
        strategy['registros_abc'] = [
            record for (owner, scope, _), record in state.abc.items()
            if owner == plan_id and scope == scenario_id
        ]
    return strategy


class Session:
    """In-memory synthetic state. The caller supplies the clock and human decisions."""

    def __init__(self, session_id: str, *, evidence_ids=(), position_ids=(), calculator=None,
                 wire_version=VERSION):
        _check(session_id, _SCHEMA['$defs']['id'], '$.sessao')
        self._session_id = session_id
        self._evidence = frozenset(evidence_ids)
        self._positions = frozenset(position_ids)
        self._calculator = calculator
        if wire_version not in _VERSIONS:
            _error('INVALID_SCHEMA', '$.schema', 'Versão de exportação desconhecida.')
        self._wire_version = wire_version
        self._state = _State()

    def _register_evidence_ids(self, identifiers):
        self._evidence = self._evidence.union(identifiers)

    def preview(self, originals, *, now: str) -> Preview:
        review, _ = self._evaluate(originals, _time(now, '$.agora'))
        return review

    def apply(self, preview: Preview, *, authorized: bool, now: str, confirmed_ids=()) -> Application:
        if not preview.valid:
            return Application(False, preview.items)
        if authorized is not True:
            return Application(False, tuple(
                replace(item, status='RECUSADO', code='AUTORIZACAO_EXIGIDA', path='$',
                        detail='Autorize a aplicação fora do JSON.')
                for item in preview.items
            ))
        if isinstance(confirmed_ids, str):
            _error('TIPO_INVALIDO', '$.confirmacoes', 'Forneça uma coleção de IDs confirmados.')
        confirmed = frozenset(confirmed_ids)
        updated, staged = self._evaluate(
            (item.original for item in preview.items), _time(now, '$.agora'), confirmed,
        )
        if not updated.valid:
            return Application(False, updated.items)
        if any(item.status != 'JA_APLICADO' for item in updated.items):
            changed_effect = any((before.status, before.effects) != (after.status, after.effects)
                                 for before, after in zip(preview.items, updated.items))
            if preview.base_version != updated.base_version or changed_effect:
                return Application(False, tuple(
                    replace(item, status='RECUSADO', code='PREVIA_DESATUALIZADA', path='$',
                            detail='Gere uma nova prévia antes de aplicar.')
                    for item in updated.items
                ))
        self._state = staged
        return Application(True, tuple(
            replace(item, status='APLICADO') if item.status != 'JA_APLICADO' else item
            for item in updated.items
        ))

    def _evaluate(self, originals, now, confirmed=None):
        staged = deepcopy(self._state)
        items = []
        for original in originals:
            message = None
            try:
                message = validate(original)
                effects = self._stage(staged, original, message, now, confirmed)
                if effects is None:
                    status = 'JA_APLICADO'
                elif message['tipo'] in _FACTS:
                    status = 'EXIGE_CONFIRMACAO'
                else:
                    status = 'PRONTO'
                item = ReviewItem(original, status, deepcopy(message), effects=effects or ())
            except CommunicationError as error:
                item = ReviewItem(original, 'RECUSADO', message, error.code, error.path, error.detail)
            items.append(item)
        return Preview(tuple(items), self._state.version), staged

    def _stage(self, state, original, message, now, confirmed):
        identifier, kind, data = message['id'], message['tipo'], message['dados']
        if message['sessao'] != self._session_id:
            _error('SESSAO_DIVERGENTE', '$.sessao', 'A mensagem pertence a outra sessão.')
        if kind in _OUTBOUND:
            _error('DIRECAO_NAO_PERMITIDA', '$.tipo', 'Categoria exclusiva de exportação.')
        previous = state.events.get(identifier) or state.queries.get(identifier)
        if previous is not None:
            if message != previous.message:
                _error('CONFLITO_DE_EVENTO', '$.id', 'ID já associado a outro conteúdo.')
            return None
        created = _check_temporality(message, now)
        if kind in _FACTS and confirmed is not None and identifier not in confirmed:
            _error('CONFIRMACAO_HUMANA_EXIGIDA', '$.id', 'Confirme o fato fora do JSON.')
        correction = None
        if 'corrige' in message:
            correction = _reference(message['corrige'], state.events, '$.corrige').message
            if correction['tipo'] != kind:
                _error('CORRECAO_INCOERENTE', '$.corrige', 'A correção deve manter a categoria.')
            _timestamp_order(_time(correction['criado_em'], '$.corrige'), created, '$.criado_em')
        for evidence in data.get('evidencias', ()):
            _reference(evidence, self._evidence, '$.dados.evidencias')
        if kind in {'PLANO', 'REVISAO'}:
            for scenario in data.get('cenarios', ()):
                for condition in scenario['condicoes']:
                    for evidence in condition.get('evidencias', ()):
                        _reference(evidence, self._evidence, '$.dados.cenarios.condicoes.evidencias')
        if kind in {'PLANO', 'REVISAO', 'INVALIDACAO', 'AVALIACAO', 'INTENCAO', 'CALCULO_SOLICITACAO'}:
            effects = self._plan_event(state, message, now)
        elif kind == 'OBSERVACAO':
            effects = self._observation_event(state, message, correction, created, now)
        elif kind in _FACTS:
            effects = self._fact_event(state, message, correction)
        elif kind == 'PRIORIZACAO':
            prior = state.priorities.get(data['ativo'])
            if prior and created < _time(prior['criado_em'], '$.dados.prioridades'):
                _error('DADO_DESATUALIZADO', '$.criado_em', 'Já existe prioridade mais recente no Radar.')
            state.priorities[data['ativo']] = data | {
                'mensagem_id': identifier, 'origem': message['origem'], 'criado_em': message['criado_em'],
            }
            effects = ('PRIORIDADE_DECLARADA',)
        elif kind == 'CONSULTA':
            filters = data.get('filtros', {})
            for key, collection in (('plano_id', state.plans), ('ordem_id', state.orders),
                                    ('posicao_id', self._positions)):
                if key in filters:
                    _reference(filters[key], collection, f'$.dados.filtros.{key}')
            effects = ('CONSULTA_SOMENTE_LEITURA',)
            state.queries[identifier] = ReviewItem(original, 'APLICADO', message, effects=effects)
            return effects
        else:
            effects = ('MEMORIA_DESCRITIVA',)

        state.events[identifier] = ReviewItem(original, 'APLICADO', message, effects=effects)
        state.version += 1
        return effects

    def _plan_event(self, state, message, now):
        kind, data = message['tipo'], message['dados']
        plan_id = message.get('plano_id')
        frozen = self._wire_version != VERSION or message['schema'] != VERSION
        if kind == 'PLANO':
            if plan_id in state.plans:
                _error('CONFLITO_DE_EVENTO', '$.plano_id', 'Plano existente exige mensagem de revisão.')
            _strategy_updates(state, plan_id, data, frozen_originals=frozen)
            state.plans[plan_id] = (message, data, 1, 'vigente')
            return ('PLANO_PROPOSTO',)
        if plan_id is None:
            return ('INTENCAO_SIMULADA',)
        previous, current, revision, status = _reference(plan_id, state.plans, '$.plano_id')
        if message['revisao_base'] != revision:
            _error('STALE_REVISION', '$.revisao_base', f'Revisão atual: {revision}. Exporte o estado atual.')
        if 'snapshot_id' in data and data['snapshot_id'] != state.snapshot_id:
            _error('SNAPSHOT_DESATUALIZADO', '$.dados.snapshot_id', 'Exporte o estado atual.')
        _timestamp_order(_time(previous['criado_em'], '$.plano_id'),
                         _time(message['criado_em'], '$.criado_em'), '$.criado_em')
        if kind == 'REVISAO':
            frozen = frozen or any(
                event.message.get('plano_id') == plan_id and event.message['schema'] != VERSION
                for event in state.events.values()
            )
            _strategy_updates(state, plan_id, data, frozen_originals=frozen)
            changed = current | {key: value for key, value in data.items()
                                 if key not in {'motivo', 'snapshot_id'}}
            if 'estrategia' in data:
                changed['estrategia'] = _merge_strategy(
                    state, plan_id, None, current.get('estrategia', {}), data['estrategia'],
                )
            if 'cenarios' in data:
                prior = {row['id']: row for row in current['cenarios']}
                changed['cenarios'] = [
                    row | {'estrategia': _merge_strategy(
                        state, plan_id, row['id'], prior.get(row['id'], {}).get('estrategia', {}),
                        row.get('estrategia', {}),
                    )}
                    if 'estrategia' in row or 'estrategia' in prior.get(row['id'], {}) else row
                    for row in data['cenarios']
                ]
            state.plans[plan_id] = (message, changed, revision + 1, 'vigente')
            return ('PLANO_REVISADO',)
        if kind == 'INVALIDACAO':
            state.plans[plan_id] = (message, current | {'validade': data['validade']},
                                    revision + 1, 'invalidado')
            return ('PLANO_INVALIDADO',)
        if status == 'invalidado' or _time(current['validade'], '$.dados.validade') <= now:
            _error('PLANO_INATIVO', '$.plano_id', 'Plano invalidado ou vencido.')
        if kind == 'INTENCAO' and data['ativo'] != current['ativo']:
            _error('REFERENCIA_INCOERENTE', '$.dados.ativo', 'Ativo diferente do plano.')
        if 'cenario_id' in data:
            scenarios = {scenario['id']: scenario for scenario in current['cenarios']}
            scenario = _reference(data['cenario_id'], scenarios, '$.dados.cenario_id')
            if kind == 'CALCULO_SOLICITACAO':
                state.calculations[message['id']] = calculate(self._calculator, scenario, data)
                return ('CALCULO_SIMULADO',)
            if kind == 'INTENCAO':
                if (scenario['lado'] == 'neutro' or scenario['entrada'] is None
                        or scenario.get('dados_ausentes') or scenario['estado'] in
                        {'em_investigacao', 'sem_oportunidade', 'inconclusivo', 'invalidado', 'expirado', 'esgotado'}):
                    _error('CENARIO_INCOMPLETO', '$.dados.cenario_id', 'Cenário sem premissas para intenção.')
                if data['lado'] != scenario['lado']:
                    _error('REFERENCIA_INCOERENTE', '$.dados.lado', 'Lado diferente do cenário.')
            if kind == 'AVALIACAO':
                conditions = {condition['id']: condition for condition in scenario['condicoes']}
                condition = _reference(data['condicao_id'], conditions, '$.dados.condicao_id')
                if 'validade' in condition and _time(condition['validade'], '$.dados.validade') <= now:
                    _error('DADO_VENCIDO', '$.dados.condicao_id', 'Condição vencida.')
                for event_id in data.get('observacao_ids', ()):
                    event = _reference(event_id, state.events, '$.dados.observacao_ids').message
                    observed = _time(data['observado_em'], '$.dados.observado_em')
                    if event['tipo'] != 'OBSERVACAO' or not any(
                        row['ativo'] == current['ativo'] and 'valor' in row
                        and _time(row['observado_em'], '$.dados.observacao_ids') <= observed
                        and now < _time(row['validade'], '$.dados.observacao_ids')
                        for row in event['dados']['itens']
                    ):
                        _error('REFERENCIA_INCOERENTE', '$.dados.observacao_ids',
                               'A avaliação exige observação vigente do mesmo ativo.')
        return ('AVALIACAO_REGISTRADA',) if kind == 'AVALIACAO' else ('INTENCAO_SIMULADA',)

    def _observation_event(self, state, message, correction, created, now):
        effects = []
        keys = set()
        staged_rows = {}
        original_keys = set()
        if correction:
            original_keys = {(row['ativo'], row['campo']) for row in correction['dados']['itens']}
        for row in message['dados']['itens']:
            key = (row['ativo'], row['campo'])
            if key in keys:
                _error('ID_DUPLICADO', '$.dados.itens', 'Campo do mesmo ativo repetido no lote.')
            keys.add(key)
            if correction and key not in original_keys:
                _error('CORRECAO_INCOERENTE', '$.corrige', 'Ativo ou campo ausente no original.')
            if row.get('evidencia_id') is not None:
                _reference(row['evidencia_id'], self._evidence, '$.dados.itens.evidencia_id')
            observed = _time(row['observado_em'], '$.dados.itens.observado_em')
            validity = _time(row['validade'], '$.dados.itens.validade')
            _timestamp_order(observed, created, '$.dados.itens.observado_em')
            _timestamp_order(observed, validity, '$.dados.itens.validade')
            prior = state.observations.get(key)
            if prior and row['unidade'] != prior['unidade']:
                _error('UNIDADE_INCOERENTE', '$.dados.itens.unidade', 'Unidade diferente do campo registrado.')
            if row['campo'] in {'preco', 'vwap'} and row['unidade'] != 'BRL/acao':
                _error('UNIDADE_INCOERENTE', '$.dados.itens.unidade', 'Preço e VWAP usam BRL por ação.')
            if 'valor' not in row:
                effects.append('CAMPO_PRESERVADO')
            elif prior and observed < _time(prior['observado_em'], '$.dados.itens.observado_em'):
                effects.append('OBSERVACAO_ATRASADA')
            elif validity <= now:
                effects.append('OBSERVACAO_VENCIDA')
            else:
                if prior and observed == _time(prior['observado_em'], '$.dados.itens.observado_em'):
                    if message.get('corrige') != prior['mensagem_id']:
                        _error('CONFLITO_DE_OBSERVACAO', '$.dados.itens.observado_em',
                               'O mesmo instante exige correção vinculada à observação atual.')
                staged_rows[key] = row | {'mensagem_id': message['id']}
                effects.append('OBSERVACAO_ATUALIZADA')
        state.observations.update(staged_rows)
        return tuple(effects)

    def _fact_event(self, state, message, correction):
        if message['schema'] == OPERATIONS_VERSION:
            _error('FATO_OPERACIONAL_EXIGE_MODO', '$.schema', 'Abra o modo de registro operacional.')
        kind, data = message['tipo'], message['dados']
        key = 'posicao_id' if kind == 'ENCERRAMENTO_PL' else 'ordem_id'
        entity = message[key]
        if correction and correction[key] != entity:
            _error('CORRECAO_INCOERENTE', '$.corrige', 'A correção deve manter a referência.')
        if kind == 'ORDEM':
            if data['acao'] == 'registrar' and not correction:
                if entity in state.orders:
                    _error('CONFLITO_DE_EVENTO', '$.ordem_id', 'Identificador de ordem já registrado.')
                state.orders.add(entity)
            else:
                _reference(entity, state.orders, '$.ordem_id')
        elif kind == 'FILL':
            _reference(entity, state.orders, '$.ordem_id')
            fill = data['fill_id']
            if correction and correction['dados']['fill_id'] != fill:
                _error('CORRECAO_INCOERENTE', '$.dados.fill_id', 'Identificador de execução divergente.')
            if fill in state.fills and not correction:
                _error('CONFLITO_DE_EVENTO', '$.dados.fill_id', 'Identificador de execução já registrado.')
            state.fills[fill] = entity
        else:
            _reference(entity, self._positions, '$.posicao_id')
        return ('REGISTRO_SINTETICO_DE_FATO',)

    def applied_records(self) -> tuple[ReviewItem, ...]:
        """Return original state events and validation outcomes, in application order."""
        return deepcopy(tuple(self._state.events.values()))

    def _export(self, kind, identifier, now, data, **references):
        _time(now, '$.agora')
        message = {'schema': self._wire_version, 'id': identifier, 'tipo': kind, 'sessao': self._session_id,
                   'criado_em': now, 'origem': 'strategos', 'dados': data, **references}
        return validate(json.dumps(message, ensure_ascii=False))

    def _export_with_references(self, kind, identifier, now, data):
        result = self._export(kind, identifier, now, data)
        for reference in result['dados']['referencias']:
            _reference(reference, self._state.events, '$.dados.referencias')
        return result

    def export_report(self, identifier: str, *, now: str, resumo: str, referencias: list[str],
                      calculos: list[dict] | None = None) -> dict:
        data = {'snapshot_id': self._state.snapshot_id, 'resumo': resumo, 'referencias': referencias}
        if calculos is not None:
            data['calculos'] = calculos
        return self._export_with_references('RELATORIO', identifier, now, data)

    def export_pending(self, identifier: str, *, now: str, pergunta: str, motivo: str,
                       referencias: list[str]) -> dict:
        data = {'snapshot_id': self._state.snapshot_id, 'pergunta': pergunta, 'motivo': motivo,
                'referencias': referencias}
        return self._export_with_references('PENDENCIA', identifier, now, data)

    def export_calculation(self, request_id: str, identifier: str, *, now: str) -> dict:
        result = _reference(request_id, self._state.calculations, '$.dados.solicitacao_id')
        request = self._state.events[request_id].message
        return self._export('CALCULO_RESULTADO', identifier, now,
                            result | {'solicitacao_id': request_id},
                            plano_id=request['plano_id'], revisao_base=request['revisao_base'])

    def _plan_context(self, key, plan, history):
        current, revision = plan[1:3]
        linked_ids = dict.fromkeys(
            identifier for event in history if event['tipo'] == 'AVALIACAO'
            for identifier in event['dados'].get('observacao_ids', ())
        )
        linked = []
        for identifier in linked_ids:
            event = self._state.events[identifier].message
            rows = [row for row in event['dados']['itens'] if row['ativo'] == current['ativo']]
            projection = {key: event[key] for key in ('id', 'origem', 'criado_em', 'corrige') if key in event}
            linked.append(projection | {'itens': rows})
        return {'plano_id': key, 'revisao': revision, 'vigente': current | {'revisao': revision},
                'historico': history, 'observacoes_referenciadas': linked}

    def export_state(self, identifier: str, *, now: str, ativo=None, plano_id=None,
                     sessao=None, detalhado=False) -> dict:
        instant = _time(now, '$.agora')
        state = self._state
        if sessao is not None and sessao != self._session_id:
            _error('SESSAO_DIVERGENTE', '$.sessao', 'A recuperação está restrita à sessão local.')
        if plano_id is not None:
            _reference(plano_id, state.plans, '$.plano_id')
        detailed = detalhado or any(value is not None for value in (ativo, plano_id, sessao))
        selected = {key: plan for key, plan in state.plans.items()
                    if (plano_id is None or key == plano_id) and (ativo is None or plan[1]['ativo'] == ativo)}
        assets = {plan[1]['ativo'] for plan in selected.values()}
        if ativo is not None and plano_id is None:
            assets.add(ativo)
        plans = [
            {'plano_id': plan_id, 'ativo': data['ativo'], 'revisao': revision,
             'estado': 'expirado' if status == 'vigente' and
             _time(data['validade'], '$.dados.validade') <= instant else status,
             'mensagem_id': message['id'], 'validade': data['validade']}
            for plan_id, (message, data, revision, status) in selected.items()
        ]
        records = []
        context_history = {key: [] for key in selected}
        observations = [row for row in state.observations.values()
                        if (ativo is None and plano_id is None) or row['ativo'] in assets]
        observation_ids = {row['mensagem_id'] for row in observations}
        for identifier_in_state, record in state.events.items():
            owner = record.message.get('plano_id')
            kind = record.message['tipo']
            if owner in selected and kind in {'PLANO', 'REVISAO', 'INVALIDACAO', 'AVALIACAO'}:
                context_history[owner].append(record.message)
            if (ativo is not None or plano_id is not None) and owner not in selected:
                is_priority = kind == 'PRIORIZACAO' and record.message['dados']['ativo'] in assets
                if identifier_in_state not in observation_ids and not is_priority:
                    continue
            item = {'id': identifier_in_state, 'tipo': record.message['tipo'],
                    'efeitos': list(record.effects)}
            for key in ('corrige', 'plano_id', 'revisao_base', 'ordem_id', 'posicao_id'):
                if key in record.message:
                    item[key] = record.message[key]
            records.append(item)
        data = {'snapshot_id': state.snapshot_id, 'versao': state.version, 'planos': plans,
                'observacoes': observations, 'registros': records}
        if detailed:
            data['contexto'] = [
                self._plan_context(key, plan, context_history[key]) for key, plan in selected.items()
            ]
        if self._wire_version != VERSION:
            data['prioridades'] = [priority for asset, priority in state.priorities.items()
                                   if (ativo is None and plano_id is None) or asset in assets]
        return self._export('ESTADO', identifier, now, data)
