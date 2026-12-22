ERROR:  syntax error at or near "/"
LINE 1: CREATE DATABASE /tmp/7l5f-int2.log OWNER pablo
                        ^
psql: error: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
Traceback (most recent call last):
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 149, in __init__
    self._dbapi_connection = engine.raw_connection()
                             ~~~~~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 3335, in raw_connection
    return self.pool.connect()
           ~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 463, in connect
    return _ConnectionFairy._checkout(self)
           ~~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 1341, in _checkout
    fairy = _ConnectionRecord.checkout(pool)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 727, in checkout
    rec = pool._do_get()
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py", line 307, in _do_get
    return self._create_connection()
           ~~~~~~~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 404, in _create_connection
    return _ConnectionRecord(self)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 689, in __init__
    self.__connect()
    ~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 936, in __connect
    with util.safe_reraise():
         ~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py", line 122, in __exit__
    raise exc_value.with_traceback(exc_tb)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 932, in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ~~~~~~~~~~~~~~~~~~~~^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py", line 667, in connect
    return dialect.connect(*cargs_tup, **cparams)
           ~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py", line 642, in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py", line 122, in connect
    conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist


The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<frozen runpy>", line 203, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/alembic/__main__.py", line 4, in <module>
    main(prog="alembic")
    ~~~~^^^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/alembic/config.py", line 1039, in main
    CommandLine(prog=prog).main(argv=argv)
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/alembic/config.py", line 1029, in main
    self.run_cmd(cfg, options)
    ~~~~~~~~~~~~^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/alembic/config.py", line 963, in run_cmd
    fn(
    ~~^
        config,
        ^^^^^^^
        *[getattr(options, k, None) for k in positional],
        ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
        **{k: getattr(options, k, None) for k in kwarg},
        ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
    )
    ^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/alembic/command.py", line 487, in upgrade
    script.run_env()
    ~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/alembic/script/base.py", line 550, in run_env
    util.load_python_file(self.dir, "env.py")
    ~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py", line 114, in load_python_file
    module = load_module_py(module_id, path)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py", line 132, in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^
  File "<frozen importlib._bootstrap_external>", line 759, in exec_module
  File "<frozen importlib._bootstrap>", line 491, in _call_with_frames_removed
  File "/home/seat/work/pablo-wt-7l5f/backend/alembic_platform/env.py", line 176, in <module>
    run_migrations_online()
    ~~~~~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/pablo-wt-7l5f/backend/alembic_platform/env.py", line 157, in run_migrations_online
    with connectable.begin() as connection:
         ~~~~~~~~~~~~~~~~~^^
  File "/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py", line 141, in __enter__
    return next(self.gen)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 3275, in begin
    with self.connect() as conn:
         ~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 3311, in connect
    return self._connection_cls(self)
           ~~~~~~~~~~~~~~~~~~~~^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 151, in __init__
    Connection._handle_dbapi_exception_noconnection(
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~^
        err, dialect, engine
        ^^^^^^^^^^^^^^^^^^^^
    )
    ^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 2466, in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 149, in __init__
    self._dbapi_connection = engine.raw_connection()
                             ~~~~~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 3335, in raw_connection
    return self.pool.connect()
           ~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 463, in connect
    return _ConnectionFairy._checkout(self)
           ~~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 1341, in _checkout
    fairy = _ConnectionRecord.checkout(pool)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 727, in checkout
    rec = pool._do_get()
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py", line 307, in _do_get
    return self._create_connection()
           ~~~~~~~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 404, in _create_connection
    return _ConnectionRecord(self)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 689, in __init__
    self.__connect()
    ~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 936, in __connect
    with util.safe_reraise():
         ~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py", line 122, in __exit__
    raise exc_value.with_traceback(exc_tb)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 932, in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ~~~~~~~~~~~~~~~~~~~~^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py", line 667, in connect
    return dialect.connect(*cargs_tup, **cparams)
           ~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py", line 642, in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py", line 122, in connect
    conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

