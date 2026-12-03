from contextlib import nullcontext
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from .desk import Desk, principal
from .domain import COMMAND, TITLE
from .http_api import server
from .primitives import Problem, decode, record
from .domain import replay, sample_document


def parser():
    operations = [('import',Desk.stage),('publish',Desk.release),('rollback',Desk.restore),('signal',Desk.update),
                  (COMMAND,Desk.lookup),('batch-invite',Desk.batch_invite)]
    tools = argparse.ArgumentParser(description=TITLE)
    tools.add_argument('--db',default=os.environ.get('DESK_DB') or 'state/catalog.sqlite3')
    items = tools.add_subparsers(dest='activity',required=True)
    for description,facade in operations:
        tool = items.add_parser(description)
        tool.add_argument('--input',type=Path,default=Path('-'))
        tool.set_defaults(facade=facade)
        if facade in (Desk.lookup, Desk.batch_invite):
            default_role = 'reader' if facade is Desk.lookup else 'operator'
            tool.add_argument('--role',choices=['reader','reviewer','operator'],default=default_role)
    for label in ('demo','bootstrap','status'):
        items.add_parser(label)
    api = items.add_parser('serve')
    api.add_argument('--bind',default='127.0.0.1')
    api.add_argument('--port',default=8000,type=int)
    return tools


def perform(command):
    method = getattr(command,'facade',None)
    if command.activity == 'demo':
        with TemporaryDirectory(prefix='offline-session-') as directory:
            return replay(Desk(Path(directory)/'timeline.sqlite3'))
    ledger = Desk(command.db)
    if method:
        with command.input.open('rb') if command.input != Path('-') else nullcontext(sys.stdin.buffer) as stream:
            payload = record(decode(stream.read()),'input')
        demographic = [principal(command.role)] if method in (Desk.lookup, Desk.batch_invite) else []
        return method(ledger,payload,*demographic)
    if command.activity == 'status':
        return ledger.inspect()
    if command.activity == 'bootstrap':
        return ledger.bootstrap(sample_document())
    return server(ledger,command.bind,command.port)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = perform(args)
    except Problem as error:
        print(json.dumps(error.response(),ensure_ascii=False),file=sys.stderr)
        return 2
    except OSError as error:
        print(json.dumps({'error':'LOCAL_IO_ERROR','detail':str(error)},ensure_ascii=False),file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    if result is not None:
        print(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
