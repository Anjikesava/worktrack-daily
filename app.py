import calendar
import csv
import hashlib
import hmac
import io
import math
import os
import secrets
import shutil
import smtplib
import sqlite3
import ssl
import textwrap
import threading
import time
import zipfile
import zlib
from datetime import date, datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage
from functools import wraps
from urllib.parse import parse_qs, unquote, urlparse
from xml.sax.saxutils import escape as xml_escape
try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

from flask import Flask, Response, abort, flash, jsonify, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    import pg8000.dbapi as pg_dbapi
except ImportError:
    pg_dbapi = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _database_url():
    for key in ('DATABASE_URL', 'POSTGRES_URL'):
        val = os.environ.get(key, '').strip()
        if val.startswith(('postgres://', 'postgresql://')):
            return val
    return ''


DATABASE_URL = _database_url()
USE_POSTGRES = bool(DATABASE_URL)
DB_ERRORS = (sqlite3.Error,) + ((pg_dbapi.Error,) if pg_dbapi else ())
DB_INTEGRITY_ERRORS = (sqlite3.IntegrityError,) + ((pg_dbapi.IntegrityError,) if pg_dbapi else ())


def _resolve_db_path():
    custom = os.environ.get('WORKTRACK_DB', '').strip()
    if custom:
        return custom
    if os.environ.get('VERCEL'):
        tmp_db = '/tmp/worktrack.db'
        bundled = os.path.join(BASE_DIR, 'worktrack.db')
        if not os.path.exists(tmp_db) and os.path.exists(bundled):
            try:
                shutil.copy2(bundled, tmp_db)
            except OSError:
                pass
        return tmp_db
    return os.path.join(BASE_DIR, 'worktrack.db')


DB_PATH = _resolve_db_path()

TASK_TYPES = [
    'Image Annotation',
    'Dataset Cleaning',
    'Annotation Review',
    'Model Development',
    'Video Processing',
    'Documentation',
    'Other',
]
STATUSES = ['Completed', 'In Progress', 'Blocked', 'On Leave']
REVIEW_STATUSES = ['Pending', 'Approved', 'Needs Revision']
SORT_OPTIONS = {
    'date_desc': 'e.work_date DESC, e.id DESC',
    'date_asc': 'e.work_date ASC, e.id ASC',
    'completed_desc': 'e.completed_count DESC, e.work_date DESC',
    'completed_asc': 'e.completed_count ASC, e.work_date DESC',
    'hours_desc': 'COALESCE(e.hours, 0) DESC, e.work_date DESC',
    'project_asc': 'LOWER(e.project) ASC, e.work_date DESC',
}
PAGE_SIZE = 15


def _load_or_create_secret():
    env_key = os.environ.get('SECRET_KEY', '').strip()
    if env_key and env_key != 'replace-with-a-long-random-secret':
        return env_key
    secret_file = os.path.join(BASE_DIR, '.secret_key')
    try:
        if os.path.exists(secret_file):
            with open(secret_file, 'r', encoding='utf-8') as f:
                saved = f.read().strip()
                if saved:
                    return saved
        generated = secrets.token_hex(32)
        with open(secret_file, 'w', encoding='utf-8') as f:
            f.write(generated)
        return generated
    except OSError:
        return secrets.token_hex(32)


app = Flask(__name__)
app.secret_key = _load_or_create_secret()
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.environ.get('SESSION_COOKIE_SECURE') == '1',
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
)


def allow_signup():
    return os.environ.get('ALLOW_SIGNUP', '1') == '1'


def _get_smtp_config():
    host = os.environ.get('SMTP_HOST', '').strip()
    user = os.environ.get('SMTP_USER', '').strip()
    pw = os.environ.get('SMTP_PASS', '').strip()
    port_raw = os.environ.get('SMTP_PORT', '').strip()
    sender = os.environ.get('SMTP_FROM', '').strip()
    if host and user and pw:
        return {
            'host': host,
            'port': int(port_raw or '587'),
            'user': user,
            'pass': pw,
            'from': sender or user,
        }
    try:
        with db() as con:
            s = con.execute(
                'SELECT smtp_host, smtp_port, smtp_user, smtp_pass, smtp_from FROM digest_settings WHERE id=1'
            ).fetchone()
            if s and s['smtp_host'] and s['smtp_user'] and s['smtp_pass']:
                return {
                    'host': s['smtp_host'].strip(),
                    'port': int(s['smtp_port'] or 587),
                    'user': s['smtp_user'].strip(),
                    'pass': s['smtp_pass'].strip(),
                    'from': (s['smtp_from'] or s['smtp_user']).strip(),
                }
    except DB_ERRORS:
        pass
    return None


def _smtp_configured():
    return _get_smtp_config() is not None


def _get_app_base_url(con=None):
    env_url = os.environ.get('APP_BASE_URL', '').strip().rstrip('/')
    if env_url:
        return env_url
    try:
        if con is not None:
            row = con.execute('SELECT app_url FROM digest_settings WHERE id=1').fetchone()
        else:
            with db() as c2:
                row = c2.execute('SELECT app_url FROM digest_settings WHERE id=1').fetchone()
        if row and row['app_url']:
            return row['app_url'].strip().rstrip('/')
    except DB_ERRORS:
        pass
    return 'http://127.0.0.1:5000'


def _capture_app_url():
    try:
        base = request.host_url.rstrip('/')
        if base.startswith(('http://', 'https://')):
            with db() as con:
                con.execute('UPDATE digest_settings SET app_url=? WHERE id=1', (base,))
    except Exception:
        pass


def _normalize_pg_val(val):
    if isinstance(val, Decimal):
        return int(val) if val == val.to_integral_value() and '.' not in str(val) else float(val)
    return val


class _PgRow:
    """Mapping and sequence row wrapper matching sqlite3.Row indexing and iteration."""

    __slots__ = ('_cols', '_vals', '_map')

    def __init__(self, cols, vals):
        self._cols = tuple(cols)
        self._vals = tuple(_normalize_pg_val(v) for v in vals)
        self._map = dict(zip(self._cols, self._vals))

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._vals[key]
        return self._map[key]

    def keys(self):
        return list(self._cols)

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)

    def get(self, key, default=None):
        return self._map.get(key, default)


def _sql_to_postgres(sql, escape_percent=True):
    """Translate SQLite '?' placeholders outside single-quoted literals to '%s'."""
    out = []
    in_quote = False
    for ch in sql:
        if ch == "'":
            in_quote = not in_quote
            out.append(ch)
        elif ch == '?' and not in_quote:
            out.append('%s')
        elif ch == '%' and escape_percent:
            out.append('%%')
        else:
            out.append(ch)
    return ''.join(out)


class _PgCursor:
    """Cursor wrapper giving pg8000 SQLite-compatible placeholders, lastrowid, and _PgRow results."""

    def __init__(self, cur):
        self._cur = cur
        self.lastrowid = None

    def execute(self, sql, params=()):
        param_tuple = tuple(params) if params is not None else ()
        pg_sql = _sql_to_postgres(sql, escape_percent=bool(param_tuple))
        upper = pg_sql.lstrip().upper()
        wants_id = (
            upper.startswith('INSERT INTO ')
            and 'RETURNING ' not in upper
            and 'ON CONFLICT' not in upper
            and ' SELECT ' not in f' {upper} '
        )
        if wants_id:
            pg_sql = pg_sql.rstrip().rstrip(';') + ' RETURNING id'
        if param_tuple:
            self._cur.execute(pg_sql, param_tuple)
        else:
            self._cur.execute(pg_sql)
        if wants_id:
            row = self._cur.fetchone()
            self.lastrowid = row[0] if row else None
        return self

    def _cols(self):
        desc = self._cur.description
        return [d[0] for d in desc] if desc else []

    def fetchone(self):
        row = self._cur.fetchone()
        if row is None:
            return None
        return _PgRow(self._cols(), row)

    def fetchall(self):
        rows = self._cur.fetchall()
        cols = self._cols()
        return [_PgRow(cols, r) for r in rows]

    @property
    def rowcount(self):
        return self._cur.rowcount


class _PgConn:
    """Connection wrapper providing SQLite-like execute, executescript, and context management."""

    def __init__(self, raw):
        self._raw = raw

    def execute(self, sql, params=()):
        return _PgCursor(self._raw.cursor()).execute(sql, params)

    def executescript(self, script):
        cur = self._raw.cursor()
        for stmt in script.split(';'):
            cleaned = stmt.strip()
            if cleaned:
                cur.execute(cleaned)

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        self._raw.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            if exc_type is None:
                self._raw.commit()
            else:
                self._raw.rollback()
        finally:
            self._raw.close()


def _connect_postgres():
    if pg_dbapi is None:
        raise RuntimeError('pg8000 is required when DATABASE_URL is set. Run: pip install -r requirements.txt')
    parsed = urlparse(DATABASE_URL)
    qs = parse_qs(parsed.query)
    host = parsed.hostname or 'localhost'
    port = parsed.port or 5432
    user = unquote(parsed.username or '')
    password = unquote(parsed.password or '')
    database = unquote((parsed.path or '').lstrip('/'))
    sslmode = (qs.get('sslmode', [''])[0] or '').lower()
    use_ssl = sslmode != 'disable' and host not in ('localhost', '127.0.0.1', '::1')
    ssl_ctx = ssl.create_default_context() if use_ssl else None
    raw = pg_dbapi.connect(
        user=user,
        password=password,
        host=host,
        port=port,
        database=database,
        ssl_context=ssl_ctx,
        timeout=15,
    )
    return _PgConn(raw)


def db():
    if USE_POSTGRES:
        return _connect_postgres()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


def _ensure_column(con, table, column, definition):
    if USE_POSTGRES:
        exists = con.execute(
            'SELECT 1 FROM information_schema.columns WHERE table_schema = CURRENT_SCHEMA() AND table_name = ? AND column_name = ?',
            (table, column),
        ).fetchone()
        if not exists:
            pg_def = definition.replace('REAL', 'DOUBLE PRECISION')
            con.execute(f'ALTER TABLE {table} ADD COLUMN {column} {pg_def}')
        return
    cols = {r['name'] for r in con.execute(f'PRAGMA table_info({table})').fetchall()}
    if column not in cols:
        con.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')


def _add_task_type(con, name):
    if USE_POSTGRES:
        con.execute('INSERT INTO task_types(name) VALUES(?) ON CONFLICT (name) DO NOTHING', (name,))
    else:
        con.execute('INSERT OR IGNORE INTO task_types(name) VALUES(?)', (name,))


