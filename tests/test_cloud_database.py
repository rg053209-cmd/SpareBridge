"""Offline cloud-adapter regression tests (no actual cloud credentials or network).
Run separately as part of unittest discovery. The transport simulates the
documented Turso pipeline on separate SQLite connections to one database.
"""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from cloud_database import TursoConnection, CloudDatabaseError, _encode, _decode, cloud_config
import test_workflows


class FakeResponse:
    status_code = 200
    def __init__(self, body):
        self.body = body
    def json(self):
        return self.body


class PipelineServer:
    def __init__(self, db):
        self.db = db
        self.connections = {}
        self.counter = 0

    def post(self, url, headers, json, **kwargs):
        assert url == "https://test-db.turso.io/v2/pipeline"
        assert headers["Authorization"] == "Bearer test-only-placeholder"
        assert kwargs["allow_redirects"] is False
        baton = json.get("baton")
        if baton is None:
            self.counter += 1
            baton = str(self.counter)
            self.connections[baton] = sqlite3.connect(self.db, isolation_level=None)
        c = self.connections[baton]
        results = []
        for req in json["requests"]:
            if req["type"] == "close":
                c.close()
                del self.connections[baton]
                baton = None
                results.append({"type":"ok","response":{"type":"close"}})
                continue
            stmt = req["stmt"]
            try:
                cursor = c.execute(stmt["sql"], tuple(_decode(v) for v in stmt["args"]))
                cols = [{"name": col[0]} for col in cursor.description or ()]
                rows = [[_encode(v) for v in row] for row in cursor.fetchall()]
                result = {"cols":cols,"rows":rows,"last_insert_rowid":str(cursor.lastrowid) if cursor.lastrowid is not None else None,
                          "affected_row_count":max(0,cursor.rowcount)}
                results.append({"type":"ok","response":{"type":"execute","result":result}})
            except sqlite3.Error:
                results.append({"type":"error","error":{"code":"SQL_ERROR"}})
        return FakeResponse({"baton":baton,"base_url":None,"results":results})

    def client(self):
        server = self
        class Http:
            def post(self, *args, **kwargs):
                return server.post(*args, **kwargs)
            def close(self):
                pass
        return Http()


class CloudStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = PipelineServer(str(Path(self.temp.name)/"shared.db"))
        self.url = "libsql://test-db.turso.io"
        self.token = "test-only-placeholder"
        self.main = test_workflows.main
        self.cloud = patch.object(self.main, "CLOUD", (self.url,self.token))
        self.connect = patch.object(self.main, "TursoConnection",
            side_effect=lambda *args:TursoConnection(*args,http=self.server.client()))
        self.cloud.start()
        self.connect.start()
        self.main.init()

    def tearDown(self):
        self.connect.stop()
        self.cloud.stop()
        self.temp.cleanup()

    def test_shared_session_across_requests_and_worker_init(self):
        # A verified Firebase identity must remain authenticated after the
        # login request and a separate app initialization/new database connections.
        c = TestClient(self.main.app, base_url="https://spare-bridge.vercel.app")
        env = {"FIREBASE_API_KEY":"fake", "FIREBASE_PROJECT_ID":"test-project",
               "FIREBASE_APP_ID":"1:123:web:abc", "FIREBASE_GOOGLE_SIGNIN":"true",
               "SPAREBRIDGE_OPEN_REGISTRATION":"true","GOOGLE_ORG_MAP":""}
        identity = {"verified":True,"sub":"unit-test-account","email":"sample@example.com","name":"Test account"}
        with patch.dict(os.environ,env), patch.object(self.main.firebase,"verify_identity",return_value=identity):
            login=c.post("/api/auth/firebase/google",json={"id_token":"fake-id-token"},headers={"X-SpareBridge-CSRF":"1"})
            self.assertEqual(login.status_code,200,login.text)
            self.main.init()  # simulates startup in a separate worker
            self.assertEqual(c.get("/api/me").status_code,200)
            dash=c.get("/api/dashboard")
            self.assertEqual(dash.status_code,200,dash.text)
            self.assertGreater(dash.json()["inventory"],0)
            self.assertEqual(c.get("/api/requirements").status_code,200)
            self.assertEqual(c.post("/api/auth/logout",headers={"X-SpareBridge-CSRF":"1"}).status_code,200)
            self.assertEqual(c.get("/api/dashboard").status_code,401)
            self.assertEqual(TestClient(self.main.app).get("/api/dashboard").status_code,401)

    def test_cloud_batch_rolls_back(self):
        with self.assertRaises(CloudDatabaseError):
            with self.main.db() as conn:
                conn.batch([("INSERT INTO app_meta VALUES(?,?)",("temporary","1")),
                            ("INSERT INTO app_meta VALUES(?,?)",("temporary","2"))])
        with self.main.db() as conn:
            self.assertIsNone(conn.execute("SELECT * FROM app_meta WHERE key=?",("temporary",)).fetchone())

    def test_remote_workflows(self):
        # Re-run all existing tests with the remote-shaped DB interface.
        # Their test fixture resets only this temporary database.
        import io
        output=io.StringIO()
        suite=unittest.defaultTestLoader.loadTestsFromTestCase(test_workflows.Workflows)
        result=unittest.TextTestRunner(stream=output,verbosity=1).run(suite)
        self.assertTrue(result.wasSuccessful(), output.getvalue())
        self.assertEqual(result.testsRun,24)

    def test_vercel_fails_closed_without_shared_storage(self):
        with patch.dict(os.environ,{"VERCEL":"1","TURSO_DATABASE_URL":"","TURSO_AUTH_TOKEN":""}):
            with self.assertRaises(CloudDatabaseError):
                cloud_config()


if __name__ == "__main__":
    unittest.main()

