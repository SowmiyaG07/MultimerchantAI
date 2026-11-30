import os

import pyodbc
from dotenv import load_dotenv

from sqlalchemy import create_engine, event

from sqlalchemy.orm import sessionmaker,declarative_base

from sqlalchemy.engine import URL
from sqlalchemy import text

from app.utilities.log import Applogger


load_dotenv()

logger = Applogger.get_loggerdata(__name__)

server = os.getenv("DB_SERVER")
database = os.getenv("DB_NAME")
username = os.getenv("DB_USER")
password = os.getenv("DB_PASSWORD")


# Driver 17 first (what the production server has), then 18.
ODBC_DRIVER = (os.getenv("DB_DRIVER") or "ODBC Driver 17 for SQL Server").strip()


def _check_driver_installed(name: str, installed: list[str]) -> str:
    """
    Stop startup with a clear message when the driver is missing, instead
    of every login failing later with IM002 "Data source name not found".
    """
    if name not in installed:
        raise RuntimeError(
            f"'{name}' is not installed. Install it from Microsoft (x64), "
            "or set DB_DRIVER in .env. Installed SQL Server drivers: "
            f"{[d for d in installed if 'SQL Server' in d]}"
        )
    return name


driver = _check_driver_installed(ODBC_DRIVER, pyodbc.drivers())
logger.info("database_driver driver=%r", driver)





def _tcp_server(value: str | None) -> str | None:
    """
    Force TCP ("tcp:" prefix). Without it, when TCP fails the ODBC
    driver also tries Named Pipes, which cannot work over the internet
    (RDS): a failed login took 36 s instead of the 10 s login timeout.
    A value that already names a protocol, an instance (host\\name) or
    a port (host,1433) is kept as it is.
    """
    if not value:
        return value
    text = value.strip()
    if ":" in text or "\\" in text or "," in text:
        return text
    return f"tcp:{text}"


def _positive_int(name: str, default: int) -> int:
    """Read a whole number > 0 from the environment; stop startup if invalid."""
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be a whole number, got {raw!r}") from None
    if value <= 0:
        raise ValueError(f"{name} must be greater than 0, got {value}")
    return value


# Without these, a slow SQL Server or a locked table keeps a request
# (and a pool connection) waiting with no limit.
# - Login: how long connecting to SQL Server may take.
DB_LOGIN_TIMEOUT_SECONDS = _positive_int("DB_LOGIN_TIMEOUT_SECONDS", 10)
# - Query: how long one statement may run; then pyodbc cancels it and
#   raises OperationalError (HYT00 "Query timeout expired").
DB_QUERY_TIMEOUT_SECONDS = _positive_int("DB_QUERY_TIMEOUT_SECONDS", 30)
# - Lock: how long SQL Server waits for a locked row/table before
#   returning error 1222 instead of waiting forever.
DB_LOCK_TIMEOUT_MS = _positive_int("DB_LOCK_TIMEOUT_MS", 5000)

connection_url = URL.create(
    "mssql+pyodbc",
    username=username,
    password=password,
    host=_tcp_server(server),
    database=database,
    query={
        "driver": driver,
        # Always encrypt: ODBC Driver 18 does by default, but Driver 17
        # (the default above) would send the login and all data to RDS
        # unencrypted.
        "Encrypt": "yes",
        "TrustServerCertificate": "yes",
    },
)

engine = create_engine(
    connection_url,
    pool_size=5,
    max_overflow = 10,
    pool_timeout = 30,
    pool_recycle = 1800,
    pool_pre_ping = True,
    # Keeps customer ids and GPS values out of error messages.
    hide_parameters = True,
    # Passed to pyodbc.connect(timeout=...): the login timeout.
    connect_args = {"timeout": DB_LOGIN_TIMEOUT_SECONDS},
)


@event.listens_for(engine, "connect")
def set_connection_timeouts(dbapi_connection, connection_record):
    """
    Runs once for every NEW pyodbc connection the pool opens. The pool
    then reuses that same connection object, which keeps both settings:
    - connection.timeout is a pyodbc attribute of the connection;
    - SET LOCK_TIMEOUT lasts for the SQL Server session, and the pool
      only rolls back on return (it does not reset the session).
    A connection replaced after pool_recycle or a failed pre-ping is a
    new connection, so this runs for it again.
    """
    dbapi_connection.timeout = DB_QUERY_TIMEOUT_SECONDS
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(f"SET LOCK_TIMEOUT {DB_LOCK_TIMEOUT_MS}")
    finally:
        cursor.close()


@event.listens_for(engine, "handle_error")
def log_database_error(context):
    """Log every database error from every tool and service."""
    statement = " ".join((context.statement or "").split())

    logger.error(
        "database_error type=%s error=%s statement=%s",
        type(context.original_exception).__name__,
        context.original_exception,
        statement[:300],
    )


sessionlocalcreate = sessionmaker(
    bind= engine,autocommit = False,autoflush= False
)

basedata = declarative_base()

def get_connection():
    db = sessionlocalcreate()
    
    try:
        yield db
        
    finally:
        db.close()
    

