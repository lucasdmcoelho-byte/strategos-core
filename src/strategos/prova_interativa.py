"""Interactive copy/paste proof with synthetic, process-local state."""

import argparse
from datetime import datetime, timezone
from itertools import count
import json

from .calculation_transfer import synthetic_profile
from .communication import CommunicationError, Session


HELP = 'Comandos: colar | exportar [ATIVO|-] [PLANO|-] | calculo ID | agora | ajuda | sair'


def _paste(session, now, read, write, *, environment='estado sintético',
           fact_prompt='Confirmar separadamente este fato exclusivamente sintético? [sim/N] '):
    write('Cole um pacote JSON. Termine em uma nova linha com :fim.')
    lines = []
    while (line := read('')) != ':fim':
        lines.append(line)
    preview = session.preview(['\n'.join(lines)], now=now())
    item = preview.items[0]
    write(f'Prévia: {item.status}')
    if item.code:
        write(f'{item.code} {item.path} {item.detail}')
        return
    write(json.dumps(item.message, ensure_ascii=False, indent=2))
    write('Efeitos previstos: ' + (', '.join(item.effects) or 'nenhuma alteração'))
    if item.status == 'JA_APLICADO':
        return
    if read(f'Autorizar aplicação no {environment}? [sim/N] ').strip().casefold() != 'sim':
        write('Aplicação cancelada.')
        return
    confirmations = ()
    if item.status == 'EXIGE_CONFIRMACAO':
        answer = read(fact_prompt)
        if answer.strip().casefold() == 'sim':
            confirmations = (item.message['id'],)
    applied = session.apply(preview, authorized=True, confirmed_ids=confirmations, now=now())
    for result in applied.items:
        write(result.status if result.code is None else
              f'{result.status} {result.code} {result.path} {result.detail}')


def run(session, *, now, read=input, write=print):
    write('Prova offline. Use somente dados sintéticos. O estado dura até sair.')
    write(HELP)
    identifiers = count(1)
    while True:
        try:
            words = read('strategos> ').split()
            if not words:
                continue
            action, *args = words
            if action == 'sair' and not args:
                return
            if action == 'colar' and not args:
                _paste(session, now, read, write)
            elif action == 'exportar' and len(args) <= 2:
                ativo, plano = (args + ['-', '-'])[:2]
                state = session.export_state(
                    f'prova-exportacao-{next(identifiers)}', now=now(), detalhado=True,
                    ativo=None if ativo == '-' else ativo, plano_id=None if plano == '-' else plano,
                )
                write(json.dumps(state, ensure_ascii=False))
            elif action == 'calculo' and len(args) == 1:
                message = session.export_calculation(args[0], f'prova-exportacao-{next(identifiers)}', now=now())
                write(json.dumps(message, ensure_ascii=False))
            elif action == 'agora' and not args:
                write(now())
            else:
                write(HELP)
        except CommunicationError as error:
            write(str(error))
        except (EOFError, KeyboardInterrupt):
            write('Prova encerrada.')
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sessao', required=True, help='ID da sessão sintética a informar ao agente externo.')
    parser.add_argument('--calculadora-sintetica', action='store_true',
                        help='Habilita explicitamente a fixture F1 local.')
    args = parser.parse_args()
    profile = synthetic_profile() if args.calculadora_sintetica else None
    try:
        session = Session(args.sessao, calculator=profile)
    except CommunicationError as error:
        parser.error(str(error))
    print(f'Sessão: {args.sessao}')
    run(session, now=lambda: datetime.now(timezone.utc).isoformat(timespec='seconds'))


if __name__ == '__main__':
    main()
