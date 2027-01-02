"""Presentation adapters for the local synthetic desktop."""
from __future__ import annotations

from collections.abc import Callable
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
from .treasury_integration import IntegratedTreasury, PriceCase as PriceCase, Pricing as Pricing
from .integration_types import OpeningPreview
from .json_types import as_object, as_text
from .tax_provision import TaxEvidence as TaxEvidence, TaxPolicy as TaxPolicy

FACTS = {'ORDER', 'FILL', 'CLOSE_PNL'}
MODES = ('quantity', 'objective', 'displacement', 'risk', 'capital')


def identifier() -> str:
    return uuid4().hex


def optional(value: str, parser: Callable[[str], object] = Decimal) -> object:
    return parser(value.strip()) if value.strip() else None


def decimal_text(text: str) -> str:
    text = text.strip()
    if ',' in text:
        if '.' in text or text.count(',') != 1:
            raise ValueError('Provide the value without thousands separators.')
        text = text.replace(',', '.')
    return text


def operational_zone(value: str) -> timezone | ZoneInfo | None:
    if value.startswith(('+', '-')):
        zone = datetime.fromisoformat('2000-01-01T00:00:00' + value).tzinfo
        assert isinstance(zone, timezone)
        return zone
    try:
        return ZoneInfo(value)
    except (KeyError, ValueError) as error:
        raise ValueError('Select an available timezone or provide the offset, such as -03:00.') from error


def actual_time(text: str, zone: timezone | ZoneInfo | None) -> datetime:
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


def human_evidence(values: dict[str, str], now: datetime, zone: timezone | ZoneInfo | None) -> Evidence:
    if not values['source'].strip() or not values['criterion'].strip() or not values['verification']:
        raise ValueError('Provide the source, criterion, and verification state.')
    return Evidence(identifier(), values['source'], actual_time(values['observed'], zone), now, '1',
                    values['criterion'], actual_time(values['valid_until'], zone) if values['valid_until'] else None,
                    Verification(values['verification']))


def human_margin(values: dict[str, str], proof: Evidence, coverage: tuple[Coverage, ...] | None = None, safety: Decimal | None = None) -> MarginObservation:
    return MarginObservation(proof, MarginBasis(values['base']), Decimal(decimal_text(values['margin'])),
                             coverage, safety)


def opening_request(app: IntegratedTreasury, values: dict[str, str], zone: timezone | ZoneInfo, margin_evidence: Evidence, equity_evidence: Evidence, coverage: tuple[Coverage, ...] | None = None, safety: Decimal | None = None) -> OpeningPreview:
    config = SessionConfig(
        identifier(), app.account, app.clock().astimezone(zone).date(),
        human_margin(values, margin_evidence, coverage, safety),
        Decimal(decimal_text(values['safety'])), Decimal(decimal_text(values['goal'])),
        Decimal(decimal_text(values['daily risk'])), Decimal(decimal_text(values['trade risk'])),
        zone,
    )
    equity = MoneyObservation(equity_evidence, Decimal(decimal_text(values['equity'])))
    return app.preview_opening(config, equity, tariff_profile=values.get('tariff profile') or None)


def originals(text: str) -> tuple[str, ...]:
    """Preserve individual JSON object bytes (as Python text) within pasted batches."""
    decoder = json.JSONDecoder()
    stripped = text.strip()
    if not stripped.startswith('['):
        return (text,)
    result: list[str] = []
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


def instrument(values: dict[str, str]) -> Config:
    return Config(values['instrument'], int(values['lot']), Decimal(values['tick']),
                  int(values['maximum']), Decimal(values['max price']))


def costs(values: dict[str, str]) -> Costs:
    return Costs(values['costs'], Decimal(values['fixed']), Decimal(values['rate']))


def pricing_fields(pricing: Pricing) -> dict[str, object]:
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


def free_calculation(mode: str, side: str, values: dict[str, str], *, tariff: Costs | None = None) -> dict[str, object]:
    rate = optional(values['provision'])
    assert rate is None or isinstance(rate, Decimal)
    trade_risk = optional(values['trade risk'])
    daily_risk = optional(values['daily risk'])
    exposure = optional(values['exposure'])
    margin_limit = optional(values['margin limit'], int)
    liquidity_limit = optional(values['liquidity limit'], int)
    assert trade_risk is None or isinstance(trade_risk, Decimal)
    assert daily_risk is None or isinstance(daily_risk, Decimal)
    assert exposure is None or isinstance(exposure, Decimal)
    assert margin_limit is None or isinstance(margin_limit, int)
    assert liquidity_limit is None or isinstance(liquidity_limit, int)
    profile = LocalProfile(values['instrument'], instrument(values), tariff or costs(values),
                           None if rate is None else ProjectedProvision(values['costs'], rate),
                           trade_risk, daily_risk, exposure, margin_limit, liquidity_limit)
    data: dict[str, object] = {'scenario_id': 'free', 'calculation_mode': mode}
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
    entry = Decimal(str(data['entry']))
    scenario = Scenario('free', profile.instrument, profile.costs, direction, entry, Decimal(str(data['exit'])))
    quantity = data['quantity']
    assert isinstance(quantity, int)
    potential = by_quantity(scenario, quantity, provision=profile.provision)
    _amounts(result, potential)
    if profile.provision is not None:
        configurations = result['configurations']
        assert isinstance(configurations, list)
        configurations.append(profile.provision.id)
    if 'adverse_exit' in data:
        adverse = by_quantity(replace(scenario, exit=Decimal(str(data['adverse_exit']))), quantity)
        risk = max(Decimal(0), -adverse.N)
        result['adverse_loss'] = format(risk, 'f')
        with localcontext(CONTEXT):
            result['net_risk_return'] = format(potential.N / risk, 'f') if risk else None
        premises = result['premises_used']
        assert isinstance(premises, dict)
        premises['adverse_exit'] = data['adverse_exit']
    return result


