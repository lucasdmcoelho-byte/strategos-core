"""Interactive copy/paste proof with synthetic, process-local state."""

import argparse
from datetime import datetime, timezone
from itertools import count
import json

from collections.abc import Callable

from .calculation_transfer import synthetic_profile as synthetic_profile
from .communication import CommunicationError as CommunicationError, Session as Session


HELP = 'Commands: paste | export [ASSET|-] [PLAN|-] | calculation ID | now | help | quit'


def _paste(session: Session, now: Callable[[], str], read: Callable[[str], str], write: Callable[[str], object], *,
           environment: str = 'synthetic state',
           fact_prompt: str = 'Separately confirm this exclusively synthetic fact? [yes/N] ') -> None:
    write('Paste a JSON packet. End with a new line containing :end.')
    lines = []
    while (line := read('')) != ':end':
        lines.append(line)
    preview = session.preview(['\n'.join(lines)], now=now())
    item = preview.items[0]
    write(f'Preview: {item.status}')
    if item.code:
        write(f'{item.code} {item.path} {item.detail}')
        return
    write(json.dumps(item.message, ensure_ascii=False, indent=2))
    write('Expected effects: ' + (', '.join(item.effects) or 'no change'))
    if item.status == 'ALREADY_APPLIED':
        return
    if read(f'Authorize application in {environment}? [yes/N] ').strip().casefold() != 'yes':
        write('Application cancelled.')
        return
    confirmations: tuple[object, ...] = ()
    if item.status == 'CONFIRMATION_REQUIRED':
        answer = read(fact_prompt)
        if answer.strip().casefold() == 'yes':
            assert item.message is not None
            confirmations = (item.message['id'],)
    applied = session.apply(preview, authorized=True, confirmed_ids=confirmations, now=now())
    for result in applied.items:
        write(result.status if result.code is None else
              f'{result.status} {result.code} {result.path} {result.detail}')


def run(session: Session, *, now: Callable[[], str], read: Callable[[str], str] = input,
        write: Callable[[str], object] = print) -> None:
    write('Offline proof. Use synthetic data only. State lasts until quit.')
    write(HELP)
    identifiers = count(1)
    while True:
        try:
            words = read('strategos> ').split()
            if not words:
                continue
            action, *args = words
            if action == 'quit' and not args:
                return
            if action == 'paste' and not args:
                _paste(session, now, read, write)
            elif action == 'export' and len(args) <= 2:
                asset, plan = (args + ['-', '-'])[:2]
                state = session.export_state(
                    f'proof-export-{next(identifiers)}', now=now(), detailed=True,
                    asset=None if asset == '-' else asset, plan_id=None if plan == '-' else plan,
                )
                write(json.dumps(state, ensure_ascii=False))
            elif action == 'calculation' and len(args) == 1:
                message = session.export_calculation(args[0], f'proof-export-{next(identifiers)}', now=now())
                write(json.dumps(message, ensure_ascii=False))
            elif action == 'now' and not args:
                write(now())
            else:
                write(HELP)
        except CommunicationError as error:
            write(str(error))
        except (EOFError, KeyboardInterrupt):
            write('Proof ended.')
            return


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session', required=True, help='Synthetic session id to give the external agent.')
    parser.add_argument('--synthetic-calculator', action='store_true',
                        help='Explicitly enable the local F1 fixture.')
    args = parser.parse_args()
    profile = synthetic_profile() if args.synthetic_calculator else None
    try:
        session = Session(args.session, calculator=profile)
    except CommunicationError as error:
        parser.error(str(error))
    print(f'Session: {args.session}')
    run(session, now=lambda: datetime.now(timezone.utc).isoformat(timespec='seconds'))


if __name__ == '__main__':
    main()