def init_db():
    if not USE_POSTGRES:
        db_dir = os.path.dirname(os.path.abspath(DB_PATH))
        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir, exist_ok=True)
    pk_type = 'SERIAL PRIMARY KEY' if USE_POSTGRES else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    real_type = 'DOUBLE PRECISION' if USE_POSTGRES else 'REAL'
    ts_default = "to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')" if USE_POSTGRES else 'CURRENT_TIMESTAMP'
    with db() as con:
        con.executescript(f'''
        CREATE TABLE IF NOT EXISTS users (
            id {pk_type},
            username TEXT UNIQUE NOT NULL,
            display_name TEXT NOT NULL,
            email TEXT DEFAULT '',
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin','employee')),
            active INTEGER NOT NULL DEFAULT 1,
            daily_target INTEGER NOT NULL DEFAULT 500,
            daily_hours_target {real_type} NOT NULL DEFAULT 8.0,
            created_at TEXT NOT NULL DEFAULT {ts_default}
        );
        CREATE TABLE IF NOT EXISTS work_entries (
            id {pk_type},
            user_id INTEGER NOT NULL REFERENCES users(id),
            work_date TEXT NOT NULL,
            project TEXT NOT NULL DEFAULT 'VideoXray',
            task_type TEXT NOT NULL,
            description TEXT DEFAULT '',
            start_count INTEGER,
            end_count INTEGER,
            completed_count INTEGER NOT NULL DEFAULT 0,
            hours {real_type},
            status TEXT NOT NULL DEFAULT 'Completed',
            remarks TEXT DEFAULT '',
            review_status TEXT NOT NULL DEFAULT 'Pending',
            review_note TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT {ts_default},
            updated_at TEXT NOT NULL DEFAULT {ts_default}
        );
        CREATE TABLE IF NOT EXISTS task_types (
            id {pk_type},
            name TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL DEFAULT {ts_default}
        );
        CREATE TABLE IF NOT EXISTS notifications (
            id {pk_type},
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'info',
            link TEXT DEFAULT '',
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT {ts_default}
        );
        CREATE TABLE IF NOT EXISTS digest_settings (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            reminder_enabled INTEGER NOT NULL DEFAULT 1,
            reminder_time TEXT NOT NULL DEFAULT '19:00',
            digest_enabled INTEGER NOT NULL DEFAULT 1,
            digest_time TEXT NOT NULL DEFAULT '20:00',
            digest_email TEXT DEFAULT '',
            skip_weekends INTEGER NOT NULL DEFAULT 0,
            last_reminder_date TEXT DEFAULT '',
            last_digest_date TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS password_resets (
            id {pk_type},
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token_hash TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT {ts_default}
        );
        CREATE INDEX IF NOT EXISTS idx_entries_user_date ON work_entries(user_id, work_date);
        CREATE INDEX IF NOT EXISTS idx_notif_user_read ON notifications(user_id, is_read);
        CREATE INDEX IF NOT EXISTS idx_reset_token ON password_resets(token_hash);
        ''')
        _ensure_column(con, 'users', 'email', "TEXT DEFAULT ''")
        _ensure_column(con, 'users', 'daily_target', 'INTEGER NOT NULL DEFAULT 500')
        _ensure_column(con, 'users', 'daily_hours_target', 'REAL NOT NULL DEFAULT 8.0')
        _ensure_column(con, 'users', 'personal_reminder_enabled', 'INTEGER NOT NULL DEFAULT 1')
        _ensure_column(con, 'users', 'personal_reminder_time', "TEXT DEFAULT ''")
        _ensure_column(con, 'users', 'last_reminded_date', "TEXT DEFAULT ''")
        _ensure_column(con, 'work_entries', 'review_status', "TEXT NOT NULL DEFAULT 'Pending'")
        _ensure_column(con, 'work_entries', 'review_note', "TEXT DEFAULT ''")
        _ensure_column(con, 'digest_settings', 'app_url', "TEXT DEFAULT 'http://127.0.0.1:5000'")
        _ensure_column(con, 'digest_settings', 'smtp_host', "TEXT DEFAULT ''")
        _ensure_column(con, 'digest_settings', 'smtp_port', 'INTEGER NOT NULL DEFAULT 587')
        _ensure_column(con, 'digest_settings', 'smtp_user', "TEXT DEFAULT ''")
        _ensure_column(con, 'digest_settings', 'smtp_pass', "TEXT DEFAULT ''")
        _ensure_column(con, 'digest_settings', 'smtp_from', "TEXT DEFAULT ''")
        if USE_POSTGRES:
            con.execute('INSERT INTO digest_settings(id) VALUES(1) ON CONFLICT (id) DO NOTHING')
        else:
            con.execute('INSERT OR IGNORE INTO digest_settings(id) VALUES(1)')

        for t in TASK_TYPES:
            _add_task_type(con, t)
        if USE_POSTGRES:
            con.execute(
                "INSERT INTO task_types(name) SELECT DISTINCT task_type FROM work_entries WHERE TRIM(task_type) <> '' ON CONFLICT (name) DO NOTHING"
            )
        else:
            con.execute(
                "INSERT OR IGNORE INTO task_types(name) SELECT DISTINCT task_type FROM work_entries WHERE TRIM(task_type) <> ''"
            )
        defaults = [
            ('admin', 'Administrator', os.environ.get('ADMIN_PASSWORD', 'Admin@12345'), 'admin'),
            ('anjikesava', 'Anjikesava', os.environ.get('ANJI_PASSWORD', 'Team@12345'), 'employee'),
            ('balaji', 'Balaji', os.environ.get('BALAJI_PASSWORD', 'Team@12345'), 'employee'),
        ]
        for username, name, password, role in defaults:
            exists = con.execute('SELECT id FROM users WHERE username=?', (username,)).fetchone()
            if not exists:
                con.execute(
                    'INSERT INTO users(username,display_name,password_hash,role) VALUES(?,?,?,?)',
                    (username, name, generate_password_hash(password), role),
                )


def get_csrf_token():
    token = session.get('_csrf_token')
    if not token:
        token = secrets.token_urlsafe(32)
        session['_csrf_token'] = token
    return token


@app.before_request
def verify_csrf():
    if request.method == 'POST':
        expected = session.get('_csrf_token', '')
        provided = request.form.get('csrf_token') or request.headers.get('X-CSRF-Token', '')
        if not expected or not provided or not hmac.compare_digest(expected, provided):
            if provided and request.endpoint in ('login', 'register') and session.get('user_id') and current_user():
                return redirect(url_for('dashboard'))
            if provided and request.endpoint in ('login', 'register', 'forgot_password', 'reset_password'):
                session.pop('_csrf_token', None)
                flash('Session refreshed — please submit the form again.', 'error')
                return redirect(request.url)
            abort(403)


def current_user():
    uid = session.get('user_id')
    if not uid:
        return None
    with db() as con:
        return con.execute('SELECT * FROM users WHERE id=? AND active=1', (uid,)).fetchone()


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            if session.get('user_id'):
                session.clear()
                flash('Your session expired or your account is inactive.', 'error')
            return redirect(url_for('login'))
        session['display_name'] = user['display_name']
        session['role'] = user['role']
        return fn(*args, **kwargs)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if session.get('role') != 'admin':
            abort(403)
        return fn(*args, **kwargs)
    return wrapper


def _get_task_types(con):
    rows = con.execute('SELECT name FROM task_types ORDER BY id').fetchall()
    names = [r['name'] for r in rows]
    for t in TASK_TYPES:
        if t not in names:
            names.append(t)
    return names


@app.context_processor
def inject_globals():
    unread_count = 0
    recent_notifs = []
    uid = session.get('user_id')
    try:
        with db() as con:
            dynamic_tasks = _get_task_types(con)
            if uid:
                unread_count = con.execute(
                    'SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0',
                    (uid,),
                ).fetchone()[0]
                recent_notifs = con.execute(
                    'SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 6',
                    (uid,),
                ).fetchall()
    except DB_ERRORS:
        dynamic_tasks = TASK_TYPES
    return {
        'current_user': current_user(),
        'today': date.today().isoformat(),
        'csrf_token': get_csrf_token(),
        'task_types': dynamic_tasks,
        'statuses': STATUSES,
        'review_statuses': REVIEW_STATUSES,
        'allow_signup': allow_signup(),
        'smtp_configured': _smtp_configured(),
        'unread_notifications': unread_count,
        'recent_notifications': recent_notifs,
    }


def _distinct_projects(con):
    rows = con.execute("SELECT DISTINCT project FROM work_entries WHERE project <> '' ORDER BY project").fetchall()
    projects = [r['project'] for r in rows]
    if 'VideoXray' not in projects:
        projects.insert(0, 'VideoXray')
    return projects


def _parse_entry_form(form):
    work_date = (form.get('work_date') or date.today().isoformat()).strip()
    project = (form.get('project') or '').strip() or 'VideoXray'
    raw_task_type = (form.get('task_type') or '').strip()
    custom_task = (form.get('custom_task_type') or '').strip()
    task_type = custom_task if raw_task_type == '__custom__' else raw_task_type
    description = (form.get('description') or '').strip()
    start_raw = (form.get('start_count') or '').strip()
    end_raw = (form.get('end_count') or '').strip()
    manual_raw = (form.get('manual_count') or '').strip()
    hours_raw = (form.get('hours') or '').strip()
    status = (form.get('status') or 'Completed').strip()
    remarks = (form.get('remarks') or '').strip()

    draft = {
        'work_date': work_date,
        'project': project,
        'task_type': raw_task_type,
        'custom_task_type': custom_task,
        'description': description,
        'start_count': start_raw,
        'end_count': end_raw,
        'manual_count': manual_raw,
        'hours': hours_raw,
        'status': status,
        'remarks': remarks,
    }

    try:
        datetime.strptime(work_date, '%Y-%m-%d')
    except ValueError:
        return draft, 'Please enter a valid work date.'

    if not task_type:
        return draft, 'Please choose or enter a task type.'
    if len(task_type) > 80:
        return draft, 'Task type must be 80 characters or fewer.'
    if status not in STATUSES:
        return draft, 'Please choose a valid work status.'

    if bool(start_raw) != bool(end_raw):
        return draft, 'Enter both starting and ending counts, or leave both blank.'

    try:
        start_count = int(start_raw) if start_raw else None
        end_count = int(end_raw) if end_raw else None
        if start_count is not None and end_count is not None:
            if start_count < 0 or end_count < 0:
                return draft, 'Counts cannot be negative.'
            completed = abs(start_count - end_count)
        else:
            completed = int(manual_raw) if manual_raw else 0
            if completed < 0:
                return draft, 'Completed count cannot be negative.'
    except ValueError:
        return draft, 'Counts must be whole numbers.'

    try:
        hours = round(float(hours_raw), 2) if hours_raw else None
        if hours is not None and (hours < 0 or hours > 24):
            return draft, 'Hours spent must be between 0 and 24.'
    except ValueError:
        return draft, 'Hours spent must be a valid number.'

    return {
        'work_date': work_date,
        'project': project,
        'task_type': task_type,
        'description': description,
        'start_count': start_count,
        'end_count': end_count,
        'completed_count': completed,
        'hours': hours,
        'status': status,
        'remarks': remarks,
    }, None


def _build_history_filters(args, is_admin, user_id):
    start = args.get('from', '').strip()
    end = args.get('to', '').strip()
    employee_id = args.get('employee', '').strip()
    task = args.get('task', '').strip()
    status = args.get('status', '').strip()
    project = args.get('project', '').strip()
    review = args.get('review', '').strip()
    query = args.get('q', '').strip()

    clauses, params = [], []
    if not is_admin:
        clauses.append('e.user_id=?')
        params.append(user_id)
    if start:
        clauses.append('e.work_date>=?')
        params.append(start)
    if end:
        clauses.append('e.work_date<=?')
        params.append(end)
    if employee_id and is_admin:
        clauses.append('e.user_id=?')
        params.append(employee_id)
    if task:
        clauses.append('e.task_type=?')
        params.append(task)
    if status:
        clauses.append('e.status=?')
        params.append(status)
    if project:
        clauses.append('e.project=?')
        params.append(project)
    if review:
        clauses.append('e.review_status=?')
        params.append(review)
    if query:
        q_clean = query.lstrip('@')
        like = f'%{query}%'
        like_user = f'%{q_clean}%'
        clauses.append(
            '(e.project LIKE ? OR e.task_type LIKE ? OR e.description LIKE ? OR e.remarks LIKE ? OR u.display_name LIKE ? OR u.username LIKE ?)'
        )
        params.extend([like, like, like, like, like_user, like_user])
    where = ('WHERE ' + ' AND '.join(clauses)) if clauses else ''
    return where, params


def _resolve_matched_user(con, args, is_admin, user_id):
    employee_id = args.get('employee', '').strip()
    query = args.get('q', '').strip().lstrip('@').lower()
    target = None

    if employee_id and is_admin:
        target = con.execute('SELECT * FROM users WHERE id=?', (employee_id,)).fetchone()
    elif query:
        if is_admin:
            exact = con.execute(
                'SELECT * FROM users WHERE LOWER(username)=? OR LOWER(display_name)=?',
                (query, query),
            ).fetchone()
            if exact:
                target = exact
            else:
                matches = con.execute(
                    'SELECT * FROM users WHERE LOWER(username) LIKE ? OR LOWER(display_name) LIKE ? LIMIT 2',
                    (f'%{query}%', f'%{query}%'),
                ).fetchall()
                if len(matches) == 1:
                    target = matches[0]
        else:
            me = con.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
            if me and (query in me['username'].lower() or query in me['display_name'].lower()):
                target = me

    if not target:
        return None

    today_str = date.today().isoformat()
    stats = con.execute(
        '''SELECT COUNT(*) entries,
                  COALESCE(SUM(completed_count), 0) completed,
                  COALESCE(SUM(hours), 0) hours,
                  COALESCE(SUM(CASE WHEN work_date=? THEN completed_count ELSE 0 END), 0) today_completed
           FROM work_entries WHERE user_id=?''',
        (today_str, target['id']),
    ).fetchone()
    return {'user': target, 'stats': stats}