def evidence(values: dict[str, str], now: datetime) -> Evidence:
    valid_until = optional(values['valid_until'], datetime.fromisoformat)
    assert valid_until is None or isinstance(valid_until, datetime)
    return Evidence(values['evidence'], values['source'], datetime.fromisoformat(values['observed']),
                    now, values['version'], values['criterion'], valid_until,
                    Verification(values['verification']))


def margin(values: dict[str, str], now: datetime) -> MarginObservation:
    coverage = optional(values['coverage'], json.loads)
    amount = optional(values['margin'])
    safety = optional(values['safety covered'])
    assert amount is None or isinstance(amount, Decimal)
    assert safety is None or isinstance(safety, Decimal)
    assert coverage is None or isinstance(coverage, dict)
    return MarginObservation(evidence(values, now), MarginBasis(values['base']), amount,
                             None if coverage is None else tuple(Coverage(key, Decimal(str(item)))
                                                                 for key, item in coverage.items()),
                             safety)


def configure(app: IntegratedTreasury, action: str, values: dict[str, str]) -> object:
    now = app.clock()
    command = identifier()
    if action == 'Open session':
        zone = timezone(timedelta(minutes=int(values['timezone minutes'])))
        config = SessionConfig(values['financial session'], app.account, now.astimezone(zone).date(),
                               margin(values, now), _money_or_none(values['safety']), _money_or_none(values['goal']),
                               _money_or_none(values['daily risk']), _money_or_none(values['trade risk']), zone)
        return app.open_session(command, config)
    if action == 'Margin':
        return app.observe(command, margin=margin(values, now))
    if action == 'Equity':
        return app.observe(command, equity=MoneyObservation(evidence(values, now), _money_or_none(values['equity'])))
    if action == 'Managerial policy':
        def tax_group(field: str) -> tuple[TaxEvidence, ...] | None:
            items = optional(values[field], json.loads)
            if items is None:
                return None
            assert isinstance(items, list)
            return tuple(
                TaxEvidence(as_text(as_object(row)['id']), as_text(as_object(row)['source']),
                            Decimal(as_text(as_object(row)['amount'])))
                for row in items
            )

        policy = TaxPolicy(values['policy'], values['version'], app.account, date.fromisoformat(values['month']),
                           _money_or_none(values['provision']), tax_group('losses'), tax_group('irrf'),
                           truth(values['coverage complete']))
        supersedes = optional(values['supersedes'], str)
        assert supersedes is None or isinstance(supersedes, str)
        return app.set_policy(command, policy, supersedes=supersedes)
    cases = [PriceCase(Decimal(values[f'entry {name}']), Decimal(values[f'exit {name}']))
             for name in ('ideal', 'conservative', 'adverse')]
    chosen_cost = None if app.active_tariff_profile() else costs(values)
    return app.publish_pricing(Pricing(
        app.account, values['asset'], {'buy': 1, 'sell': -1}[values['side']],
        evidence(values, now), instrument(values), chosen_cost, cases[0], cases[1], cases[2], Decimal(values['margin per share']),
        int(values['external limit']), int(values['liquidity']), _money_or_none(values['provision']),
    ))


def _money_or_none(value: str) -> Decimal | None:
    parsed = optional(value)
    assert parsed is None or isinstance(parsed, Decimal)
    return parsed


def truth(value: str) -> bool:
    if value not in {'yes', 'no'}:
        raise ValueError('Provide yes or no.')
    return value == 'yes'


def settlement_charges(app: IntegratedTreasury, event_id: str, raw: str) -> tuple[Charge, ...]:
    items = optional(raw, json.loads)
    if items is None:
        return ()
    assert isinstance(items, list)
    movement = app.movement_for(event_id)
    now = app.clock()
    stamp = replace(movement.stamp, discovered_at=now, reconciled_at=now, applied_at=now)
    charges: list[Charge] = []
    for raw_item in items:
        item = as_object(raw_item)
        supersedes = item.get('supersedes')
        assert supersedes is None or isinstance(supersedes, str)
        charges.append(Charge(as_text(item['id']), as_text(item['economic']), movement.key, stamp,
                              movement.economic_id, None, Decimal(as_text(item['value'])), supersedes))
    return tuple(charges)


def movement_references(values: dict[str, str]) -> tuple[Decimal | None, Decimal | None]:
    initial = _money_or_none(values['initial reference'])
    target = _money_or_none(values['target price'])
    for value in (initial, target):
        if value is not None:
            _decimal(value, 'reference', positive=True)
    return initial, target
