"""Presentation adapters for the local synthetic desktop."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from dataclasses import replace
from decimal import Decimal, localcontext
import json
from uuid import uuid4

from . import CONTEXT, Config, Costs, ProjectedProvision, Scenario, _decimal, by_quantity
from .geometry_protocol import geometry as geometry
from .reconciliation import Charge as Charge
from .calculation_transfer import LocalProfile as LocalProfile, _amounts as _amounts, calculate as calculate
from .treasury import Coverage as Coverage, Evidence as Evidence, MarginBasis as MarginBasis, MarginObservation as MarginObservation, MoneyObservation as MoneyObservation, SessionConfig as SessionConfig, Verification as Verification
from .treasury_integration import PriceCase as PriceCase, Pricing as Pricing
from .tax_provision import TaxEvidence as TaxEvidence, TaxPolicy as TaxPolicy

FACTS = {'ORDER', 'FILL', 'CLOSE_PNL'}
MODES = ('quantity', 'objective', 'displacement', 'risk', 'capital')


def identifier():
    return uuid4().hex


def optional(value, parser=Decimal):
    return parser(value.strip()) if value.strip() else None


def decimal_text(text):
    text = text.strip()
    if ',' in text:
        if '.' in text or text.count(',') != 1:
            raise ValueError('Provide the value without thousands separators.')
        text = text.replace(',', '.')
    return text


def operational_zone(value):
    if value.startswith(('+', '-')):
        return datetime.fromisoformat('2000-01-01T00:00:00' + value).tzinfo
    try:
        return ZoneInfo(value)
    except (KeyError, ValueError) as error:
        raise ValueError('Select an available timezone or provide the offset, such as -03:00.') from error


def actual_time(text, zone):
    try:
        timestamp = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError('Provide the effective date and time as YYYY-MM-DD HH:MM.') from error
    if timestamp.tzinfo is None:
        if zone is None or len(text.strip()) <= 10:
            raise ValueError('Provide the full time and configure the operational timezone.')
        local = timestamp.replace(tzinfo=zone)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise ValueError('Ambiguous local time. Provide the explicit offset at the end of the hour.')
        return local
    return timestamp


def human_evidence(values, now, zone):
    if not values['source'].strip() or not values['criterion'].strip() or not values['verification']:
        raise ValueError('Provide the source, criterion, and verification state.')
    return Evidence(identifier(), values['source'], actual_time(values['observed'], zone), now, '1',
                    values['criterion'], actual_time(values['valid_until'], zone) if values['valid_until'] else None,
                    Verification(values['verification']))


def human_margin(values, proof, coverage=None, safety=None):
    return MarginObservation(proof, MarginBasis(values['base']), Decimal(decimal_text(values['margin'])),
                             coverage, safety)


def opening_request(app, values, zone, margin_evidence, equity_evidence, coverage=None, safety=None):
    config = SessionConfig(
        identifier(), app.account, app.clock().astimezone(zone).date(),
        human_margin(values, margin_evidence, coverage, safety),
        *(Decimal(decimal_text(values[key])) for key in ('safety', 'goal', 'daily risk', 'trade risk')),
        zone,
    )
    equity = MoneyObservation(equity_evidence, Decimal(decimal_text(values['equity'])))
    return app.preview_opening(config, equity, tariff_profile=values.get('tariff profile') or None)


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
                raise ValueError('There is text after the JSON batch.')
            return tuple(result)
        _, end = decoder.raw_decode(text, cursor)
        result.append(text[cursor:end])
        cursor = end + len(text[end:]) - len(text[end:].lstrip())
        if text[cursor:cursor + 1] == ']':
            continue
        if text[cursor:cursor + 1] != ',' or text[cursor + 1:].lstrip().startswith(']'):
            raise ValueError('Invalid separator in the JSON batch.')
        cursor += 1


def instrument(values):
    return Config(values['instrument'], int(values['lot']), Decimal(values['tick']),
                  int(values['maximum']), Decimal(values['max price']))


def costs(values):
    return Costs(values['costs'], Decimal(values['fixed']), Decimal(values['rate']))


def pricing_fields(pricing):
    spec, cost = pricing.instrument, pricing.costs
    fields = dict(zip(('instrument', 'lot', 'tick', 'maximum', 'max price'),
                      (spec.id, spec.lot, spec.tick, spec.max_quantity, spec.max_price)))
    fields.update(provision=pricing.provision_rate)
    if cost is not None:
        fields.update(costs=cost.id, fixed=cost.fixed, rate=cost.bilateral_rate)
    for name in ('ideal', 'conservative', 'adverse'):
        case = getattr(pricing, {'conservative': 'conservative', 'adverse': 'adverse'}.get(name, name))
        fields.update({f'entry {name}': case.entry, f'exit {name}': case.exit})
    fields.update({'margin per share': pricing.margin_per_share, 'external limit': pricing.external_quantity,
                   'liquidity': pricing.liquidity})
    return fields


def free_calculation(mode, side, values, *, tariff=None):
    rate = optional(values['provision'])
    profile = LocalProfile(values['instrument'], instrument(values), tariff or costs(values),
                           None if rate is None else ProjectedProvision(values['costs'], rate),
                           optional(values['trade risk']), optional(values['daily risk']),
                           optional(values['exposure']), optional(values['margin limit'], int),
                           optional(values['liquidity limit'], int))
    data = {'scenario_id': 'free', 'calculation_mode': mode}
    for name in ('entry', 'exit', 'adverse_exit', 'objective'):
        if values[name].strip():
            data[name] = values[name].strip()
    for name in ('quantity', 'selected'):
        if values[name].strip():
            data[name] = int(values[name])
    result = calculate(profile, {'side': side}, data)
    if result['status'] != 'CALCULATED' or mode != 'quantity':
        return result
    direction = {'buy': 1, 'sell': -1}[side]
    entry = Decimal(data['entry'])
    scenario = Scenario('free', profile.instrument, profile.costs, direction, entry, Decimal(data['exit']))
    potential = by_quantity(scenario, data['quantity'], provision=profile.provision)
    _amounts(result, potential)
    if profile.provision is not None:
        result['configurations'].append(profile.provision.id)
    if 'adverse_exit' in data:
        adverse = by_quantity(replace(scenario, exit=Decimal(data['adverse_exit'])), data['quantity'])
        risk = max(Decimal(0), -adverse.N)
        result['adverse_loss'] = format(risk, 'f')
        with localcontext(CONTEXT):
            result['net_risk_return'] = format(potential.N / risk, 'f') if risk else None
        result['premises_used']['adverse_exit'] = data['adverse_exit']
    return result


def evidence(values, now):
    return Evidence(values['evidence'], values['source'], datetime.fromisoformat(values['observed']),
                    now, values['version'], values['criterion'], optional(values['valid_until'], datetime.fromisoformat),
                    Verification(values['verification']))


def margin(values, now):
    coverage = optional(values['coverage'], json.loads)
    return MarginObservation(evidence(values, now), MarginBasis(values['base']), optional(values['margin']),
                             None if coverage is None else tuple(Coverage(key, Decimal(str(amount)))
                                                                 for key, amount in coverage.items()),
                             optional(values['safety covered']))


def configure(app, action, values):
    now = app.clock()
    command = identifier()
    if action == 'Open session':
        zone = timezone(timedelta(minutes=int(values['timezone minutes'])))
        config = SessionConfig(values['financial session'], app.account, now.astimezone(zone).date(),
                               margin(values, now), optional(values['safety']), optional(values['goal']),
                               optional(values['daily risk']), optional(values['trade risk']), zone)
        return app.open_session(command, config)
    if action == 'Margin':
        return app.observe(command, margin=margin(values, now))
    if action == 'Equity':
        return app.observe(command, equity=MoneyObservation(evidence(values, now), optional(values['equity'])))
    if action == 'Managerial policy':
        def tax_group(field):
            items = optional(values[field], json.loads)
            return None if items is None else tuple(TaxEvidence(row['id'], row['source'], Decimal(row['amount']))
                                                    for row in items)

        policy = TaxPolicy(values['policy'], values['version'], app.account, date.fromisoformat(values['month']),
                           optional(values['provision']), tax_group('losses'), tax_group('irrf'),
                           truth(values['coverage complete']))
        return app.set_policy(command, policy, supersedes=optional(values['supersedes'], str))
    cases = [PriceCase(Decimal(values[f'entry {name}']), Decimal(values[f'exit {name}']))
             for name in ('ideal', 'conservative', 'adverse')]
    chosen_cost = None if app.active_tariff_profile() else costs(values)
    return app.publish_pricing(Pricing(
        app.account, values['asset'], {'buy': 1, 'sell': -1}[values['side']],
        evidence(values, now), instrument(values), chosen_cost, *cases, Decimal(values['margin per share']),
        int(values['external limit']), int(values['liquidity']), optional(values['provision']),
    ))


def truth(value):
    if value not in {'yes', 'no'}:
        raise ValueError('Provide yes or no.')
    return value == 'yes'


def settlement_charges(app, event_id, raw):
    items = optional(raw, json.loads)
    if items is None:
        return ()
    movement = app.movement_for(event_id)
    now = app.clock()
    stamp = replace(movement.stamp, discovered_at=now, reconciled_at=now, applied_at=now)
    return tuple(Charge(item['id'], item['economic'], movement.key, stamp,
                        movement.economic_id, None, Decimal(item['value']), item.get('supersedes'))
                 for item in items)


def movement_references(values):
    data = tuple(optional(values[key]) for key in ('initial reference', 'target price'))
    for value in data:
        if value is not None:
            _decimal(value, 'reference', positive=True)
    return data