def _format_share_summary(entries, matched_user=None, title='WorkTrack Report'):
    lines = [f'*{title}*']
    if matched_user:
        u = matched_user['user']
        s = matched_user['stats']
        lines.append(
            f"User: {u['display_name']} (@{u['username']}) · Role: {u['role'].title()} · Status: {'Active' if u['active'] else 'Inactive'}"
        )
        lines.append(
            f"Overall: {s['entries']} entries | {s['completed']:,} completed | {s['hours']:.1f} hrs | Daily Target: {u['daily_target']:,}"
        )
    total_completed = sum(e['completed_count'] or 0 for e in entries)
    total_hours = sum(e['hours'] or 0 for e in entries)
    lines.append(f"Results: {len(entries)} update(s) | Completed: {total_completed:,} | Hours: {total_hours:.1f} hrs")
    lines.append('')
    for idx, e in enumerate(entries[:25], 1):
        hrs = f"{e['hours']}h" if e['hours'] is not None else '-'
        desc = f" — {e['description']}" if e['description'] else ''
        lines.append(
            f"{idx}. [{e['work_date']}] {e['display_name']} | {e['project']} ({e['task_type']}) | "
            f"Done: {e['completed_count']:,} | {hrs} | {e['status']}{desc}"
        )
    if len(entries) > 25:
        lines.append(f"...and {len(entries) - 25} more update(s).")
    return '\n'.join(lines)


def _col_letter(idx):
    letters = ''
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _pdf_safe(text):
    if text is None:
        return ''
    s = str(text)
    for src, dst in (('→', '->'), ('—', '-'), ('–', '-'), ('·', '|'), ('•', '*'), ('’', "'"), ('‘', "'"), ('“', '"'), ('”', '"'), ('…', '...')):
        s = s.replace(src, dst)
    s = s.replace('\r\n', ' ').replace('\n', ' ').replace('\r', ' ')
    b = s.encode('latin-1', 'replace').decode('latin-1')
    return b.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')


def _pdf_clip(text, max_chars):
    s = str(text or '').strip()
    for src, dst in (('→', '->'), ('—', '-'), ('–', '-'), ('·', '|'), ('’', "'"), ('“', '"'), ('”', '"')):
        s = s.replace(src, dst)
    s = ' '.join(s.split())
    if len(s) <= max_chars:
        return s
    return s[: max(1, max_chars - 3)] + '...'


def _build_pdf(entries, matched_user=None, title='xelp WorkTrack - Work Report'):
    # A4 Landscape: 842 x 595 pt
    W, H = 842, 595
    ML, MR = 30, 812
    cols = [
        ('Date', 68),
        ('Employee', 94),
        ('Project / Task', 142),
        ('Description & Remarks', 196),
        ('Range', 84),
        ('Done', 50),
        ('Hours', 42),
        ('Status', 56),
        ('Review', 50),
    ]
    total_completed = sum(e['completed_count'] or 0 for e in entries)
    total_hours = sum(e['hours'] or 0 for e in entries)
    generated = datetime.now().strftime('%Y-%m-%d %H:%M')

    pages_cmds = []

    def start_page(first=False):
        cmds = []
        # Header banner
        cmds.append('0.078 0.588 0.435 rg')
        cmds.append(f'{ML} {H - 68} {MR - ML} 40 re f')
        cmds.append('1 1 1 rg')
        cmds.append(f'BT /F2 15 Tf {ML + 14} {H - 45} Td ({_pdf_safe(title)}) Tj ET')
        cmds.append(f'BT /F1 9 Tf {MR - 145} {H - 45} Td (Generated: {_pdf_safe(generated)}) Tj ET')
        y = H - 84

        if first and matched_user:
            u = matched_user['user']
            s = matched_user['stats']
            cmds.append('0.957 0.980 0.969 rg')
            cmds.append(f'{ML} {y - 34} {MR - ML} 38 re f')
            cmds.append('0.859 0.918 0.894 RG 0.8 w')
            cmds.append(f'{ML} {y - 34} {MR - ML} 38 re S')
            cmds.append('0.094 0.137 0.157 rg')
            info_line = (
                f"Employee: {u['display_name']} (@{u['username']})  |  Role: {u['role'].title()}  |  "
                f"Status: {'Active' if u['active'] else 'Inactive'}  |  Daily Target: {u['daily_target']:,} / {u['daily_hours_target']:.1f}h"
            )
            stat_line = (
                f"All-Time Stats: {s['entries']} updates  |  {s['completed']:,} completed  |  "
                f"{s['hours']:.1f} hrs  |  Today: {s['today_completed']:,}"
            )
            cmds.append(f'BT /F2 9.5 Tf {ML + 10} {y - 11} Td ({_pdf_safe(info_line)}) Tj ET')
            cmds.append('0.365 0.439 0.463 rg')
            cmds.append(f'BT /F1 8.5 Tf {ML + 10} {y - 25} Td ({_pdf_safe(stat_line)}) Tj ET')
            y -= 48

        if first:
            cmds.append('0.094 0.137 0.157 rg')
            summary_txt = f'Showing {len(entries)} update(s)   |   Total Completed: {total_completed:,}   |   Total Hours: {total_hours:.1f} hrs'
            cmds.append(f'BT /F2 9.5 Tf {ML + 2} {y - 6} Td ({_pdf_safe(summary_txt)}) Tj ET')
            y -= 22

        # Table header
        cmds.append('0.925 0.969 0.957 rg')
        cmds.append(f'{ML} {y - 18} {MR - ML} 22 re f')
        cmds.append('0.365 0.439 0.463 rg')
        x = ML + 6
        for cname, cwidth in cols:
            cmds.append(f'BT /F2 8.5 Tf {x} {y - 10} Td ({_pdf_safe(cname.upper())}) Tj ET')
            x += cwidth
        y -= 22
        return cmds, y

    cmds, y = start_page(first=True)

    for idx, e in enumerate(entries):
        desc_parts = []
        if e['description']:
            desc_parts.append(e['description'])
        if e['remarks']:
            desc_parts.append('Note: ' + e['remarks'])
        desc_full = ' | '.join(desc_parts) if desc_parts else '-'
        desc_lines = textwrap.wrap(_pdf_clip(desc_full, 90), width=36)[:2] or ['-']
        row_h = 26 if len(desc_lines) == 1 else 34

        if y - row_h < 42:
            pages_cmds.append(cmds)
            cmds, y = start_page(first=False)

        if idx % 2 == 1:
            cmds.append('0.980 0.992 0.988 rg')
            cmds.append(f'{ML} {y - row_h} {MR - ML} {row_h} re f')

        cmds.append('0.88 0.92 0.90 RG 0.5 w')
        cmds.append(f'{ML} {y - row_h} m {MR} {y - row_h} l S')

        range_str = f"{e['start_count']:,}->{e['end_count']:,}" if (e['start_count'] is not None and e['end_count'] is not None) else 'Manual'
        hrs_str = f"{e['hours']}" if e['hours'] is not None else '-'
        cells = [
            (e['work_date'], None),
            (_pdf_clip(e['display_name'], 16), '@' + _pdf_clip(e['username'], 14)),
            (_pdf_clip(e['project'], 23), _pdf_clip(e['task_type'], 25)),
            (desc_lines[0], desc_lines[1] if len(desc_lines) > 1 else None),
            (_pdf_clip(range_str, 16), None),
            (f"{e['completed_count']:,}", None),
            (hrs_str, None),
            (_pdf_clip(e['status'], 11), None),
            (_pdf_clip(e['review_status'], 10), None),
        ]

        x = ML + 6
        for c_idx, ((line1, line2), (_, cwidth)) in enumerate(zip(cells, cols)):
            if c_idx == 5:
                cmds.append('0.078 0.588 0.435 rg')
                font = '/F2'
            elif c_idx == 2:
                cmds.append('0.094 0.137 0.157 rg')
                font = '/F2'
            else:
                cmds.append('0.094 0.137 0.157 rg')
                font = '/F1'
            cmds.append(f'BT {font} 8.5 Tf {x} {y - 12} Td ({_pdf_safe(line1)}) Tj ET')
            if line2:
                cmds.append('0.365 0.439 0.463 rg')
                cmds.append(f'BT /F1 7.5 Tf {x} {y - 23} Td ({_pdf_safe(line2)}) Tj ET')
            x += cwidth

        y -= row_h

    if not entries:
        cmds.append('0.365 0.439 0.463 rg')
        cmds.append(f'BT /F1 10 Tf {ML + 10} {y - 24} Td (No matching work updates found.) Tj ET')

    pages_cmds.append(cmds)

    total_pages = len(pages_cmds)
    for p_num, p_cmds in enumerate(pages_cmds, 1):
        p_cmds.append('0.45 0.52 0.54 rg')
        p_cmds.append(f'BT /F1 8 Tf {ML} 22 Td (xelp WorkTrack · Daily Work Update Management) Tj ET')
        p_cmds.append(f'BT /F1 8 Tf {MR - 58} 22 Td (Page {p_num} of {total_pages}) Tj ET')

    # Assemble PDF objects
    objects = []
    # 1: Catalog, 2: Pages, 3: F1 Helvetica, 4: F2 Helvetica-Bold
    page_obj_ids = []
    content_obj_ids = []
    next_id = 5
    for _ in pages_cmds:
        page_obj_ids.append(next_id)
        content_obj_ids.append(next_id + 1)
        next_id += 2

    objects.append(b'<< /Type /Catalog /Pages 2 0 R >>')
    kids = ' '.join(f'{pid} 0 R' for pid in page_obj_ids)
    objects.append(f'<< /Type /Pages /Kids [{kids}] /Count {len(page_obj_ids)} >>'.encode('ascii'))
    objects.append(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>')
    objects.append(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>')

    for pid, cid, p_cmds in zip(page_obj_ids, content_obj_ids, pages_cmds):
        page_dict = (
            f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W} {H}] '
            f'/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {cid} 0 R >>'
        ).encode('ascii')
        stream_data = zlib.compress('\n'.join(p_cmds).encode('latin-1', 'replace'))
        stream_obj = (
            f'<< /Length {len(stream_data)} /Filter /FlateDecode >>\nstream\n'.encode('ascii')
            + stream_data
            + b'\nendstream'
        )
        objects.append(page_dict)
        objects.append(stream_obj)

    out = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets = [0]
    for obj_id, body in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f'{obj_id} 0 obj\n'.encode('ascii'))
        out.extend(body)
        out.extend(b'\nendobj\n')

    xref_pos = len(out)
    out.extend(f'xref\n0 {len(objects) + 1}\n'.encode('ascii'))
    out.extend(b'0000000000 65535 f \n')
    for off in offsets[1:]:
        out.extend(f'{off:010d} 00000 n \n'.encode('ascii'))
    out.extend(
        f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode('ascii')
    )
    return bytes(out)


def _build_xlsx(headers, rows):
    sheet_rows = [headers] + [[('' if v is None else v) for v in r] for r in rows]
    row_xml_parts = []
    for r_idx, row in enumerate(sheet_rows, 1):
        cells = []
        style = '1' if r_idx == 1 else '0'
        for c_idx, val in enumerate(row, 1):
            ref = f'{_col_letter(c_idx)}{r_idx}'
            if isinstance(val, (int, float)) and not isinstance(val, bool) and r_idx > 1:
                cells.append(f'<c r="{ref}" s="{style}"><v>{val}</v></c>')
            else:
                text = xml_escape(str(val))
                cells.append(f'<c r="{ref}" t="inlineStr" s="{style}"><is><t>{text}</t></is></c>')
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="WorkTrack Report" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '</cellXfs></styleSheet>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', content_types)
        zf.writestr('_rels/.rels', rels)
        zf.writestr('xl/workbook.xml', workbook)
        zf.writestr('xl/_rels/workbook.xml.rels', wb_rels)
        zf.writestr('xl/styles.xml', styles)
        zf.writestr('xl/worksheets/sheet1.xml', sheet_xml)
    return buf.getvalue()


@app.route('/health')
def health():
    return jsonify({'status': 'ok'})


@app.route('/')
def index():
    return redirect(url_for('dashboard') if current_user() else url_for('login'))


def _safe_next_url(raw_next):
    nxt = (raw_next or '').strip()
    if nxt.startswith('/') and not nxt.startswith('//'):
        return nxt
    return url_for('dashboard')


@app.route('/login', methods=['GET', 'POST'])
def login():
    next_url = _safe_next_url(request.values.get('next'))
    if current_user():
        return redirect(next_url)
    if request.method == 'POST':
        identifier = request.form.get('username', '').strip().lower()
        password = request.form.get('password', '')
        with db() as con:
            user = con.execute(
                "SELECT * FROM users WHERE (LOWER(username)=? OR (email <> '' AND LOWER(email)=?)) AND active=1",
                (identifier, identifier),
            ).fetchone()
        if user and check_password_hash(user['password_hash'], password):
            session.clear()
            session.permanent = True
            session['user_id'] = user['id']
            session['display_name'] = user['display_name']
            session['role'] = user['role']
            get_csrf_token()
            flash(f"Welcome back, {user['display_name']}!", 'success')
            return redirect(next_url)
        flash('Invalid username or password.', 'error')
    return render_template('login.html', mode='login', next_url=request.values.get('next', ''))


