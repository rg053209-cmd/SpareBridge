"""Small synchronous DB adapter for Turso's documented SQL-over-HTTPS API.
No provider token is forwarded to the browser. The app continues to use
sqlite3 for local development and its existing access-control checks.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import sqlite3
from urllib.parse import urlsplit

LOG = logging.getLogger(__name__)


class CloudDatabaseError(RuntimeError):
    """Database failures are deliberately sanitized (no SQL, tokens or PII)."""
    def __init__(self, message, code="DATABASE_OPERATION_FAILED"):
        super().__init__(message)
        self.code = code


def cloud_config():
    url = os.getenv("TURSO_DATABASE_URL", "").strip()
    token = os.getenv("TURSO_AUTH_TOKEN", "").strip()
    if bool(url) != bool(token):
        raise CloudDatabaseError("Set both TURSO_DATABASE_URL and TURSO_AUTH_TOKEN.","MISSING_TURSO_SETTINGS")
    if url:
        return url, token
    if os.getenv("VERCEL") == "1":
        raise CloudDatabaseError("Vercel requires shared storage. Configure TURSO_DATABASE_URL and TURSO_AUTH_TOKEN for Production.","MISSING_TURSO_SETTINGS")
    return None


def _base_url(value):
    url = value.replace("libsql://", "https://", 1) if value.startswith("libsql://") else value
    url = url.replace("turso://", "https://", 1) if url.startswith("turso://") else url
    try:
        p = urlsplit(url)
        valid = (p.scheme == "https" and p.hostname and p.hostname.endswith(".turso.io")
                 and not p.username and not p.password and p.port in (None, 443)
                 and p.path in ("", "/") and not p.query and not p.fragment)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise CloudDatabaseError("Expected a secure Turso database URL ending in .turso.io.","INVALID_TURSO_URL")
    return "https://" + p.hostname


def _encode(value):
    if value is None:
        return {"type": "null"}
    if isinstance(value, (bool, int)):
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, bytes):
        return {"type": "blob", "base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, str):
        return {"type": "text", "value": value}
    raise TypeError("Unsupported SQL parameter")


def _decode(value):
    kind = value["type"]
    if kind == "null":
        return None
    if kind == "integer":
        return int(value["value"])
    if kind == "float":
        return float(value["value"])
    if kind == "blob":
        return base64.b64decode(value["base64"])
    if kind == "text":
        return value["value"]
    raise CloudDatabaseError("Unsupported database response.")


class Row(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class Cursor:
    def __init__(self, result):
        names = [c["name"] for c in result["cols"]]
        self.rows = [Row(zip(names, map(_decode, row))) for row in result["rows"]]
        last = result.get("last_insert_rowid")
        self.lastrowid = int(last) if last is not None else None
        self.rowcount = result.get("affected_row_count", 0)
        self.pos = 0

    def fetchone(self):
        if self.pos == len(self.rows):
            return None
        row = self.rows[self.pos]
        self.pos += 1
        return row

    def fetchall(self):
        rows = self.rows[self.pos:]
        self.pos = len(self.rows)
        return rows

    def __iter__(self):
        return iter(self.fetchall())


def _statement(sql, params=()):
    return {"type": "execute", "stmt": {"sql": sql, "args": [_encode(p) for p in params]}}


class TursoConnection:
    def __init__(self, url, token, http=None):
        self.origin = _base_url(url)
        self.base = self.origin
        self.token = token
        if http is None:
            try:
                import requests
            except ImportError:
                raise CloudDatabaseError("Python requests is missing. Check requirements.txt and redeploy.","MISSING_PYTHON_DEPENDENCY") from None
            http = requests.Session()
        self.http = http
        self.baton = None
        self.in_transaction = False

    def _pipeline(self, requests_, close=False, require_baton=None):
        if require_baton is None:
            require_baton = self.in_transaction and not close
        ops = list(requests_)
        if close:
            ops.append({"type": "close"})
        data = {"requests": ops, "baton": self.baton}
        try:
            response = self.http.post(self.base + "/v2/pipeline",
                headers={"Authorization": "Bearer " + self.token,
                         "Content-Type": "application/json"},
                json=data, timeout=(6, 20), allow_redirects=False)
            if response.status_code != 200:
                status = response.status_code
                if status in (401,403):
                    raise CloudDatabaseError("Turso rejected the credentials. Reconnect the database or rotate its token.","TURSO_AUTH_FAILED")
                if status == 404:
                    raise CloudDatabaseError("Turso could not find the database endpoint. Verify its URL.","TURSO_ENDPOINT_NOT_FOUND")
                raise CloudDatabaseError("Cloud database request failed (HTTP %s)." % status,"TURSO_HTTP_ERROR")
            obj = response.json()
            self.baton = obj.get("baton")
            if self.baton and obj.get("base_url"):
                self.base = _base_url(obj["base_url"])
            elif not self.baton:
                self.base = self.origin
            results = obj["results"]
            if len(results) != len(ops):
                raise CloudDatabaseError("Incomplete cloud database response.","TURSO_PROTOCOL_ERROR")
            # Do not commit a pipeline containing a failed statement.
            for result in results:
                if result.get("type") != "ok":
                    code = str(result.get("error", {}).get("code", "UNKNOWN"))
                    safe_code = "".join(x for x in code if x.isalnum() or x == "_")[:80]
                    LOG.warning("Turso SQL error: %s", safe_code or "UNKNOWN")
                    raise CloudDatabaseError("Turso SQL operation failed. Check Vercel runtime logs for the SQL error code.","TURSO_SQL_ERROR")
            if require_baton and not self.baton:
                raise CloudDatabaseError("Turso closed an active transaction. Retry the request.","TURSO_CONNECTION_EXPIRED")
            return [Cursor(r["response"]["result"]) for r in results if r["response"]["type"] == "execute"]
        except CloudDatabaseError:
            raise
        except Exception:
            # No exception chaining: HTTP exceptions can include request details.
            raise CloudDatabaseError("Could not communicate with the cloud database. Check the endpoint and connectivity.","TURSO_NETWORK_ERROR") from None

    def execute(self, sql, params=()):
        first = sql.lstrip().split(None, 1)[0].upper().rstrip(";")
        if first == "BEGIN":
            result = self._pipeline([_statement(sql, params)], require_baton=True)[0]
            self.in_transaction = True
            return result
        if first in ("INSERT", "UPDATE", "DELETE", "REPLACE") and not self.in_transaction:
            # Keep write groups atomic, mirroring the sqlite3 transaction context.
            self.execute("BEGIN IMMEDIATE")
        return self._pipeline([_statement(sql, params)])[0]

    def executemany(self, sql, values):
        return self.batch([(sql, params) for params in values])

    def batch(self, statements):
        statements = list(statements)
        if not statements:
            return []
        if not self.in_transaction:
            self.execute("BEGIN IMMEDIATE")
        results = []
        # Bound payload sizes, including 500-row inventory imports.
        for i in range(0, len(statements), 100):
            results.extend(self._pipeline([_statement(s, p) for s, p in statements[i:i+100]]))
        return results

    def executescript(self, script):
        # Current SpareBridge schema contains simple SQLite statements.
        statements = []
        buf = ""
        for ch in script:
            buf += ch
            if ch == ";" and sqlite3.complete_statement(buf):
                if buf.strip():
                    statements.append((buf.strip(), ()))
                buf = ""
        if buf.strip():
            raise CloudDatabaseError("Incomplete schema script.")
        return self.batch(statements)

    def commit(self):
        if self.in_transaction:
            self._pipeline([_statement("COMMIT")], require_baton=False)
            self.in_transaction = False

    def rollback(self):
        if self.in_transaction and self.baton:
            try:
                self._pipeline([_statement("ROLLBACK")], require_baton=False)
            except CloudDatabaseError:
                # On a lost connection the remote transaction times out; don't
                # attempt to replay writes or hide the original API error.
                LOG.warning("Remote transaction rollback could not be confirmed.")
            finally:
                self.in_transaction = False

    def close(self):
        try:
            self.rollback()
            if self.baton:
                try:
                    self._pipeline([], close=True)
                except CloudDatabaseError:
                    LOG.warning("Remote connection close could not be confirmed.")
        finally:
            self.http.close()
            self.baton = None