(Background on this error at: https://sqlalche.me/e/20/e3q8)
Traceback (most recent call last):
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 149, in __init__
    self._dbapi_connection = engine.raw_connection()
                             ~~~~~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 3335, in raw_connection
    return self.pool.connect()
           ~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/pablo-wt-7l5f/backend/app/db/pool_stats.py", line 105, in connect
    conn = super().connect()
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 463, in connect
    return _ConnectionFairy._checkout(self)
           ~~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 1341, in _checkout
    fairy = _ConnectionRecord.checkout(pool)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 727, in checkout
    rec = pool._do_get()
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py", line 178, in _do_get
    with util.safe_reraise():
         ~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py", line 122, in __exit__
    raise exc_value.with_traceback(exc_tb)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py", line 176, in _do_get
    return self._create_connection()
           ~~~~~~~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 404, in _create_connection
    return _ConnectionRecord(self)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 689, in __init__
    self.__connect()
    ~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 936, in __connect
    with util.safe_reraise():
         ~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py", line 122, in __exit__
    raise exc_value.with_traceback(exc_tb)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 932, in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ~~~~~~~~~~~~~~~~~~~~^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py", line 667, in connect
    return dialect.connect(*cargs_tup, **cparams)
           ~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py", line 642, in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py", line 122, in connect
    conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist


The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<string>", line 1, in <module>
    from app.db import get_engine; from app.db.provisioning import ensure_schemas; ensure_schemas(get_engine())
                                                                                   ~~~~~~~~~~~~~~^^^^^^^^^^^^^^
  File "/home/seat/work/pablo-wt-7l5f/backend/app/db/provisioning.py", line 220, in ensure_schemas
    with engine.connect() as conn:
         ~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 3311, in connect
    return self._connection_cls(self)
           ~~~~~~~~~~~~~~~~~~~~^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 151, in __init__
    Connection._handle_dbapi_exception_noconnection(
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~^
        err, dialect, engine
        ^^^^^^^^^^^^^^^^^^^^
    )
    ^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 2466, in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 149, in __init__
    self._dbapi_connection = engine.raw_connection()
                             ~~~~~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py", line 3335, in raw_connection
    return self.pool.connect()
           ~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/pablo-wt-7l5f/backend/app/db/pool_stats.py", line 105, in connect
    conn = super().connect()
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 463, in connect
    return _ConnectionFairy._checkout(self)
           ~~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 1341, in _checkout
    fairy = _ConnectionRecord.checkout(pool)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 727, in checkout
    rec = pool._do_get()
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py", line 178, in _do_get
    with util.safe_reraise():
         ~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py", line 122, in __exit__
    raise exc_value.with_traceback(exc_tb)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py", line 176, in _do_get
    return self._create_connection()
           ~~~~~~~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 404, in _create_connection
    return _ConnectionRecord(self)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 689, in __init__
    self.__connect()
    ~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 936, in __connect
    with util.safe_reraise():
         ~~~~~~~~~~~~~~~~~^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py", line 122, in __exit__
    raise exc_value.with_traceback(exc_tb)
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py", line 932, in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ~~~~~~~~~~~~~~~~~~~~^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py", line 667, in connect
    return dialect.connect(*cargs_tup, **cparams)
           ~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py", line 642, in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ~~~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^
  File "/home/seat/work/oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py", line 122, in connect
    conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

(Background on this error at: https://sqlalche.me/e/20/e3q8)
EEEEEEEEEEEE                                                             [100%]
==================================== ERRORS ====================================
_ ERROR at setup of TestGroupSessions.test_the_leaders_and_the_practices_admins_read_them[leader] _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestGroupSessions.test_the_leaders_and_the_practices_admins_read_them[admin] _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestGroupSessions.test_the_leaders_and_the_practices_admins_read_them[owner] _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestGroupSessions.test_no_one_else_does_even_with_access_to_every_member[colleague] _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestGroupSessions.test_no_one_else_does_even_with_access_to_every_member[stranger] _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestGroupSessions.test_no_one_else_does_even_with_access_to_every_member[other_leader] _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestGroupSessions.test_no_one_else_does_even_with_access_to_every_member[staff_admin] _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestGroupSessions.test_no_one_else_does_even_with_access_to_every_member[unarmed] _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestGroupSessions.test_a_leader_reads_only_their_own_groups _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestGroupSessions.test_a_colleague_cannot_change_or_add_one _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestMembersAndAttendance.test_follow_the_clients_grants[group_memberships] _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
_ ERROR at setup of TestMembersAndAttendance.test_follow_the_clients_grants[group_attendance] _

self = <sqlalchemy.engine.base.Connection object at 0xf7adaa7d5e80>
engine = Engine(postgresql://pablo:***@127.0.0.1:55432//tmp/7l5f-int2.log)
connection = None, _has_events = None, _allow_revalidate = True
_allow_autobegin = True

    def __init__(
        self,
        engine: Engine,
        connection: Optional[PoolProxiedConnection] = None,
        _has_events: Optional[bool] = None,
        _allow_revalidate: bool = True,
        _allow_autobegin: bool = True,
    ):
        """Construct a new Connection."""
        self.engine = engine
        self.dialect = dialect = engine.dialect
    
        if connection is None:
            try:
>               self._dbapi_connection = engine.raw_connection()
                                         ^^^^^^^^^^^^^^^^^^^^^^^

../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       psycopg2.OperationalError: connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError

The above exception was the direct cause of the following exception:

    @pytest.fixture(scope="module")
    def engine() -> Iterator[Engine]:
        """The integration Postgres with the tenant chain at head; one engine per module.
    
        Module-scoped, as every copy of it was: each module gets a fresh pool, so
        session-level state a module leaves on its connections (a ``search_path``,
        a GUC set with ``is_local = false``) is disposed with it rather than handed
        to the next module. A module that needs something else defines its own.
        """
        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
>       command.upgrade(cfg, "head")

tests_integration/conftest.py:401: 
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 
../../oss-venv/lib/python3.14/site-packages/alembic/command.py:487: in upgrade
    script.run_env()
../../oss-venv/lib/python3.14/site-packages/alembic/script/base.py:550: in run_env
    util.load_python_file(self.dir, "env.py")
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:114: in load_python_file
    module = load_module_py(module_id, path)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/alembic/util/pyfiles.py:132: in load_module_py
    spec.loader.exec_module(module)  # type: ignore
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
alembic/env.py:150: in <module>
    run_migrations_online()
alembic/env.py:104: in run_migrations_online
    with connectable.begin() as connection:
         ^^^^^^^^^^^^^^^^^^^
/opt/python/cpython-3.14.7-linux-aarch64-gnu/lib/python3.14/contextlib.py:141: in __enter__
    return next(self.gen)
           ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3275: in begin
    with self.connect() as conn:
         ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3311: in connect
    return self._connection_cls(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:151: in __init__
    Connection._handle_dbapi_exception_noconnection(
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:2466: in _handle_dbapi_exception_noconnection
    raise sqlalchemy_exception.with_traceback(exc_info[2]) from e
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:149: in __init__
    self._dbapi_connection = engine.raw_connection()
                             ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/base.py:3335: in raw_connection
    return self.pool.connect()
           ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:463: in connect
    return _ConnectionFairy._checkout(self)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:1341: in _checkout
    fairy = _ConnectionRecord.checkout(pool)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:727: in checkout
    rec = pool._do_get()
          ^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/impl.py:307: in _do_get
    return self._create_connection()
           ^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:404: in _create_connection
    return _ConnectionRecord(self)
           ^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:689: in __init__
    self.__connect()
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:936: in __connect
    with util.safe_reraise():
         ^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/util/langhelpers.py:122: in __exit__
    raise exc_value.with_traceback(exc_tb)
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/pool/base.py:932: in __connect
    self.dbapi_connection = connection = pool._invoke_creator(self)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/create.py:667: in connect
    return dialect.connect(*cargs_tup, **cparams)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
../../oss-venv/lib/python3.14/site-packages/sqlalchemy/engine/default.py:642: in connect
    return self.loaded_dbapi.connect(*cargs, **cparams)  # type: ignore[no-any-return]  # NOQA: E501
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ 

dsn = 'host=127.0.0.1 dbname=/tmp/7l5f-int2.log user=pablo password=pablo_dev port=55432'
connection_factory = None, cursor_factory = None
kwargs = {'host': '127.0.0.1', 'dbname': '/tmp/7l5f-int2.log', 'user': 'pablo', 'password': 'pablo_dev', ...}

    def connect(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        """
        Create a new database connection.
    
        The connection parameters can be specified as a string:
    
            conn = psycopg2.connect("dbname=test user=postgres password=secret")
    
        or using a set of keyword arguments:
    
            conn = psycopg2.connect(database="test", user="postgres", password="secret")
    
        Or as a mix of both. The basic connection parameters are:
    
        - *dbname*: the database name
        - *database*: the database name (only as keyword argument)
        - *user*: user name used to authenticate
        - *password*: password used to authenticate
        - *host*: database host address (defaults to UNIX socket if not provided)
        - *port*: connection port number (defaults to 5432 if not provided)
    
        Using the *connection_factory* parameter a different class or connections
        factory can be specified. It should be a callable object taking a dsn
        argument.
    
        Using the *cursor_factory* parameter, a new default cursor factory will be
        used by cursor().
    
        Using *async*=True an asynchronous connection will be created. *async_* is
        a valid alias (for Python versions where ``async`` is a keyword).
    
        Any other keyword parameter will be passed to the underlying client
        library: the list of supported parameters depends on the library version.
    
        """
        kwasync = {}
        if 'async' in kwargs:
            kwasync['async'] = kwargs.pop('async')
        if 'async_' in kwargs:
            kwasync['async_'] = kwargs.pop('async_')
    
        dsn = _ext.make_dsn(dsn, **kwargs)
>       conn = _connect(dsn, connection_factory=connection_factory, **kwasync)
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "127.0.0.1", port 55432 failed: FATAL:  database "/tmp/7l5f-int2.log" does not exist
E       
E       (Background on this error at: https://sqlalche.me/e/20/e3q8)

../../oss-venv/lib/python3.14/site-packages/psycopg2/__init__.py:122: OperationalError
=========================== short test summary info ============================
ERROR tests_integration/database/test_group_sessions_rls.py::TestGroupSessions::test_the_leaders_and_the_practices_admins_read_them[leader]
ERROR tests_integration/database/test_group_sessions_rls.py::TestGroupSessions::test_the_leaders_and_the_practices_admins_read_them[admin]
ERROR tests_integration/database/test_group_sessions_rls.py::TestGroupSessions::test_the_leaders_and_the_practices_admins_read_them[owner]
ERROR tests_integration/database/test_group_sessions_rls.py::TestGroupSessions::test_no_one_else_does_even_with_access_to_every_member[colleague]
ERROR tests_integration/database/test_group_sessions_rls.py::TestGroupSessions::test_no_one_else_does_even_with_access_to_every_member[stranger]
ERROR tests_integration/database/test_group_sessions_rls.py::TestGroupSessions::test_no_one_else_does_even_with_access_to_every_member[other_leader]
ERROR tests_integration/database/test_group_sessions_rls.py::TestGroupSessions::test_no_one_else_does_even_with_access_to_every_member[staff_admin]
ERROR tests_integration/database/test_group_sessions_rls.py::TestGroupSessions::test_no_one_else_does_even_with_access_to_every_member[unarmed]
ERROR tests_integration/database/test_group_sessions_rls.py::TestGroupSessions::test_a_leader_reads_only_their_own_groups
ERROR tests_integration/database/test_group_sessions_rls.py::TestGroupSessions::test_a_colleague_cannot_change_or_add_one
ERROR tests_integration/database/test_group_sessions_rls.py::TestMembersAndAttendance::test_follow_the_clients_grants[group_memberships]
ERROR tests_integration/database/test_group_sessions_rls.py::TestMembersAndAttendance::test_follow_the_clients_grants[group_attendance]
12 errors in 1.22s
EXIT=1
