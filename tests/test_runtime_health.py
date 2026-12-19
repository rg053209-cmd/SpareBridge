"""Exercise the deployed import/health path without accessing a live database."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

class RuntimeHealth(unittest.TestCase):
    def run_case(self, code, url="", token=""):
        with tempfile.TemporaryDirectory() as temp:
            db=Path(temp)/"must-not-create.db"
            env=dict(os.environ, VERCEL="1", TURSO_DATABASE_URL=url,
                     TURSO_AUTH_TOKEN=token, SPAREBRIDGE_DB=str(db))
            run=subprocess.run([sys.executable,"-c",code],cwd=ROOT,env=env,
                               capture_output=True,text=True,timeout=20)
            self.assertEqual(run.returncode,0,run.stdout+run.stderr)
            self.assertFalse(db.exists(),"Vercel must not fall back to SQLite")

    def test_healthy_remote_storage(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from cloud_database import TursoConnection
        from test_cloud_database import PipelineServer
        import main
        with tempfile.TemporaryDirectory() as temp:
            server=PipelineServer(str(Path(temp)/"remote.db"))
            with patch.object(main,"CLOUD",("libsql://test-db.turso.io","test-only-placeholder")), patch.object(main,"DB_READY_KEY",None), patch.object(main,"TursoConnection",side_effect=lambda *args:TursoConnection(*args,http=server.client())):
                r=TestClient(main.app).get("/api/health")
                self.assertEqual(r.status_code,200,r.text)
                self.assertEqual(r.json(),{"status":"ok","database":"turso"})

    def test_missing_turso_does_not_crash_module_import(self):
        self.run_case("""
from fastapi.testclient import TestClient
import main
client=TestClient(main.app)
assert client.get("/").status_code==200
r=client.get("/api/health")
assert r.status_code==503 and r.json()["code"]=="MISSING_TURSO_SETTINGS", r.text
assert client.get("/api/dashboard").status_code in (401,503)
""")

    def test_invalid_turso_url_has_safe_diagnostic(self):
        self.run_case("""
from fastapi.testclient import TestClient
import main
r=TestClient(main.app).get("/api/health")
assert r.status_code==503 and r.json()["code"]=="INVALID_TURSO_URL", r.text
assert "not-for-display" not in r.text
""","https://example.invalid/not-for-display","not-for-display")

    def test_malformed_port_has_safe_diagnostic(self):
        self.run_case("""
from fastapi.testclient import TestClient
import main
r=TestClient(main.app).get("/api/health")
assert r.status_code==503 and r.json()["code"]=="INVALID_TURSO_URL", r.text
""","https://example.turso.io:invalid","not-for-display")

    def test_rejected_token_has_safe_diagnostic(self):
        self.run_case("""
from unittest.mock import patch
from fastapi.testclient import TestClient
import main
from cloud_database import TursoConnection
class Response:
    status_code=401
class Http:
    def post(self,*args,**kwargs): return Response()
    def close(self): pass
with patch.object(main,"TursoConnection",side_effect=lambda *args:TursoConnection(*args,http=Http())):
    r=TestClient(main.app).get("/api/health")
assert r.status_code==503 and r.json()["code"]=="TURSO_AUTH_FAILED",r.text
assert "secret-test-value" not in r.text
""","libsql://example.turso.io","secret-test-value")

    def test_transient_connection_error_retries_on_next_request(self):
        self.run_case("""
from unittest.mock import patch
from fastapi.testclient import TestClient
import main
from cloud_database import TursoConnection
client=TestClient(main.app)
class Response:
    status_code=403
class Offline:
    def post(self,*args,**kwargs): raise ConnectionError("secret-test-value")
    def close(self): pass
class Online:
    def post(self,*args,**kwargs): return Response()
    def close(self): pass
with patch.object(main,"TursoConnection",side_effect=lambda *args:TursoConnection(*args,http=Offline())):
    r=client.get("/api/health")
    assert r.status_code==503 and r.json()["code"]=="TURSO_NETWORK_ERROR",r.text
    assert "secret-test-value" not in r.text
with patch.object(main,"TursoConnection",side_effect=lambda *args:TursoConnection(*args,http=Online())):
    r=client.get("/api/health")
    assert r.status_code==503 and r.json()["code"]=="TURSO_AUTH_FAILED",r.text
""","libsql://example.turso.io","secret-test-value")

if __name__=="__main__":
    unittest.main()