@app.route('/register', methods=['GET', 'POST'])
def register():
    if not allow_signup():
        abort(404)
    if current_user():
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        display_name = request.form.get('display_name', '').strip()
        username = request.form.get('username', '').strip().lower()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        confirm = request.form.get('confirm_password', '')
        if not display_name or not username or not username.replace('_', '').replace('.', '').isalnum():
            flash('Enter a valid name and alphanumeric username.', 'error')
        elif not email or '@' not in email or '.' not in email.split('@')[-1]:
            flash('Enter a valid email address.', 'error')
        elif len(password) < 8:
            flash('Password must be at least 8 characters.', 'error')
        elif password != confirm:
            flash('Passwords do not match.', 'error')
        else:
            try:
                with db() as con:
                    cur = con.execute(
                        "INSERT INTO users(username,display_name,email,password_hash,role) VALUES(?,?,?,?,'employee')",
                        (username, display_name, email, generate_password_hash(password)),
                    )
                    new_id = cur.lastrowid
                    _add_notification(
                        con,
                        new_id,
                        'Welcome to xelp WorkTrack',
                        'Your account is ready. Remember to log your daily work update before your team reminder time.',
                        kind='success',
                        link=url_for('new_entry'),
                    )
                session.clear()
                session.permanent = True
                session['user_id'] = new_id
                session['display_name'] = display_name
                session['role'] = 'employee'
                get_csrf_token()
                flash('Account created! Welcome to WorkTrack.', 'success')
                return redirect(url_for('dashboard'))
            except DB_INTEGRITY_ERRORS:
                flash('That username is already taken.', 'error')
    return render_template('login.html', mode='register')


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


def _build_reset_email(display_name, reset_url):
    plain = (
        f"Hi {display_name},\n\n"
        "We received a request to reset your xelp WorkTrack password.\n\n"
        f"Click this link within 30 minutes to set a new password:\n{reset_url}\n\n"
        "If you did not request this, you can safely ignore this email.\n\n"
        "Thanks,\nxelp WorkTrack"
    )
    safe_name = xml_escape(display_name)
    safe_url = xml_escape(reset_url)
    html = (
        '<div style="font-family:Segoe UI,Arial,sans-serif;background:#eef7f4;padding:28px;">'
        '<div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #dbeae4;border-radius:14px;overflow:hidden;">'
        '<div style="background:#14966f;color:#ffffff;padding:18px 24px;font-size:18px;font-weight:700;">'
        '{xelp} WorkTrack · Password Reset'
        '</div>'
        '<div style="padding:24px;color:#182328;line-height:1.6;font-size:14px;">'
        f'<p style="margin:0 0 12px;">Hi <strong>{safe_name}</strong>,</p>'
        '<p style="margin:0 0 18px;">Click the button below to reset your password. This link expires in <strong>30 minutes</strong>.</p>'
        f'<p style="margin:0 0 22px;"><a href="{safe_url}" style="display:inline-block;background:#14966f;color:#ffffff;text-decoration:none;padding:12px 22px;border-radius:9px;font-weight:700;">Reset My Password →</a></p>'
        f'<p style="margin:0 0 8px;font-size:12px;color:#5d7076;">Direct link: <a href="{safe_url}" style="color:#14966f;">{safe_url}</a></p>'
        '<p style="margin:0;font-size:12px;color:#5d7076;">If you did not request this, you can safely ignore this email.</p>'
        '</div></div></div>'
    )
    return plain, html


@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if current_user():
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        _capture_app_url()
        identifier = request.form.get('identifier', '').strip().lower()
        if not identifier:
            flash('Enter your username or email address.', 'error')
            return render_template('login.html', mode='forgot')

        with db() as con:
            user = con.execute(
                'SELECT * FROM users WHERE active=1 AND (LOWER(username)=? OR LOWER(email)=?) LIMIT 1',
                (identifier, identifier),
            ).fetchone()
            if user:
                if _smtp_configured() and user['email']:
                    raw_token = secrets.token_urlsafe(32)
                    token_hash = hashlib.sha256(raw_token.encode('utf-8')).hexdigest()
                    expires_at = (datetime.utcnow() + timedelta(minutes=30)).isoformat()
                    con.execute('UPDATE password_resets SET used=1 WHERE user_id=? AND used=0', (user['id'],))
                    con.execute(
                        'INSERT INTO password_resets(user_id, token_hash, expires_at) VALUES(?,?,?)',
                        (user['id'], token_hash, expires_at),
                    )
                    reset_url = f"{_get_app_base_url(con)}/reset-password/{raw_token}"
                    plain, html = _build_reset_email(user['display_name'], reset_url)
                    ok, err = _send_smtp_mail(
                        user['email'],
                        'xelp WorkTrack - Reset Your Password',
                        plain,
                        html_body=html,
                    )
                    if ok:
                        flash('If an account matches that username or email, a password reset link has been sent to its email address.', 'success')
                    else:
                        flash(f'Could not send reset email ({err}). Your Workspace Admin has been notified.', 'error')
                        admins = con.execute("SELECT id FROM users WHERE role='admin' AND active=1").fetchall()
                        for a in admins:
                            _add_notification(
                                con,
                                a['id'],
                                'Password Reset Requested',
                                f"{user['display_name']} (@{user['username']}) requested a password reset (email delivery failed).",
                                kind='warning',
                                link=url_for('team'),
                            )
                else:
                    admins = con.execute("SELECT id FROM users WHERE role='admin' AND active=1").fetchall()
                    for a in admins:
                        _add_notification(
                            con,
                            a['id'],
                            'Password Reset Requested',
                            f"{user['display_name']} (@{user['username']}) requested a password reset.",
                            kind='warning',
                            link=url_for('team'),
                        )
                    flash(
                        'Password reset request sent to your Workspace Admin. (Admin can reset it in Team members, or configure SMTP for email reset links.)',
                        'success',
                    )
            else:
                flash('If an account matches that username or email, a password reset link has been sent.', 'success')
        return redirect(url_for('login'))
    return render_template('login.html', mode='forgot')


@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    if current_user():
        return redirect(url_for('dashboard'))
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    now_iso = datetime.utcnow().isoformat()
    with db() as con:
        row = con.execute(
            '''SELECT r.id AS reset_id, r.user_id, r.expires_at, u.username, u.display_name
               FROM password_resets r
               JOIN users u ON u.id = r.user_id
               WHERE r.token_hash=? AND r.used=0 AND u.active=1''',
            (token_hash,),
        ).fetchone()
        if not row or row['expires_at'] <= now_iso:
            flash('This password reset link is invalid or has expired. Please request a new one.', 'error')
            return redirect(url_for('forgot_password'))

        if request.method == 'POST':
            new_pw = request.form.get('password', '')
            confirm_pw = request.form.get('confirm_password', '')
            if len(new_pw) < 8:
                flash('Password must be at least 8 characters.', 'error')
                return render_template('login.html', mode='reset', reset_user=row)
            if new_pw != confirm_pw:
                flash('Passwords do not match.', 'error')
                return render_template('login.html', mode='reset', reset_user=row)
            con.execute('UPDATE users SET password_hash=? WHERE id=?', (generate_password_hash(new_pw), row['user_id']))
            con.execute('UPDATE password_resets SET used=1 WHERE user_id=?', (row['user_id'],))
            _add_notification(
                con,
                row['user_id'],
                'Password Reset Successful',
                'Your WorkTrack password was changed via reset link.',
                kind='success',
                link='/profile',
            )
            flash('Your password has been reset! Please sign in with your new password.', 'success')
            return redirect(url_for('login'))
    return render_template('login.html', mode='reset', reset_user=row)


