from .stall_openings import service as intake
from .market_sessions import service as versions
from .vendor_profile import service as language
from .stall_neighborhood import service as finder
from .mutual_offer import service as review
from .host_acceptance import service as signals
from .standby_invite import service as results
from .batch_invite import service as batch_invite_service
from .domain import MARKET, FIELD_RULES
from .primitives import Principal, Problem, RequestFrame, integer, key, moment, record, vector
from .store import Store


def publish(conn, message):
    batch = message.get('batch')
    aliases = message.get('aliases')
    if batch is None:
        if 'aliases' not in message:
            raise Problem('RELEASE_HAS_NO_SOURCE')
        source = 'dictionary'
        payload = dict(rows=())
    else:
        source = key(batch,'batch')
        payload = intake.get(conn,source)
    return versions.release(conn,message.get('expected'),payload['rows'],aliases,source,moment(message.get('at')))


def calculate(conn, catalog, owner, message):
    identity = f'{owner.market}:{owner.role}:{owner.name}'
    frame = RequestFrame.read(record(message,'query'),owner)
    if frame.follows and owner.name == 'anonymous':
        raise Problem('CONVERSATION_REQUIRES_IDENTITY',status=401)
    incoming = results.previous(conn,identity,frame.follows)
    replayed, payload_stamp = results.guard(conn,identity,frame.request,message)
    market_status = signals.snapshot(conn,catalog,frame.at)
    rewritten = language.prepare(frame,catalog,incoming)
    eligible = finder.retrieve(rewritten,catalog,frame,market_status)
    choices = review.decide(eligible,market_status,frame,rewritten)
    return results.issue(conn,replayed,identity,payload_stamp,frame,rewritten,eligible,choices)


class Desk:
    def __init__(self, db):
        self.store = Store(db)

    def write(self, operation):
        with self.store.transaction(write=True) as conn:
            packet = operation(conn)
        return packet

    def stage(self, message):
        return self.write(lambda tx:intake.register(tx,message,FIELD_RULES,MARKET))

    def release(self, message):
        return self.write(lambda tx:publish(tx,message))

    def restore(self, message):
        old = message.get('target')
        expected = message.get('expected')
        now = moment(message.get('at'))
        return self.write(lambda tx:versions.restore(tx,expected,old,now))

    def update(self, message):
        return self.write(lambda tx:signals.write(tx,message,versions.head(tx)))

    def lookup(self, message, reader):
        return self.write(lambda tx:calculate(tx,versions.head(tx),reader,message))

    def lookup_many(self, message, reader):
        queries = vector(message.get('queries', message.get('orders')),'queries',24)
        if _wants_allocation(message, queries):
            def allocate(conn):
                reading = versions.head(conn)
                run = batch_invite_service.run_batch(conn, reading, reader, message, queries)
                return run.lookup_payload()
            return self.write(allocate)
        def batch(conn):
            reading = versions.head(conn)
            values = [calculate(conn,reading,reader,result) for result in queries]
            return dict(decisions=values, edition=reading.number)
        return self.write(batch)

    def batch_invite(self, message, reader):
        """批量候补出邀约：接受 ``{"queries":[...]}`` 或 ``{"orders":[...]}``。

        与 ``lookup_many`` 的分配模式共用同一编排；错单按条退回，整批共用
        事务开头读取的同一个发布版号。
        """
        queries = vector(message.get('queries', message.get('orders')), 'queries', 24)
        def batch(conn):
            reading = versions.head(conn)
            run = batch_invite_service.run_batch(conn, reading, reader, message, queries)
            return run.work_payload()
        return self.write(batch)

    invite_batch = batch_invite

    def bootstrap(self, plan):
        with self.store.transaction(write=True) as con:
            latest = versions.head(con)
            if latest.number:
                raise Problem('BOOTSTRAP_REQUIRES_EMPTY_DESK',status=409)
            accepted = intake.register(con,plan['feed'],FIELD_RULES,MARKET)
            edition = versions.release(con,0,intake.get(con,accepted['batch'])['rows'],plan['aliases'],accepted['batch'],plan['at'])
            current = versions.head(con)
            applied = [signals.write(con,event,current) for event in plan['before']]
            return {'import':accepted,'release':edition,'signals':applied}

    def inspect(self):
        with self.store.transaction() as sql:
            active = versions.head(sql)
            changes = versions.history(sql,40)
            receipts = results.reconcile(sql)
        return dict(history=changes,edition=active.number,stamp=active.stamp,traffic=receipts,
                    current_records=len(active.rows),dictionary_entries=len(active.aliases),remembered_withdrawals=len(active.tombstones))

    def health(self):
        return self.store.healthy()


def principal(role, identity=None):
    return Principal(identity or 'local-console',role,MARKET)


_ALLOCATION_FLAGS = ('allocate', 'allocation', 'plan_invites', 'with_plan')
_REGISTRATION_FIELDS = ('registered_at', 'registered_at_epoch', 'reg_at', 'seq',
                         'sequence', 'registration_seq', 'vendor', 'tier', 'scale')


def _wants_allocation(message, queries):
    if any(bool(message.get(flag)) for flag in _ALLOCATION_FLAGS):
        return True
    if message.get('mode') == 'allocate' or message.get('orders') is not None:
        return True
    return any(isinstance(item, dict) and any(item.get(field) is not None
                                               for field in _REGISTRATION_FIELDS)
               for item in queries)
