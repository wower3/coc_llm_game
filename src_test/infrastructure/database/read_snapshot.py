"""One immutable committed view, separate from the write authorization protocol."""
import re
from src_test.domain.game.storage import TransactionStateError
from .unit_of_work import MySQLUnitOfWork
from .namespace import RuntimeNamespace


def begin_snapshot(connection):
    # SET TRANSACTION affects this transaction only, never the pooled session default.
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')


def snapshot_statement(statement):
    value=statement.strip()
    if not re.match(r'^SELECT\s',value,re.IGNORECASE):
        raise TransactionStateError('snapshot repositories cannot write')
    # Repository statements are static, parameterized SELECTs. Read snapshots
    # authorize and project at one committed point rather than acquiring row locks.
    return re.sub(r'\s+(?:FOR\s+(?:UPDATE|SHARE)|LOCK\s+IN\s+SHARE\s+MODE)\s*$',
                  '', value, flags=re.IGNORECASE)


class SnapshotCursor:
    def __init__(self,cursor):
        self.cursor=cursor

    def __enter__(self):
        self.cursor.__enter__()
        return self

    def __exit__(self,*args):
        return self.cursor.__exit__(*args)

    def execute(self,statement,*args,**kwargs):
        return self.cursor.execute(snapshot_statement(statement),*args,**kwargs)

    def __getattr__(self,name):
        if name not in ('fetchone','fetchall','fetchmany','rowcount','description','close'):
            raise AttributeError(name)
        return getattr(self.cursor,name)


class SnapshotConnection:
    def __init__(self,connection):
        self.connection=connection

    def begin(self):
        begin_snapshot(self.connection)

    def cursor(self,*args,**kwargs):
        return SnapshotCursor(self.connection.cursor(*args,**kwargs))

    def autocommit(self,value):
        return self.connection.autocommit(value)

    def commit(self):
        return self.connection.commit()

    def rollback(self):
        return self.connection.rollback()

    def close(self):
        return self.connection.close()


class MySQLReadUnitOfWork(MySQLUnitOfWork):
    """Repositories share one committed authorization/data view and cannot write.

    This capability is only for pure projections. A later mutation must acquire
    a separate ordinary UoW and repeat current authorization under write locks.
    """
    def __init__(self,connection_factory,*,namespace=RuntimeNamespace()):
        super().__init__(lambda:SnapshotConnection(connection_factory()),namespace=namespace)