@app.route('/dashboard')
@login_required
def dashboard():
    today_dt = date.today()
    today_str = today_dt.isoformat()
    week_start = (today_dt - timedelta(days=today_dt.weekday())).isoformat()
    seven_days_ago = (today_dt - timedelta(days=6)).isoformat()
    thirty_days_ago = (today_dt - timedelta(days=29)).isoformat()
    is_admin = session['role'] == 'admin'
    selected_project = request.args.get('project', '').strip()
    me = current_user()

    with db() as con:
        projects = _distinct_projects(con)
        clauses, base_args = [], []
        if not is_admin:
            clauses.append('user_id=?')
            base_args.append(session['user_id'])
        if selected_project:
            clauses.append('project=?')
            base_args.append(selected_project)
        scope = (' AND ' + ' AND '.join(clauses)) if clauses else ''
        args = tuple(base_args)

        totals = con.execute(
            f'''SELECT COUNT(*) entries, COALESCE(SUM(completed_count),0) completed,
                COALESCE(SUM(hours),0) hours FROM work_entries WHERE 1=1 {scope}''',
            args,
        ).fetchone()
        today_totals = con.execute(
            f'''SELECT COUNT(*) entries, COALESCE(SUM(completed_count),0) completed,
                COALESCE(SUM(hours),0) hours
                FROM work_entries WHERE work_date=? {scope}''',
            (today_str,) + args,
        ).fetchone()
        week_totals = con.execute(
            f'''SELECT COALESCE(SUM(completed_count),0) completed FROM work_entries
                WHERE work_date>=? {scope}''',
            (week_start,) + args,
        ).fetchone()

        join_clauses, join_args = [], []
        if not is_admin:
            join_clauses.append('e.user_id=?')
            join_args.append(session['user_id'])
        if selected_project:
            join_clauses.append('e.project=?')
            join_args.append(selected_project)
        join_scope = (' AND ' + ' AND '.join(join_clauses)) if join_clauses else ''

        recent = con.execute(
            f'''SELECT e.*,u.display_name,u.username FROM work_entries e JOIN users u ON u.id=e.user_id
                WHERE 1=1 {join_scope} ORDER BY work_date DESC,e.id DESC LIMIT 8''',
            tuple(join_args),
        ).fetchall()
        today_entries = con.execute(
            f'''SELECT e.*,u.display_name FROM work_entries e JOIN users u ON u.id=e.user_id
                WHERE e.work_date=? {join_scope} ORDER BY e.id DESC''',
            (today_str,) + tuple(join_args),
        ).fetchall()

        chart_rows = con.execute(
            f'''SELECT work_date, SUM(completed_count) total FROM work_entries
                WHERE work_date>=? {scope} GROUP BY work_date ORDER BY work_date''',
            (seven_days_ago,) + args,
        ).fetchall()
        heatmap_rows = con.execute(
            f'''SELECT work_date, SUM(completed_count) total FROM work_entries
                WHERE work_date>=? {scope} GROUP BY work_date ORDER BY work_date''',
            (thirty_days_ago,) + args,
        ).fetchall()
        task_breakdown = con.execute(
            f'''SELECT task_type, COUNT(*) entries, COALESCE(SUM(completed_count),0) completed
                FROM work_entries WHERE 1=1 {scope}
                GROUP BY task_type ORDER BY completed DESC, entries DESC LIMIT 5''',
            args,
        ).fetchall()
        project_breakdown = con.execute(
            f'''SELECT project, COUNT(*) entries, COALESCE(SUM(completed_count),0) completed
                FROM work_entries WHERE 1=1 {' AND user_id=?' if not is_admin else ''}
                GROUP BY project ORDER BY completed DESC, entries DESC LIMIT 5''',
            (() if is_admin else (session['user_id'],)),
        ).fetchall()

        team_stats, missed_today = [], []
        if is_admin:
            team_stats = con.execute(
                '''SELECT u.id, u.display_name, u.username, u.daily_target,
                          COUNT(e.id) entries,
                          COALESCE(SUM(e.completed_count), 0) total_completed,
                          COALESCE(SUM(CASE WHEN e.work_date=? THEN e.completed_count ELSE 0 END), 0) today_completed,
                          COALESCE(SUM(CASE WHEN e.work_date>=? THEN e.completed_count ELSE 0 END), 0) week_completed
                   FROM users u
                   LEFT JOIN work_entries e ON e.user_id=u.id
                   WHERE u.role='employee' AND u.active=1
                   GROUP BY u.id
                   ORDER BY total_completed DESC, u.display_name''',
                (today_str, week_start),
            ).fetchall()
            missed_today = con.execute(
                '''SELECT u.id, u.display_name, u.username
                   FROM users u
                   WHERE u.role='employee' AND u.active=1
                     AND NOT EXISTS (
                         SELECT 1 FROM work_entries e
                         WHERE e.user_id=u.id AND e.work_date=?
                     )
                   ORDER BY u.display_name''',
                (today_str,),
            ).fetchall()

        my_today = con.execute(
            'SELECT COALESCE(SUM(completed_count),0) completed, COALESCE(SUM(hours),0) hours FROM work_entries WHERE user_id=? AND work_date=?',
            (session['user_id'], today_str),
        ).fetchone()

    chart = {r['work_date']: r['total'] for r in chart_rows}
    chart_labels = [(today_dt - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    chart_values = [chart.get(d, 0) for d in chart_labels]

    heat_map = {r['work_date']: r['total'] for r in heatmap_rows}
    heat_max = max(heat_map.values(), default=0) or 1
    heatmap_days = []
    for i in range(29, -1, -1):
        d_obj = today_dt - timedelta(days=i)
        d_str = d_obj.isoformat()
        cnt = heat_map.get(d_str, 0)
        if cnt <= 0:
            lvl = 0
        elif cnt < heat_max * 0.25:
            lvl = 1
        elif cnt < heat_max * 0.55:
            lvl = 2
        elif cnt < heat_max * 0.85:
            lvl = 3
        else:
            lvl = 4
        heatmap_days.append({'date': d_str, 'label': d_obj.strftime('%d %b'), 'count': cnt, 'level': lvl})

    daily_target = me['daily_target'] or 500
    daily_hours_target = me['daily_hours_target'] or 8.0
    target_pct = min(100, round((my_today['completed'] / daily_target) * 100, 1)) if daily_target > 0 else 0
    hours_pct = min(100, round((my_today['hours'] / daily_hours_target) * 100, 1)) if daily_hours_target > 0 else 0

    max_task_total = max([r['completed'] for r in task_breakdown], default=1) or 1
    max_project_total = max([r['completed'] for r in project_breakdown], default=1) or 1
    max_team_total = max([r['total_completed'] for r in team_stats], default=1) or 1
    today_summary_text = _format_share_summary(
        today_entries if today_entries else recent,
        title=f"xelp WorkTrack — Daily Summary ({today_str})",
    )

    return render_template(
        'dashboard.html',
        totals=totals,
        today_totals=today_totals,
        week_totals=week_totals,
        recent=recent,
        projects=projects,
        selected_project=selected_project,
        chart_labels=chart_labels,
        chart_values=chart_values,
        heatmap_days=heatmap_days,
        task_breakdown=task_breakdown,
        max_task_total=max_task_total,
        project_breakdown=project_breakdown,
        max_project_total=max_project_total,
        team_stats=team_stats,
        max_team_total=max_team_total,
        missed_today=missed_today,
        my_today=my_today,
        daily_target=daily_target,
        daily_hours_target=daily_hours_target,
        target_pct=target_pct,
        hours_pct=hours_pct,
        today_summary_text=today_summary_text,
    )


@app.route('/api/task-types', methods=['POST'])
@login_required
def api_add_task_type():
    payload = request.get_json(silent=True) or request.form
    name = (payload.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'Enter a task type name.'}), 400
    if len(name) > 80:
        return jsonify({'error': 'Task type must be 80 characters or fewer.'}), 400
    with db() as con:
        _add_task_type(con, name)
        all_tasks = _get_task_types(con)
    return jsonify({'name': name, 'task_types': all_tasks})


@app.route('/entry/new', methods=['GET', 'POST'])
@login_required
def new_entry():
    with db() as con:
        projects = _distinct_projects(con)
        draft = None
        clone_id = request.args.get('clone', type=int)
        if request.method == 'GET' and clone_id:
            src = con.execute('SELECT * FROM work_entries WHERE id=?', (clone_id,)).fetchone()
            if src and (session['role'] == 'admin' or src['user_id'] == session['user_id']):
                draft = {
                    'work_date': date.today().isoformat(),
                    'project': src['project'],
                    'task_type': src['task_type'],
                    'custom_task_type': '',
                    'description': src['description'],
                    'start_count': '',
                    'end_count': '',
                    'manual_count': str(src['completed_count']) if src['start_count'] is None and src['end_count'] is None else '',
                    'hours': str(src['hours']) if src['hours'] is not None else '',
                    'status': src['status'],
                    'remarks': src['remarks'],
                }
        if request.method == 'POST':
            data, error = _parse_entry_form(request.form)
            if error:
                flash(error, 'error')
                return render_template('entry_form.html', entry=None, draft=data, projects=projects)
            _add_task_type(con, data['task_type'])
            con.execute(
                '''INSERT INTO work_entries(user_id,work_date,project,task_type,description,start_count,end_count,
                    completed_count,hours,status,remarks) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    session['user_id'],
                    data['work_date'],
                    data['project'],
                    data['task_type'],
                    data['description'],
                    data['start_count'],
                    data['end_count'],
                    data['completed_count'],
                    data['hours'],
                    data['status'],
                    data['remarks'],
                ),
            )
            flash(f"Work update saved! Completed count: {data['completed_count']:,}.", 'success')
            return redirect(url_for('history'))
    return render_template('entry_form.html', entry=None, draft=draft, projects=projects)


@app.route('/history')
@login_required
def history():
    is_admin = session['role'] == 'admin'
    where, args = _build_history_filters(request.args, is_admin, session['user_id'])
    has_filters = any(
        request.args.get(k, '').strip() for k in ('q', 'from', 'to', 'employee', 'task', 'status', 'project', 'review')
    )
    sort_key = request.args.get('sort', 'date_desc')
    if sort_key not in SORT_OPTIONS:
        sort_key = 'date_desc'
    order_sql = SORT_OPTIONS[sort_key]

    try:
        page = max(1, int(request.args.get('page', 1)))
    except ValueError:
        page = 1

    with db() as con:
        all_matching = con.execute(
            f'''SELECT e.*, u.display_name, u.username FROM work_entries e JOIN users u ON u.id=e.user_id
                {where} ORDER BY {order_sql}''',
            args,
        ).fetchall()
        total_unfiltered = (
            con.execute('SELECT COUNT(*) FROM work_entries').fetchone()[0]
            if is_admin
            else con.execute('SELECT COUNT(*) FROM work_entries WHERE user_id=?', (session['user_id'],)).fetchone()[0]
        )
        employees = (
            con.execute("SELECT id,display_name,username FROM users WHERE role='employee' AND active=1 ORDER BY display_name").fetchall()
            if is_admin
            else []
        )
        projects = _distinct_projects(con)
        matched_user = _resolve_matched_user(con, request.args, is_admin, session['user_id'])

    total_count = len(all_matching)
    total_pages = max(1, math.ceil(total_count / PAGE_SIZE))
    page = min(page, total_pages)
    offset = (page - 1) * PAGE_SIZE
    entries = all_matching[offset: offset + PAGE_SIZE]

    filtered_completed = sum(e['completed_count'] or 0 for e in all_matching)
    filtered_hours = sum(e['hours'] or 0 for e in all_matching)
    share_title = (
        f"xelp WorkTrack — {matched_user['user']['display_name']} (@{matched_user['user']['username']})"
        if matched_user
        else 'xelp WorkTrack — Work History Report'
    )
    share_text = _format_share_summary(all_matching, matched_user=matched_user, title=share_title)

    return render_template(
        'history.html',
        entries=entries,
        employees=employees,
        projects=projects,
        filters=request.args,
        sort_key=sort_key,
        page=page,
        total_pages=total_pages,
        total_matching=total_count,
        filtered_completed=filtered_completed,
        filtered_hours=filtered_hours,
        has_filters=has_filters,
        total_unfiltered=total_unfiltered,
        matched_user=matched_user,
        share_text=share_text,
        share_subject=share_title,
    )


@app.route('/entry/<int:entry_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_entry(entry_id):
    with db() as con:
        entry = con.execute('SELECT * FROM work_entries WHERE id=?', (entry_id,)).fetchone()
        if not entry:
            abort(404)
        if session['role'] != 'admin' and entry['user_id'] != session['user_id']:
            abort(403)
        projects = _distinct_projects(con)
        if request.method == 'POST':
            data, error = _parse_entry_form(request.form)
            if error:
                flash(error, 'error')
                return render_template('entry_form.html', entry=entry, draft=data, projects=projects)
            _add_task_type(con, data['task_type'])
            con.execute(
                '''UPDATE work_entries SET work_date=?,project=?,task_type=?,description=?,start_count=?,end_count=?,
                    completed_count=?,hours=?,status=?,remarks=?,updated_at=CURRENT_TIMESTAMP WHERE id=?''',
                (
                    data['work_date'],
                    data['project'],
                    data['task_type'],
                    data['description'],
                    data['start_count'],
                    data['end_count'],
                    data['completed_count'],
                    data['hours'],
                    data['status'],
                    data['remarks'],
                    entry_id,
                ),
            )
            flash('Work update saved.', 'success')
            return redirect(url_for('history'))
    return render_template('entry_form.html', entry=entry, draft=None, projects=projects)


@app.route('/entry/<int:entry_id>/review', methods=['POST'])
@login_required
@admin_required
def review_entry(entry_id):
    review_status = request.form.get('review_status', 'Pending').strip()
    review_note = request.form.get('review_note', '').strip()
    if review_status not in REVIEW_STATUSES:
        flash('Invalid review status.', 'error')
        return redirect(url_for('history'))
    with db() as con:
        entry = con.execute('SELECT id, user_id, project, work_date FROM work_entries WHERE id=?', (entry_id,)).fetchone()
        if not entry:
            abort(404)
        con.execute(
            'UPDATE work_entries SET review_status=?, review_note=?, updated_at=CURRENT_TIMESTAMP WHERE id=?',
            (review_status, review_note, entry_id),
        )
        _add_notification(
            con,
            entry['user_id'],
            f"Work update {review_status}",
            f"{entry['project']} ({entry['work_date']}) was marked {review_status}."
            + (f" Note: {review_note}" if review_note else ''),
            kind='success' if review_status == 'Approved' else 'warning',
            link=url_for('history'),
        )
    flash(f'Entry marked as {review_status}.', 'success')
    if request.form.get('next') == 'dashboard':
        return redirect(url_for('dashboard'))
    return redirect(url_for('history'))


@app.route('/entry/<int:entry_id>/delete', methods=['POST'])
@login_required
def delete_entry(entry_id):
    with db() as con:
        entry = con.execute('SELECT * FROM work_entries WHERE id=?', (entry_id,)).fetchone()
        if not entry:
            abort(404)
        if session['role'] != 'admin' and entry['user_id'] != session['user_id']:
            abort(403)
        con.execute('DELETE FROM work_entries WHERE id=?', (entry_id,))
    flash('Work update deleted.', 'success')
    if request.form.get('next') == 'dashboard':
        return redirect(url_for('dashboard'))
    return redirect(url_for('history'))


@app.route('/entries/bulk-delete', methods=['POST'])
@login_required
def bulk_delete_entries():
    raw_ids = request.form.getlist('entry_ids')
    ids = []
    for raw in raw_ids:
        try:
            ids.append(int(raw))
        except ValueError:
            continue
    if not ids:
        flash('No work updates selected.', 'error')
        return redirect(url_for('history'))
    placeholders = ','.join('?' for _ in ids)
    with db() as con:
        if session['role'] == 'admin':
            cur = con.execute(f'DELETE FROM work_entries WHERE id IN ({placeholders})', ids)
        else:
            cur = con.execute(
                f'DELETE FROM work_entries WHERE id IN ({placeholders}) AND user_id=?',
                ids + [session['user_id']],
            )
    flash(f'{cur.rowcount} work update(s) deleted.', 'success')
    return redirect(url_for('history'))


@app.route('/team')
@login_required
@admin_required
def team():
    with db() as con:
        members = con.execute(
            '''SELECT u.id,u.username,u.display_name,u.email,u.role,u.active,u.daily_target,u.daily_hours_target,u.created_at,
                COUNT(e.id) entries, COALESCE(SUM(e.completed_count),0) completed
                FROM users u LEFT JOIN work_entries e ON e.user_id=u.id
                GROUP BY u.id ORDER BY u.role,u.display_name'''
        ).fetchall()
    return render_template('team.html', members=members)


@app.route('/team/add', methods=['POST'])
@login_required
@admin_required
def add_member():
    username = request.form.get('username', '').strip().lower()
    name = request.form.get('display_name', '').strip()
    email = request.form.get('email', '').strip().lower()
    password = request.form.get('password', '')
    if not username or not name or len(password) < 8:
        flash('Enter a username, display name and password (at least 8 characters).', 'error')
    elif email and ('@' not in email or '.' not in email.split('@')[-1]):
        flash('Enter a valid email address.', 'error')
    else:
        try:
            with db() as con:
                con.execute(
                    "INSERT INTO users(username,display_name,email,password_hash,role) VALUES(?,?,?,?,'employee')",
                    (username, name, email, generate_password_hash(password)),
                )
            flash(f'Team member "{name}" added.', 'success')
        except DB_INTEGRITY_ERRORS:
            flash('That username already exists.', 'error')
    return redirect(url_for('team'))


@app.route('/team/<int:user_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_member(user_id):
    with db() as con:
        user = con.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
        if user and user['role'] == 'employee':
            new_state = 0 if user['active'] else 1
            con.execute('UPDATE users SET active=? WHERE id=?', (new_state, user_id))
            flash(f"{user['display_name']} {'activated' if new_state else 'deactivated'}.", 'success')
    return redirect(url_for('team'))


@app.route('/team/<int:user_id>/target', methods=['POST'])
@login_required
@admin_required
def update_member_target(user_id):
    try:
        daily_target = int(request.form.get('daily_target', 500))
        daily_hours = float(request.form.get('daily_hours_target', 8))
        if daily_target < 0 or daily_hours < 0 or daily_hours > 24:
            raise ValueError()
    except ValueError:
        flash('Enter a valid target count and hours (0–24).', 'error')
        return redirect(url_for('team'))
    with db() as con:
        user = con.execute('SELECT display_name FROM users WHERE id=?', (user_id,)).fetchone()
        if not user:
            abort(404)
        con.execute(
            'UPDATE users SET daily_target=?, daily_hours_target=? WHERE id=?',
            (daily_target, daily_hours, user_id),
        )
        flash(f"Daily target updated for {user['display_name']}.", 'success')
    return redirect(url_for('team'))


@app.route('/team/<int:user_id>/reset-password', methods=['POST'])
@login_required
@admin_required
def reset_member_password(user_id):
    new_password = request.form.get('new_password', '')
    if len(new_password) < 8:
        flash('New password must be at least 8 characters.', 'error')
        return redirect(url_for('team'))
    with db() as con:
        user = con.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
        if not user:
            abort(404)
        con.execute('UPDATE users SET password_hash=? WHERE id=?', (generate_password_hash(new_password), user_id))
        flash(f"Password updated for {user['display_name']}.", 'success')
    return redirect(url_for('team'))


@app.route('/team/<int:user_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_member(user_id):
    with db() as con:
        user = con.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
        if not user:
            abort(404)
        if user['role'] != 'employee' or user['id'] == session['user_id']:
            flash('Admin accounts cannot be deleted.', 'error')
            return redirect(url_for('team'))
        con.execute('DELETE FROM work_entries WHERE user_id=?', (user_id,))
        con.execute('DELETE FROM users WHERE id=?', (user_id,))
    flash(f"Team member \"{user['display_name']}\" deleted.", 'success')
    return redirect(url_for('team'))


@app.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    user = current_user()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'update_profile':
            display_name = request.form.get('display_name', '').strip()
            email = request.form.get('email', '').strip().lower()
            try:
                daily_target = int(request.form.get('daily_target', user['daily_target'] or 500))
                daily_hours = float(request.form.get('daily_hours_target', user['daily_hours_target'] or 8.0))
                if not display_name or daily_target < 0 or daily_hours < 0 or daily_hours > 24:
                    raise ValueError()
                if email and ('@' not in email or '.' not in email.split('@')[-1]):
                    raise ValueError()
            except ValueError:
                flash('Enter a valid display name, email, and daily target values.', 'error')
                return redirect(url_for('profile'))
            with db() as con:
                con.execute(
                    'UPDATE users SET display_name=?, email=?, daily_target=?, daily_hours_target=? WHERE id=?',
                    (display_name, email, daily_target, daily_hours, user['id']),
                )
            session['display_name'] = display_name
            flash('Profile details updated.', 'success')
        elif action == 'change_password':
            current_pw = request.form.get('current_password', '')
            new_pw = request.form.get('new_password', '')
            confirm_pw = request.form.get('confirm_password', '')
            if not check_password_hash(user['password_hash'], current_pw):
                flash('Current password is incorrect.', 'error')
            elif len(new_pw) < 8:
                flash('New password must be at least 8 characters.', 'error')
            elif new_pw != confirm_pw:
                flash('New passwords do not match.', 'error')
            else:
                with db() as con:
                    con.execute('UPDATE users SET password_hash=? WHERE id=?', (generate_password_hash(new_pw), user['id']))
                flash('Your password has been updated.', 'success')
        return redirect(url_for('profile'))

    with db() as con:
        stats = con.execute(
            '''SELECT COUNT(*) entries, COALESCE(SUM(completed_count),0) completed,
                      COALESCE(SUM(hours),0) hours
               FROM work_entries WHERE user_id=?''',
            (user['id'],),
        ).fetchone()
    return render_template('profile.html', user=user, stats=stats)


@app.route('/export.csv')
@login_required
def export_csv():
    is_admin = session['role'] == 'admin'
    where, args = _build_history_filters(request.args, is_admin, session['user_id'])
    with db() as con:
        rows = con.execute(
            f'''SELECT e.work_date,u.display_name,e.project,e.task_type,e.description,e.start_count,e.end_count,
                e.completed_count,e.hours,e.status,e.review_status,e.review_note,e.remarks
                FROM work_entries e JOIN users u ON u.id=e.user_id
                {where} ORDER BY e.work_date DESC,e.id DESC''',
            args,
        ).fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Date', 'Employee', 'Project', 'Task', 'Description', 'Starting Count',
        'Ending Count', 'Completed', 'Hours', 'Status', 'Review Status', 'Review Note', 'Remarks',
    ])
    for row in rows:
        writer.writerow(list(row))
    return Response(
        '\ufeff' + output.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': 'attachment; filename=worktrack-report.csv'},
    )


@app.route('/export.xlsx')
@login_required
def export_xlsx():
    is_admin = session['role'] == 'admin'
    where, args = _build_history_filters(request.args, is_admin, session['user_id'])
    with db() as con:
        rows = con.execute(
            f'''SELECT e.work_date,u.display_name,e.project,e.task_type,e.description,e.start_count,e.end_count,
                e.completed_count,e.hours,e.status,e.review_status,e.review_note,e.remarks
                FROM work_entries e JOIN users u ON u.id=e.user_id
                {where} ORDER BY e.work_date DESC,e.id DESC''',
            args,
        ).fetchall()
    headers = [
        'Date', 'Employee', 'Project', 'Task', 'Description', 'Starting Count',
        'Ending Count', 'Completed', 'Hours', 'Status', 'Review Status', 'Review Note', 'Remarks',
    ]
    xlsx_bytes = _build_xlsx(headers, [list(r) for r in rows])
    return Response(
        xlsx_bytes,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': 'attachment; filename=worktrack-report.xlsx'},
    )


@app.route('/export.pdf')
@login_required
def export_pdf():
    is_admin = session['role'] == 'admin'
    where, args = _build_history_filters(request.args, is_admin, session['user_id'])
    sort_key = request.args.get('sort', 'date_desc')
    order_sql = SORT_OPTIONS.get(sort_key, SORT_OPTIONS['date_desc'])
    with db() as con:
        entries = con.execute(
            f'''SELECT e.*, u.display_name, u.username FROM work_entries e JOIN users u ON u.id=e.user_id
                {where} ORDER BY {order_sql}''',
            args,
        ).fetchall()
        matched_user = _resolve_matched_user(con, request.args, is_admin, session['user_id'])
    title = (
        f"xelp WorkTrack - {matched_user['user']['display_name']} (@{matched_user['user']['username']})"
        if matched_user
        else 'xelp WorkTrack - Work Report'
    )
    pdf_bytes = _build_pdf(entries, matched_user=matched_user, title=title)
    disp = 'inline' if request.args.get('inline') == '1' else 'attachment'
    return Response(
        pdf_bytes,
        mimetype='application/pdf',
        headers={'Content-Disposition': f'{disp}; filename=worktrack-report.pdf'},
    )


def _add_notification(con, user_id, title, message, kind='info', link=''):
    con.execute(
        'INSERT INTO notifications(user_id, title, message, kind, link) VALUES(?,?,?,?,?)',
        (user_id, title, message, kind, link),
    )


def _send_smtp_mail(to_email, subject, body, pdf_bytes=None, pdf_filename='worktrack-report.pdf', html_body=None):
    cfg = _get_smtp_config()
    if not cfg:
        return False, 'SMTP email server is not configured yet.'
    smtp_host = cfg['host']
    smtp_port = cfg['port']
    smtp_user = cfg['user']
    smtp_pass = cfg['pass']
    smtp_from = cfg['from']

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = smtp_from
    msg['To'] = to_email
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype='html')
    if pdf_bytes:
        msg.add_attachment(pdf_bytes, maintype='application', subtype='pdf', filename=pdf_filename)

    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as server:
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                server.starttls()
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        return True, None
    except Exception as exc:
        return False, str(exc)


def _build_reminder_email(display_name, today_str, login_url):
    plain = (
        f"Hi {display_name},\n\n"
        f"This is your daily reminder to submit your work update on xelp WorkTrack for {today_str}.\n\n"
        f"Click here to sign in and log your work:\n{login_url}\n\n"
        "Thanks,\nxelp WorkTrack"
    )
    safe_name = xml_escape(display_name)
    safe_date = xml_escape(today_str)
    safe_url = xml_escape(login_url)
    html = (
        '<div style="font-family:Segoe UI,Arial,sans-serif;background:#eef7f4;padding:28px;">'
        '<div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #dbeae4;border-radius:14px;overflow:hidden;">'
        '<div style="background:#14966f;color:#ffffff;padding:18px 24px;font-size:18px;font-weight:700;">'
        '{xelp} WorkTrack · Daily Work Reminder'
        '</div>'
        '<div style="padding:24px;color:#182328;line-height:1.6;font-size:14px;">'
        f'<p style="margin:0 0 12px;">Hi <strong>{safe_name}</strong>,</p>'
        f'<p style="margin:0 0 18px;">Reminder to submit your daily work update for <strong>{safe_date}</strong>.</p>'
        f'<p style="margin:0 0 22px;"><a href="{safe_url}" style="display:inline-block;background:#14966f;color:#ffffff;text-decoration:none;padding:12px 22px;border-radius:9px;font-weight:700;">Sign In &amp; Add Work Update →</a></p>'
        f'<p style="margin:0;font-size:12px;color:#5d7076;">Direct link: <a href="{safe_url}" style="color:#14966f;">{safe_url}</a></p>'
        '</div></div></div>'
    )
    return plain, html


def _execute_reminders(target_date=None, user_ids=None, ignore_existing_entries=False):
    today_str = target_date or date.today().isoformat()
    notified = 0
    emailed = 0
    with db() as con:
        base_url = _get_app_base_url(con)
        login_url = f"{base_url}/login?next=/entry/new"
        if user_ids:
            placeholders = ','.join('?' for _ in user_ids)
            query = f'SELECT id, display_name, username, email FROM users WHERE active=1 AND id IN ({placeholders})'
            targets = con.execute(query, list(user_ids)).fetchall()
        else:
            targets = con.execute(
                '''SELECT id, display_name, username, email
                   FROM users
                   WHERE role='employee' AND active=1
                     AND personal_reminder_enabled=1
                     AND TRIM(COALESCE(personal_reminder_time, ''))=''
                     AND NOT EXISTS (
                         SELECT 1 FROM work_entries e
                         WHERE e.user_id=users.id AND e.work_date=?
                     )''',
                (today_str,),
            ).fetchall()

        for u in targets:
            if not ignore_existing_entries and user_ids:
                has_entry = con.execute(
                    'SELECT 1 FROM work_entries WHERE user_id=? AND work_date=? LIMIT 1',
                    (u['id'], today_str),
                ).fetchone()
                if has_entry:
                    continue
            _add_notification(
                con,
                u['id'],
                'Daily Work Update Reminder',
                f"Hi {u['display_name']}, please log your daily work update for {today_str}.",
                kind='warning',
                link='/entry/new',
            )
            notified += 1
            if u['email'] and _smtp_configured():
                plain, html = _build_reminder_email(u['display_name'], today_str, login_url)
                ok, _ = _send_smtp_mail(
                    u['email'],
                    f'xelp WorkTrack Reminder - Log Daily Work ({today_str})',
                    plain,
                    html_body=html,
                )
                if ok:
                    emailed += 1
            con.execute('UPDATE users SET last_reminded_date=? WHERE id=?', (today_str, u['id']))

        if not user_ids:
            con.execute('UPDATE digest_settings SET last_reminder_date=? WHERE id=1', (today_str,))
    return notified, emailed


def _execute_digest(target_date=None):
    today_str = target_date or date.today().isoformat()
    notified = 0
    emailed = 0
    with db() as con:
        settings = con.execute('SELECT * FROM digest_settings WHERE id=1').fetchone()
        entries = con.execute(
            '''SELECT e.*, u.display_name, u.username
               FROM work_entries e JOIN users u ON u.id=e.user_id
               WHERE e.work_date=? ORDER BY e.id DESC''',
            (today_str,),
        ).fetchall()
        total_completed = sum(e['completed_count'] or 0 for e in entries)
        total_hours = sum(e['hours'] or 0 for e in entries)
        pdf_bytes = _build_pdf(entries, title=f'xelp WorkTrack - Daily Digest ({today_str})')
        admins = con.execute("SELECT id, email FROM users WHERE role='admin' AND active=1").fetchall()
        for a in admins:
            _add_notification(
                con,
                a['id'],
                f'Daily Digest Ready ({today_str})',
                f"{len(entries)} update(s) logged today · {total_completed:,} completed · {total_hours:.1f} hrs.",
                kind='info',
                link=f'/export.pdf?from={today_str}&to={today_str}&inline=1',
            )
            notified += 1
        recipients = set()
        if settings and settings['digest_email']:
            recipients.add(settings['digest_email'].strip())
        for a in admins:
            if a['email']:
                recipients.add(a['email'].strip())
        if _smtp_configured() and recipients:
            body = (
                f"xelp WorkTrack Daily Digest for {today_str}\n\n"
                f"Updates logged: {len(entries)}\n"
                f"Total completed: {total_completed:,}\n"
                f"Total hours: {total_hours:.1f} hrs\n\n"
                "Please find the attached Daily Summary PDF."
            )
            for addr in recipients:
                ok, _ = _send_smtp_mail(
                    addr,
                    f'xelp WorkTrack Daily Digest - {today_str}',
                    body,
                    pdf_bytes=pdf_bytes,
                    pdf_filename=f'worktrack-digest-{today_str}.pdf',
                )
                if ok:
                    emailed += 1
        con.execute('UPDATE digest_settings SET last_digest_date=? WHERE id=1', (today_str,))
    return notified, emailed


def _compute_timesheet(con, month_str, is_admin, user_id, filter_emp_id=''):
    try:
        year, mon = map(int, month_str.split('-'))
        last_day = calendar.monthrange(year, mon)[1]
        month_start = date(year, mon, 1)
        month_end = date(year, mon, last_day)
    except (ValueError, TypeError):
        today_dt = date.today()
        year, mon = today_dt.year, today_dt.month
        month_str = today_dt.strftime('%Y-%m')
        last_day = calendar.monthrange(year, mon)[1]
        month_start = date(year, mon, 1)
        month_end = date(year, mon, last_day)

    today_dt = date.today()
    cutoff_end = min(month_end, today_dt)
    elapsed_weekdays = []
    if cutoff_end >= month_start:
        cur = month_start
        while cur <= cutoff_end:
            if cur.weekday() < 5:
                elapsed_weekdays.append(cur.isoformat())
            cur += timedelta(days=1)

    user_clauses = ['active=1']
    user_args = []
    if not is_admin:
        user_clauses.append('id=?')
        user_args.append(user_id)
    elif filter_emp_id:
        user_clauses.append('id=?')
        user_args.append(filter_emp_id)
    else:
        user_clauses.append("role='employee'")

    users = con.execute(
        f"SELECT id, username, display_name, email, role, daily_target, daily_hours_target FROM users WHERE {' AND '.join(user_clauses)} ORDER BY display_name",
        user_args,
    ).fetchall()

    rows = []
    for u in users:
        entries = con.execute(
            '''SELECT work_date, completed_count, COALESCE(hours, 0) hrs, status
               FROM work_entries
               WHERE user_id=? AND work_date>=? AND work_date<=?''',
            (u['id'], month_start.isoformat(), month_end.isoformat()),
        ).fetchall()
        by_day = {}
        total_completed = 0
        total_hours = 0.0
        for e in entries:
            d = e['work_date']
            info = by_day.setdefault(d, {'completed': 0, 'hours': 0.0, 'leave': False, 'worked': False})
            info['completed'] += e['completed_count'] or 0
            info['hours'] += e['hrs'] or 0.0
            if e['status'] == 'On Leave':
                info['leave'] = True
            else:
                info['worked'] = True
            total_completed += e['completed_count'] or 0
            total_hours += e['hrs'] or 0.0

        working_days = sum(1 for v in by_day.values() if v['worked'])
        leave_days = sum(1 for v in by_day.values() if v['leave'] and not v['worked'])
        missed_days = sum(1 for d in elapsed_weekdays if d not in by_day)

        day_cells = []
        for day_num in range(1, last_day + 1):
            d_obj = date(year, mon, day_num)
            d_str = d_obj.isoformat()
            info = by_day.get(d_str)
            if info and info['worked']:
                st = 'worked'
            elif info and info['leave']:
                st = 'leave'
            elif d_obj > today_dt:
                st = 'future'
            elif d_obj.weekday() >= 5:
                st = 'weekend'
            else:
                st = 'missed'
            day_cells.append({
                'day': day_num,
                'date': d_str,
                'status': st,
                'completed': info['completed'] if info else 0,
                'hours': round(info['hours'], 2) if info else 0.0,
            })

        rows.append({
            'user': u,
            'working_days': working_days,
            'leave_days': leave_days,
            'missed_days': missed_days,
            'total_entries': len(entries),
            'total_completed': total_completed,
            'total_hours': round(total_hours, 2),
            'avg_completed': round(total_completed / working_days, 1) if working_days else 0.0,
            'avg_hours': round(total_hours / working_days, 2) if working_days else 0.0,
            'day_cells': day_cells,
        })

    return month_str, month_start.strftime('%B %Y'), len(elapsed_weekdays), rows


def _build_timesheet_pdf(month_label, elapsed_weekdays, rows):
    W, H = 842, 595
    ML, MR = 30, 812
    cols = [
        ('Employee', 150),
        ('Username', 100),
        ('Working Days', 82),
        ('On Leave', 72),
        ('Missed Days', 80),
        ('Entries', 64),
        ('Total Output', 86),
        ('Total Hours', 78),
        ('Daily Avg', 70),
    ]
    cmds = []
    cmds.append('0.078 0.588 0.435 rg')
    cmds.append(f'{ML} {H - 68} {MR - ML} 40 re f')
    cmds.append('1 1 1 rg')
    cmds.append(f'BT /F2 15 Tf {ML + 14} {H - 45} Td ({_pdf_safe("xelp WorkTrack - Monthly Attendance & Timesheet (" + month_label + ")")}) Tj ET')
    cmds.append(f'BT /F1 9 Tf {MR - 145} {H - 45} Td (Elapsed Workdays: {elapsed_weekdays}) Tj ET')

    y = H - 86
    cmds.append('0.925 0.969 0.957 rg')
    cmds.append(f'{ML} {y - 18} {MR - ML} 22 re f')
    cmds.append('0.365 0.439 0.463 rg')
    x = ML + 6
    for cname, cwidth in cols:
        cmds.append(f'BT /F2 8.5 Tf {x} {y - 10} Td ({_pdf_safe(cname.upper())}) Tj ET')
        x += cwidth
    y -= 22

    for idx, r in enumerate(rows):
        u = r['user']
        row_h = 26
        if idx % 2 == 1:
            cmds.append('0.980 0.992 0.988 rg')
            cmds.append(f'{ML} {y - row_h} {MR - ML} {row_h} re f')
        cmds.append('0.88 0.92 0.90 RG 0.5 w')
        cmds.append(f'{ML} {y - row_h} m {MR} {y - row_h} l S')

        vals = [
            _pdf_clip(u['display_name'], 24),
            '@' + _pdf_clip(u['username'], 16),
            str(r['working_days']),
            str(r['leave_days']),
            str(r['missed_days']),
            str(r['total_entries']),
            f"{r['total_completed']:,}",
            f"{r['total_hours']:.1f}h",
            f"{r['avg_hours']:.1f}h/d",
        ]
        x = ML + 6
        for c_idx, (val, (_, cwidth)) in enumerate(zip(vals, cols)):
            if c_idx == 6:
                cmds.append('0.078 0.588 0.435 rg')
                font = '/F2'
            elif c_idx == 4 and r['missed_days'] > 0:
                cmds.append('0.85 0.25 0.25 rg')
                font = '/F2'
            else:
                cmds.append('0.094 0.137 0.157 rg')
                font = '/F2' if c_idx == 0 else '/F1'
            cmds.append(f'BT {font} 9 Tf {x} {y - 14} Td ({_pdf_safe(val)}) Tj ET')
            x += cwidth
        y -= row_h

    cmds.append('0.45 0.52 0.54 rg')
    cmds.append(f'BT /F1 8 Tf {ML} 22 Td (xelp WorkTrack · Monthly Attendance & Timesheet) Tj ET')

    stream_data = zlib.compress('\n'.join(cmds).encode('latin-1', 'replace'))
    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [5 0 R] /Count 1 >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>',
        f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W} {H}] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents 6 0 R >>'.encode('ascii'),
        f'<< /Length {len(stream_data)} /Filter /FlateDecode >>\nstream\n'.encode('ascii') + stream_data + b'\nendstream',
    ]
    out = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets = [0]
    for obj_id, body in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f'{obj_id} 0 obj\n'.encode('ascii'))
        out.extend(body)
        out.extend(b'\nendobj\n')
    xref_pos = len(out)
    out.extend(f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode('ascii'))
    for off in offsets[1:]:
        out.extend(f'{off:010d} 00000 n \n'.encode('ascii'))
    out.extend(f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode('ascii'))
    return bytes(out)


@app.route('/api/send-email', methods=['POST'])
@login_required
def api_send_email():
    if not _smtp_configured():
        return jsonify({'error': 'SMTP email server is not configured in .env.'}), 400
    payload = request.get_json(silent=True) or {}
    to_email = (payload.get('to') or '').strip()
    subject = (payload.get('subject') or 'xelp WorkTrack Report').strip()
    body = (payload.get('body') or 'Please find the attached WorkTrack PDF report.').strip()
    filters = payload.get('filters') or {}
    if '@' not in to_email or '.' not in to_email.split('@')[-1]:
        return jsonify({'error': 'Enter a valid recipient email address.'}), 400

    is_admin = session['role'] == 'admin'
    where, args = _build_history_filters(filters, is_admin, session['user_id'])
    sort_key = filters.get('sort', 'date_desc') if isinstance(filters, dict) else 'date_desc'
    order_sql = SORT_OPTIONS.get(sort_key, SORT_OPTIONS['date_desc'])
    with db() as con:
        entries = con.execute(
            f'''SELECT e.*, u.display_name, u.username FROM work_entries e JOIN users u ON u.id=e.user_id
                {where} ORDER BY {order_sql}''',
            args,
        ).fetchall()
        matched_user = _resolve_matched_user(con, filters, is_admin, session['user_id'])

    title = (
        f"xelp WorkTrack - {matched_user['user']['display_name']} (@{matched_user['user']['username']})"
        if matched_user
        else 'xelp WorkTrack - Work Report'
    )
    pdf_bytes = _build_pdf(entries, matched_user=matched_user, title=title)
    ok, err = _send_smtp_mail(to_email, subject, body, pdf_bytes=pdf_bytes)
    if not ok:
        return jsonify({'error': f'Failed to send email: {err}'}), 500
    return jsonify({'ok': True, 'message': f'PDF report emailed to {to_email}!'})


@app.route('/notifications')
@login_required
def notifications():
    _capture_app_url()
    with db() as con:
        items = con.execute(
            'SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 50',
            (session['user_id'],),
        ).fetchall()
        settings = con.execute('SELECT * FROM digest_settings WHERE id=1').fetchone()
        me = con.execute('SELECT * FROM users WHERE id=?', (session['user_id'],)).fetchone()
        base_url = _get_app_base_url(con)
    return render_template(
        'notifications.html',
        items=items,
        settings=settings,
        me=me,
        login_link=f'{base_url}/login?next=/entry/new',
    )


@app.route('/notifications/personal', methods=['POST'])
@login_required
def update_personal_reminder():
    _capture_app_url()
    email = request.form.get('email', '').strip().lower()
    enabled = 1 if request.form.get('personal_reminder_enabled') == '1' else 0
    reminder_time = request.form.get('personal_reminder_time', '').strip()
    if email and ('@' not in email or '.' not in email.split('@')[-1]):
        flash('Enter a valid email address.', 'error')
        return redirect(url_for('notifications'))
    if reminder_time:
        try:
            datetime.strptime(reminder_time, '%H:%M')
        except ValueError:
            flash('Enter a valid HH:MM reminder time.', 'error')
            return redirect(url_for('notifications'))
    with db() as con:
        con.execute(
            'UPDATE users SET email=?, personal_reminder_enabled=?, personal_reminder_time=? WHERE id=?',
            (email, enabled, reminder_time, session['user_id']),
        )
    flash(
        f"Personal daily reminder saved ({reminder_time or 'Team default time'}) for {email or 'in-app alerts'}.",
        'success',
    )
    return redirect(url_for('notifications'))


@app.route('/notifications/test-me', methods=['POST'])
@login_required
def test_personal_reminder():
    _capture_app_url()
    me = current_user()
    if not me or not me['email']:
        flash('Save your email address first before sending a test email.', 'error')
        return redirect(url_for('notifications'))
    today_str = date.today().isoformat()
    with db() as con:
        login_url = f"{_get_app_base_url(con)}/login?next=/entry/new"
        _add_notification(
            con,
            me['id'],
            'Test Daily Work Reminder',
            f"Reminder preview for {today_str}. Click Open to log work.",
            kind='warning',
            link='/entry/new',
        )
    if not _smtp_configured():
        flash('In-app reminder created! To receive real emails in your inbox, configure SMTP Email Delivery below (e.g. Gmail + App Password).', 'error')
        return redirect(url_for('notifications'))
    plain, html = _build_reminder_email(me['display_name'], today_str, login_url)
    ok, err = _send_smtp_mail(
        me['email'],
        f'xelp WorkTrack Reminder - Log Daily Work ({today_str})',
        plain,
        html_body=html,
    )
    if ok:
        flash(f"Reminder email sent to {me['email']} with direct login link!", 'success')
    else:
        flash(f'Could not send email: {err}', 'error')
    return redirect(url_for('notifications'))


@app.route('/digest/smtp', methods=['POST'])
@login_required
@admin_required
def update_smtp_settings():
    smtp_host = request.form.get('smtp_host', 'smtp.gmail.com').strip()
    smtp_user = request.form.get('smtp_user', '').strip()
    smtp_pass = request.form.get('smtp_pass', '').strip()
    smtp_from = request.form.get('smtp_from', '').strip() or smtp_user
    try:
        smtp_port = int(request.form.get('smtp_port', '587'))
    except ValueError:
        smtp_port = 587
    with db() as con:
        existing = con.execute('SELECT smtp_pass FROM digest_settings WHERE id=1').fetchone()
        final_pass = smtp_pass if smtp_pass else (existing['smtp_pass'] if existing else '')
        con.execute(
            '''UPDATE digest_settings
               SET smtp_host=?, smtp_port=?, smtp_user=?, smtp_pass=?, smtp_from=?
               WHERE id=1''',
            (smtp_host, smtp_port, smtp_user, final_pass, smtp_from),
        )
    flash('SMTP email server settings saved!', 'success')
    return redirect(url_for('notifications'))


@app.route('/notifications/read', methods=['POST'])
@login_required
def mark_notifications_read():
    notif_id = request.form.get('id', type=int)
    with db() as con:
        if notif_id:
            con.execute('UPDATE notifications SET is_read=1 WHERE id=? AND user_id=?', (notif_id, session['user_id']))
        else:
            con.execute('UPDATE notifications SET is_read=1 WHERE user_id=?', (session['user_id'],))
    flash('Notifications marked as read.', 'success')
    return redirect(url_for('notifications'))


@app.route('/digest/settings', methods=['POST'])
@login_required
@admin_required
def update_digest_settings():
    reminder_enabled = 1 if request.form.get('reminder_enabled') == '1' else 0
    digest_enabled = 1 if request.form.get('digest_enabled') == '1' else 0
    skip_weekends = 1 if request.form.get('skip_weekends') == '1' else 0
    reminder_time = request.form.get('reminder_time', '19:00').strip()
    digest_time = request.form.get('digest_time', '20:00').strip()
    digest_email = request.form.get('digest_email', '').strip().lower()
    try:
        datetime.strptime(reminder_time, '%H:%M')
        datetime.strptime(digest_time, '%H:%M')
    except ValueError:
        flash('Enter valid HH:MM times for reminders and digest.', 'error')
        return redirect(url_for('notifications'))
    with db() as con:
        con.execute(
            '''UPDATE digest_settings
               SET reminder_enabled=?, reminder_time=?, digest_enabled=?, digest_time=?, digest_email=?, skip_weekends=?
               WHERE id=1''',
            (reminder_enabled, reminder_time, digest_enabled, digest_time, digest_email, skip_weekends),
        )
    flash(f'Schedule saved (Reminder: {reminder_time}, Digest: {digest_time}).', 'success')
    return redirect(url_for('notifications'))


@app.route('/digest/run', methods=['POST'])
@login_required
@admin_required
def run_digest_now():
    job = request.form.get('job', 'both')
    msgs = []
    if job in ('reminder', 'both'):
        n, e = _execute_reminders()
        msgs.append(f'Reminders: {n} notified, {e} emailed')
    if job in ('digest', 'both'):
        n, e = _execute_digest()
        msgs.append(f'Digest: {n} admin notified, {e} emailed')
    flash(' | '.join(msgs) if msgs else 'Done.', 'success')
    return redirect(url_for('notifications'))


@app.route('/timesheet')
@login_required
def timesheet():
    is_admin = session['role'] == 'admin'
    month_str = request.args.get('month', date.today().strftime('%Y-%m')).strip()
    emp_id = request.args.get('employee', '').strip()
    with db() as con:
        month_str, month_label, elapsed_weekdays, rows = _compute_timesheet(
            con, month_str, is_admin, session['user_id'], emp_id
        )
        employees = (
            con.execute("SELECT id, display_name, username FROM users WHERE role='employee' AND active=1 ORDER BY display_name").fetchall()
            if is_admin
            else []
        )
    return render_template(
        'timesheet.html',
        month=month_str,
        month_label=month_label,
        elapsed_weekdays=elapsed_weekdays,
        rows=rows,
        employees=employees,
        selected_employee=emp_id,
    )


@app.route('/timesheet/export.xlsx')
@login_required
def timesheet_export_xlsx():
    is_admin = session['role'] == 'admin'
    month_str = request.args.get('month', date.today().strftime('%Y-%m')).strip()
    emp_id = request.args.get('employee', '').strip()
    with db() as con:
        month_str, month_label, _, rows = _compute_timesheet(con, month_str, is_admin, session['user_id'], emp_id)
    headers = [
        'Month', 'Employee', 'Username', 'Working Days', 'On Leave Days',
        'Missed Weekdays', 'Total Entries', 'Total Completed', 'Total Hours', 'Avg Output/Day', 'Avg Hours/Day',
    ]
    data_rows = [
        [
            month_label,
            r['user']['display_name'],
            '@' + r['user']['username'],
            r['working_days'],
            r['leave_days'],
            r['missed_days'],
            r['total_entries'],
            r['total_completed'],
            r['total_hours'],
            r['avg_completed'],
            r['avg_hours'],
        ]
        for r in rows
    ]
    xlsx_bytes = _build_xlsx(headers, data_rows)
    return Response(
        xlsx_bytes,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename=worktrack-timesheet-{month_str}.xlsx'},
    )


@app.route('/timesheet/export.pdf')
@login_required
def timesheet_export_pdf():
    is_admin = session['role'] == 'admin'
    month_str = request.args.get('month', date.today().strftime('%Y-%m')).strip()
    emp_id = request.args.get('employee', '').strip()
    with db() as con:
        month_str, month_label, elapsed_weekdays, rows = _compute_timesheet(con, month_str, is_admin, session['user_id'], emp_id)
    pdf_bytes = _build_timesheet_pdf(month_label, elapsed_weekdays, rows)
    disp = 'inline' if request.args.get('inline') == '1' else 'attachment'
    return Response(
        pdf_bytes,
        mimetype='application/pdf',
        headers={'Content-Disposition': f'{disp}; filename=worktrack-timesheet-{month_str}.pdf'},
    )


@app.route('/report/print')
@login_required
def print_report():
    is_admin = session['role'] == 'admin'
    where, args = _build_history_filters(request.args, is_admin, session['user_id'])
    with db() as con:
        entries = con.execute(
            f'''SELECT e.*, u.display_name, u.username FROM work_entries e JOIN users u ON u.id=e.user_id
                {where} ORDER BY e.work_date DESC, e.id DESC''',
            args,
        ).fetchall()
        matched_user = _resolve_matched_user(con, request.args, is_admin, session['user_id'])
    total_completed = sum(e['completed_count'] or 0 for e in entries)
    total_hours = sum(e['hours'] or 0 for e in entries)
    return render_template(
        'report_print.html',
        entries=entries,
        matched_user=matched_user,
        total_completed=total_completed,
        total_hours=total_hours,
        generated_at=datetime.now().strftime('%Y-%m-%d %H:%M'),
    )


@app.errorhandler(403)
def forbidden(_):
    return render_template('error.html', code=403, message='You do not have permission to access this page or your security token expired.'), 403


@app.errorhandler(404)
def not_found(_):
    return render_template('error.html', code=404, message='The requested page or entry was not found.'), 404


_scheduler_started = False


def _local_now():
    tz_name = os.environ.get('APP_TIMEZONE', 'Asia/Kolkata').strip()
    if ZoneInfo and tz_name:
        try:
            return datetime.now(ZoneInfo(tz_name)).replace(tzinfo=None)
        except Exception:
            pass
    return datetime.now()


def _run_due_schedules():
    now = _local_now()
    today_str = now.date().isoformat()
    hhmm = now.strftime('%H:%M')
    with db() as con:
        s = con.execute('SELECT * FROM digest_settings WHERE id=1').fetchone()
    if not s:
        return {'ran': False}
    is_weekend = now.weekday() >= 5
    if s['skip_weekends'] and is_weekend:
        return {'ran': False, 'reason': 'weekend'}
    results = {'ran': True, 'time': hhmm}
    if s['reminder_enabled'] and hhmm >= s['reminder_time'] and s['last_reminder_date'] != today_str:
        results['team_reminders'] = _execute_reminders(today_str)
    if s['digest_enabled'] and hhmm >= s['digest_time'] and s['last_digest_date'] != today_str:
        results['digest'] = _execute_digest(today_str)
    with db() as con:
        personal_users = con.execute(
            '''SELECT id FROM users
               WHERE active=1 AND personal_reminder_enabled=1
                 AND TRIM(COALESCE(personal_reminder_time, '')) <> ''
                 AND personal_reminder_time <= ?
                 AND last_reminded_date <> ?''',
            (hhmm, today_str),
        ).fetchall()
    if personal_users:
        results['personal_reminders'] = _execute_reminders(today_str, user_ids=[u['id'] for u in personal_users])
    return results


@app.route('/api/cron/run')
def cron_run():
    secret = os.environ.get('CRON_SECRET', '').strip()
    if secret:
        auth = request.headers.get('Authorization', '').replace('Bearer ', '').strip()
        token = request.args.get('token', '').strip()
        if not hmac.compare_digest(secret, auth or token):
            abort(403)
    return jsonify(_run_due_schedules())


def _scheduler_loop():
    while True:
        try:
            _run_due_schedules()
        except Exception:
            pass
        time.sleep(30)


def start_scheduler():
    global _scheduler_started
    if _scheduler_started:
        return
    if os.environ.get('VERCEL') or os.environ.get('DISABLE_SCHEDULER') == '1':
        return
    if os.environ.get('FLASK_DEBUG') == '1' and os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        return
    _scheduler_started = True
    t = threading.Thread(target=_scheduler_loop, daemon=True, name='worktrack-scheduler')
    t.start()


init_db()
start_scheduler()
if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    host = os.environ.get('HOST', '127.0.0.1')
    debug = os.environ.get('FLASK_DEBUG') == '1'
    app.run(host=host, port=port, debug=debug)
