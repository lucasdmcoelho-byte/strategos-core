"""Presentation adapters for the local synthetic desktop."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from dataclasses import replace
from decimal import Decimal, localcontext
import json
from uuid import uuid4

from . import CONTEXT, Config, Costs, ProjectedProvision, Scenario, _decimal, by_quantity
from .geometry_protocol import geometry
from .reconciliation import Charge
from .calculation_transfer import LocalProfile, _amounts, calculate
from .treasury import Coverage, Evidence, MarginBasis, MarginObservation, MoneyObservation, SessionConfig, Verification
from .treasury_integration import PriceCase, Pricing
from .tax_provision import TaxEvidence, TaxPolicy

FACTS = {'ORDEM', 'FILL', 'ENCERRAMENTO_PL'}
MODES = ('quantidade', 'objetivo', 'deslocamento', 'risco', 'capital')


def identifier():
    return uuid4().hex


def optional(value, parser=Decimal):
    return parser(value.strip()) if value.strip() else None


def decimal_text(text):
    text = text.strip()
    if ',' in text:
        if '.' in text or text.count(',') != 1:
            raise ValueError('Informe o valor sem separadores de milhar.')
        text = text.replace(',', '.')
    return text


def operational_zone(value):
    if value.startswith(('+', '-')):
        return datetime.fromisoformat('2000-01-01T00:00:00' + value).tzinfo
    try:
        return ZoneInfo(value)
    except (KeyError, ValueError) as error:
        raise ValueError('Selecione um fuso disponível ou informe o deslocamento, como -03:00.') from error


def actual_time(text, zone):
    try:
        timestamp = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError('Informe a data e a hora efetivas, no formato AAAA-MM-DD HH:MM.') from error
    if timestamp.tzinfo is None:
        if zone is None or len(text.strip()) <= 10:
            raise ValueError('Informe a hora completa e configure o fuso operacional.')
        local = timestamp.replace(tzinfo=zone)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise ValueError('Horário local ambíguo. Informe o deslocamento explícito ao final da hora.')
        return local
    return timestamp


def human_evidence(values, now, zone):
    if not values['fonte'].strip() or not values['criterio'].strip() or not values['verificacao']:
        raise ValueError('Informe a fonte, o critério e o estado da verificação.')
    return Evidence(identifier(), values['fonte'], actual_time(values['observado'], zone), now, '1',
                    values['criterio'], actual_time(values['validade'], zone) if values['validade'] else None,
                    Verification(values['verificacao']))


def human_margin(values, proof, coverage=None, safety=None):
    return MarginObservation(proof, MarginBasis(values['base']), Decimal(decimal_text(values['margem'])),
                             coverage, safety)


def opening_request(app, values, zone, margin_evidence, equity_evidence, coverage=None, safety=None):
    config = SessionConfig(
        identifier(), app.account, app.clock().astimezone(zone).date(),
        human_margin(values, margin_evidence, coverage, safety),
        *(Decimal(decimal_text(values[key])) for key in ('seguranca', 'meta', 'risco diario', 'risco operacao')),
        zone,
    )
    equity = MoneyObservation(equity_evidence, Decimal(decimal_text(values['patrimonio'])))
    return app.preview_opening(config, equity, tariff_profile=values.get('perfil tarifário') or None)


def originals(text):
    """Preserve individual JSON object bytes (as Python text) within pasted batches."""
    decoder = json.JSONDecoder()
    stripped = text.strip()
    if not stripped.startswith('['):
        return (text,)
    result = []
    cursor = text.index('[') + 1
    while True:
        cursor += len(text[cursor:]) - len(text[cursor:].lstrip())
        if text[cursor:cursor + 1] == ']':
            if text[cursor + 1:].strip():
                raise ValueError('Há texto após o lote JSON.')
            return tuple(result)
        _, end = decoder.raw_decode(text, cursor)
        result.append(text[cursor:end])
        cursor = end + len(text[end:]) - len(text[end:].lstrip())
        if text[cursor:cursor + 1] == ']':
            continue
        if text[cursor:cursor + 1] != ',' or text[cursor + 1:].lstrip().startswith(']'):
            raise ValueError('Separador inválido no lote JSON.')
        cursor += 1


def instrument(values):
    return Config(values['instrumento'], int(values['lote']), Decimal(values['tick']),
                  int(values['maximo']), Decimal(values['preco maximo']))


def costs(values):
    return Costs(values['custos'], Decimal(values['fixo']), Decimal(values['taxa']))


def pricing_fields(pricing):
    spec, cost = pricing.instrument, pricing.costs
    fields = dict(zip(('instrumento', 'lote', 'tick', 'maximo', 'preco maximo'),
                      (spec.id, spec.lot, spec.tick, spec.max_quantity, spec.max_price)))
    fields.update(provisao=pricing.provision_rate)
    if cost is not None:
        fields.update(custos=cost.id, fixo=cost.fixed, taxa=cost.bilateral_rate)
    for name in ('ideal', 'conservador', 'adverso'):
        case = getattr(pricing, {'conservador': 'conservative', 'adverso': 'adverse'}.get(name, name))
        fields.update({f'entrada {name}': case.entry, f'saida {name}': case.exit})
    fields.update({'margem por acao': pricing.margin_per_share, 'limite externo': pricing.external_quantity,
                   'liquidez': pricing.liquidity})
    return fields


def free_calculation(mode, side, values, *, tariff=None):
    rate = optional(values['provisao'])
    profile = LocalProfile(values['instrumento'], instrument(values), tariff or costs(values),
                           None if rate is None else ProjectedProvision(values['custos'], rate),
                           optional(values['risco operacao']), optional(values['risco diario']),
                           optional(values['exposicao']), optional(values['limite margem'], int),
                           optional(values['limite liquidez'], int))
    data = {'cenario_id': 'livre', 'modalidade': mode}
    for name in ('entrada', 'saida', 'saida_adversa', 'objetivo'):
        if values[name].strip():
            data[name] = values[name].strip()
    for name in ('quantidade', 'selecionada'):
        if values[name].strip():
            data[name] = int(values[name])
    result = calculate(profile, {'lado': side}, data)
    if result['status'] != 'CALCULADO' or mode != 'quantidade':
        return result
    direction = {'compra': 1, 'venda': -1}[side]
    entry = Decimal(data['entrada'])
    scenario = Scenario('livre', profile.instrument, profile.costs, direction, entry, Decimal(data['saida']))
    potential = by_quantity(scenario, data['quantidade'], provision=profile.provision)
    _amounts(result, potential)
    if profile.provision is not None:
        result['configuracoes'].append(profile.provision.id)
    if 'saida_adversa' in data:
        adverse = by_quantity(replace(scenario, exit=Decimal(data['saida_adversa'])), data['quantidade'])
        risk = max(Decimal(0), -adverse.N)
        result['perda_adversa'] = format(risk, 'f')
        with localcontext(CONTEXT):
            result['retorno_risco_liquido'] = format(potential.N / risk, 'f') if risk else None
        result['premissas_utilizadas']['saida_adversa'] = data['saida_adversa']
    return result


def evidence(values, now):
    return Evidence(values['evidencia'], values['fonte'], datetime.fromisoformat(values['observado']),
                    now, values['versao'], values['criterio'], optional(values['validade'], datetime.fromisoformat),
                    Verification(values['verificacao']))


def margin(values, now):
    coverage = optional(values['cobertura'], json.loads)
    return MarginObservation(evidence(values, now), MarginBasis(values['base']), optional(values['margem']),
                             None if coverage is None else tuple(Coverage(key, Decimal(str(amount)))
                                                                 for key, amount in coverage.items()),
                             optional(values['seguranca coberta']))


def configure(app, action, values):
    now = app.clock()
    command = identifier()
    if action == 'Abrir sessão':
        zone = timezone(timedelta(minutes=int(values['fuso em minutos'])))
        config = SessionConfig(values['sessao financeira'], app.account, now.astimezone(zone).date(),
                               margin(values, now), optional(values['seguranca']), optional(values['meta']),
                               optional(values['risco diario']), optional(values['risco operacao']), zone)
        return app.open_session(command, config)
    if action == 'Margem':
        return app.observe(command, margin=margin(values, now))
    if action == 'Patrimônio':
        return app.observe(command, equity=MoneyObservation(evidence(values, now), optional(values['patrimonio'])))
    if action == 'Política gerencial':
        def tax_group(field):
            items = optional(values[field], json.loads)
            return None if items is None else tuple(TaxEvidence(row['id'], row['source'], Decimal(row['amount']))
                                                    for row in items)

        policy = TaxPolicy(values['politica'], values['versao'], app.account, date.fromisoformat(values['mes']),
                           optional(values['provisao']), tax_group('perdas'), tax_group('irrf'),
                           truth(values['cobertura completa']))
        return app.set_policy(command, policy, supersedes=optional(values['substitui'], str))
    cases = [PriceCase(Decimal(values[f'entrada {name}']), Decimal(values[f'saida {name}']))
             for name in ('ideal', 'conservador', 'adverso')]
    chosen_cost = None if app.active_tariff_profile() else costs(values)
    return app.publish_pricing(Pricing(
        app.account, values['ativo'], {'compra': 1, 'venda': -1}[values['lado']],
        evidence(values, now), instrument(values), chosen_cost, *cases, Decimal(values['margem por acao']),
        int(values['limite externo']), int(values['liquidez']), optional(values['provisao']),
    ))


def truth(value):
    if value not in {'sim', 'nao'}:
        raise ValueError('Informe sim ou nao.')
    return value == 'sim'


def settlement_charges(app, event_id, raw):
    items = optional(raw, json.loads)
    if items is None:
        return ()
    movement = app.movement_for(event_id)
    now = app.clock()
    stamp = replace(movement.stamp, discovered_at=now, reconciled_at=now, applied_at=now)
    return tuple(Charge(item['id'], item['economico'], movement.key, stamp,
                        movement.economic_id, None, Decimal(item['valor']), item.get('substitui'))
                 for item in items)


def movement_references(values):
    data = tuple(optional(values[key]) for key in ('referencia inicial', 'preco objetivo'))
    for value in data:
        if value is not None:
            _decimal(value, 'referência', positive=True)
    return data
