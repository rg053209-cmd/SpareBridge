"""Run with python -m unittest discover -s tests -v from project root."""
import io
import os
import tempfile
import unittest
import json
from unittest.mock import patch
from urllib.parse import urlparse, parse_qs
from pathlib import Path

TEMP = tempfile.TemporaryDirectory()
os.environ["SPAREBRIDGE_DB"] = str(Path(TEMP.name)/"test.db")
# Never let tests (which deliberately reset demo data) connect to real cloud storage.
os.environ["TURSO_DATABASE_URL"] = ""
os.environ["TURSO_AUTH_TOKEN"] = ""
os.environ["VERCEL"] = "0"
from fastapi.testclient import TestClient
from openpyxl import Workbook
import main

class Workflows(unittest.TestCase):
    def setUp(self):
        self.c=TestClient(main.app)
        auth=self.login("A")
        self.assertEqual(self.c.post("/api/reset",headers=auth).status_code,200)
        self.a,self.b,self.corg,self.d=(self.login(x) for x in "ABCD")
    def login(self,org):
        res=self.c.post("/api/login",json={"org":org})
        self.assertEqual(res.status_code,200)
        return {"Authorization":"Bearer "+res.json()["token"]}
    def get(self,path,h):
        r=self.c.get("/api"+path,headers=h);self.assertEqual(r.status_code,200,r.text);return r.json()
    def post(self,path,h,b=None):
        r=self.c.post("/api"+path,headers=h,json=b);self.assertEqual(r.status_code,200,r.text);return r.json()
    def change(self,t,h,state,code=200):
        r=self.c.patch("/api/transactions/"+str(t),headers=h,json={"state":state});self.assertEqual(r.status_code,code,r.text)
    def test_assets_and_auth(self):
        for p in ("/","/static/app.js","/static/styles.css","/api/sample.csv"):
            self.assertEqual(self.c.get(p).status_code,200)
        self.assertEqual(self.c.get("/api/inventory").status_code,401)
    def test_private_inventory_tenant_isolation(self):
        a,b=self.get("/inventory",self.a),self.get("/inventory",self.b)
        bid=b[0]["id"]
        self.assertTrue(all(x["org"]=="A" for x in a))
        self.assertEqual(self.c.get(f"/api/inventory/{bid}",headers=self.a).status_code,404)
        self.assertEqual(self.c.patch(f"/api/inventory/{bid}",headers=self.a,json={"part":"6205-2RS","qty":1}).status_code,404)
        self.assertTrue(any(x["action"]=="Access denied" for x in self.get("/audit",self.a)))
    def test_csv_preview_review_import(self):
        content=Path("data/sample_inventory.csv").read_bytes()
        p=self.c.post("/api/import/preview",headers=self.b,files={"file":("stock.csv",content,"text/csv")})
        self.assertEqual(p.status_code,200,p.text)
        obj=p.json()
        self.assertEqual(obj["total"],4)
        self.assertEqual(obj["rows"][0]["part"],"6205-2RS")
        self.assertIn("Missing quantity",obj["rows"][3]["flags"])
        r=obj["rows"][3];r["qty"]=2;r["status"]="Unknown"
        before=len(self.get("/inventory",self.b))
        self.post("/import/commit",self.b,{"rows":obj["rows"]})
        after=self.get("/inventory",self.b)
        self.assertEqual(len(after),before+4)
        self.assertFalse(after[0]["blind"])
        self.assertEqual(after[0]["available"],0)
    def test_xlsx(self):
        w=Workbook();w.active.append(["Part number","Qty","Condition","Status"]);w.active.append(["6205-2RS",5,"New","Available"])
        b=io.BytesIO();w.save(b)
        p=self.c.post("/api/import/preview",headers=self.a,files={"file":("stock.xlsx",b.getvalue(),"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
        self.assertEqual(p.status_code,200,p.text);self.assertEqual(p.json()["rows"][0]["qty"],5)
    def test_match_attributes(self):
        results=self.get("/search?q=6205-2RS&condition=New&qty=2",self.a)
        self.assertTrue(any(x["match"]=="Exact match" for x in results["offers"]))
        candidate=next(x for x in results["offers"] if x["part"]=="6205-ZZ")
        self.assertEqual(candidate["match"],"Candidate match")
        self.assertEqual(next(x for x in candidate["attributes"] if x["label"]=="Seal type")["state"],"Different")
        self.assertFalse(any(x["part"]=="6206-2RS" for x in results["offers"]))
        self.assertTrue(all("org" not in x and "inventory_id" not in x for x in results["offers"]))
    def test_blindmatch_end_to_end_and_reservation_race(self):
        req=self.post("/requirements",self.a,{"part":"6205-2RS","qty":2,"needed":main.future(1)[:10],"condition":"New","area":"Pune"})["id"]
        invite=self.post(f"/requirements/{req}/invite",self.a)
        self.assertNotIn("count",invite)
        self.assertEqual(self.get("/requirements",self.a)[0]["responses"],[])
        inquiry=self.get("/inbox",self.b)[0]
        self.assertEqual(inquiry["available"],4)
        self.post(f"/inbox/{inquiry['id']}/respond",self.b,{"status":"Available","qty":2,"reveal":False,"note":"Can lend"})
        reply=self.get("/requirements",self.a)[0]["responses"][0]
        self.assertEqual(reply["owner"],"Private participant")
        self.assertNotIn("inventory_id",reply)
        self.assertEqual(reply["quantity"],2)
        payload={"invite_id":reply["id"],"qty":2,"mode":"Borrow","terms":"Return within 7 days"}
        t1=self.post("/transactions",self.a,payload)["id"]
        t2=self.post("/transactions",self.a,payload)["id"]
        t3=self.post("/transactions",self.a,payload)["id"]
        self.change(t1,self.a,"Accepted",400)
        # Owner can accept multiple proposals but cannot reserve more stock than exists.
        for t in (t1,t2,t3): self.change(t,self.b,"Accepted")
        for t in (t1,t2): self.change(t,self.b,"Reserved")
        self.change(t3,self.b,"Reserved",409)
        self.change(t1,self.b,"Handover pending")
        self.change(t1,self.b,"Completed")
        self.change(t2,self.b,"Cancelled")
        tx=self.get("/transactions",self.a)
        self.assertEqual(next(t for t in tx if t["id"]==t1)["counterparty"],"Factory B")
        self.assertEqual(next(t for t in tx if t["id"]==t1)["state"],"Completed")
        stock=next(i for i in self.get("/inventory",self.b) if i["part"]=="6205-2RS")
        self.assertEqual(stock["qty"],6);self.assertEqual(stock["reserved"],3)
        self.post(f"/requirements/{req}/close",self.a,{"status":"Fulfilled"})
        self.assertEqual(self.get("/requirements",self.a)[0]["status"],"Fulfilled")
    def test_deadstock_owner_approval(self):
        b=self.get("/deadstock",self.b);i=next(r for r in b if r["part"]=="6205-ZZ")
        self.assertTrue(i["reasons"])
        before=self.get("/search?q=6205-ZZ&qty=1",self.a)
        self.assertEqual(self.c.post("/api/offers",headers=self.a,json={"inventory_id":i["id"],"qty":2,"mode":"Borrow","days":7}).status_code,404)
        oid=self.post("/offers",self.b,{"inventory_id":i["id"],"qty":2,"mode":"Borrow","days":7})["id"]
        self.assertEqual(len(self.get("/search?q=6205-ZZ&qty=1",self.a)["offers"]),len(before["offers"])+1)
        self.assertEqual(self.c.delete(f"/api/offers/{oid}",headers=self.b).status_code,200)
        self.assertEqual(len(self.get("/search?q=6205-ZZ&qty=1",self.a)["offers"]),len(before["offers"]))
    def test_public_offer_transaction(self):
        offers=self.get("/search?q=6205-2RS&qty=2",self.a)["offers"]
        offer=next(o for o in offers if o["match"]=="Exact match")
        t=self.post("/transactions",self.a,{"offer_id":offer["id"],"qty":2,"mode":"Buy","terms":"Fictional agreement"})["id"]
        self.change(t,self.corg,"Accepted")
        self.change(t,self.corg,"Reserved")
        after=next(o for o in self.get("/search?q=6205-2RS&qty=2",self.a)["offers"] if o["id"]==offer["id"])
        self.assertEqual(after["quantity"],offer["quantity"]-2)
        self.change(t,self.corg,"Handover pending")
        self.change(t,self.corg,"Completed")
        self.assertEqual(self.get("/transactions",self.a)[0]["state"],"Completed")

    def test_expanded_dataset(self):
        with main.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM inventory").fetchone()[0],105)
            self.assertGreaterEqual(c.execute("SELECT COUNT(*) FROM offers").fetchone()[0],30)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM requirements").fetchone()[0],6)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0],5)
        self.assertEqual(len(self.get("/catalogue",self.a)),30)
        self.assertEqual(self.c.get("/api/extended-sample.csv").status_code,200)
    def test_google_not_configured(self):
        with patch.dict(os.environ,{"GOOGLE_CLIENT_ID":"","GOOGLE_CLIENT_SECRET":"","GEMINI_API_KEY":""}):
            data=self.c.get("/api/auth/config").json()
            self.assertFalse(data["google_enabled"]);self.assertFalse(data["gemini_enabled"])
            self.assertEqual(self.c.get("/api/auth/google/start").status_code,503)
            self.assertEqual(self.c.post("/api/ai/suggest",headers=self.a,json={"query":"6205","consent":True}).status_code,503)
    def test_google_oauth_state_and_session(self):
        env={"GOOGLE_CLIENT_ID":"test-client","GOOGLE_CLIENT_SECRET":"test-secret",
             "GOOGLE_REDIRECT_URI":"http://testserver/api/auth/google/callback",
             "SPAREBRIDGE_DEMO_LOGIN":"false","GOOGLE_ORG_MAP":'{"engineer@gmail.com":["B","C"]}'}
        with patch.dict(os.environ,env):
            self.assertEqual(self.c.post("/api/login",json={"org":"A"}).status_code,403)
            self.assertEqual(self.c.get("/api/inventory",headers=self.a).status_code,401)
            start=self.c.get("/api/auth/google/start",follow_redirects=False)
            self.assertEqual(start.status_code,303)
            params=parse_qs(urlparse(start.headers["location"]).query)
            self.assertEqual(params["response_type"],["code"])
            self.assertEqual(params["code_challenge_method"],["S256"])
            self.assertNotIn("test-secret",start.headers["location"])
            state=params["state"][0]
            with patch.object(main.config,"verify_google_code",return_value={"sub":"verified-google-sub","email":"engineer@gmail.com","name":"Demo Engineer"}) as verify:
                bad=self.c.get("/api/auth/google/callback?state=bad&code=test",follow_redirects=False)
                self.assertIn("invalid_state",bad.headers["location"]);verify.assert_not_called()
                # Invalid callback clears the cookie: start a fresh authorization attempt.
                again=self.c.get("/api/auth/google/start",follow_redirects=False)
                state=parse_qs(urlparse(again.headers["location"]).query)["state"][0]
                good=self.c.get(f"/api/auth/google/callback?state={state}&code=test",follow_redirects=False)
                self.assertIn("google=success",good.headers["location"]);verify.assert_called_once()
                self.assertIn("HttpOnly",good.headers["set-cookie"])
                me=self.c.get("/api/me").json()
                self.assertEqual(me["provider"],"google");self.assertEqual(me["id"],"B")
                self.assertEqual(me["allowed_orgs"],["B","C"])
                self.assertTrue(all(r["org"]=="B" for r in self.c.get("/api/inventory").json()))
                self.assertEqual(self.c.post("/api/auth/switch",json={"org":"C"}).status_code,403)
                h={"X-SpareBridge-CSRF":"1"}
                self.assertEqual(self.c.post("/api/auth/switch",headers=h,json={"org":"A"}).status_code,403)
                self.assertEqual(self.c.post("/api/auth/switch",headers=h,json={"org":"C"}).status_code,200)
                self.assertEqual(self.c.get("/api/me").json()["id"],"C")
                self.assertEqual(self.c.post("/api/reset",headers=h).status_code,403)
                self.assertEqual(self.c.post("/api/auth/logout",headers=h).status_code,200)
                self.assertEqual(self.c.get("/api/me").status_code,401)
    def test_google_unknown_account_rejected(self):
        env={"GOOGLE_CLIENT_ID":"test-client","GOOGLE_CLIENT_SECRET":"test-secret",
             "GOOGLE_REDIRECT_URI":"http://testserver/api/auth/google/callback",
             "SPAREBRIDGE_DEMO_LOGIN":"false","GOOGLE_ORG_MAP":'{"engineer@gmail.com":["B"]}'}
        with patch.dict(os.environ,env),patch.object(main.config,"verify_google_code",return_value={"sub":"other","email":"other@gmail.com","name":"Other"}):
            start=self.c.get("/api/auth/google/start",follow_redirects=False)
            state=parse_qs(urlparse(start.headers["location"]).query)["state"][0]
            r=self.c.get(f"/api/auth/google/callback?state={state}&code=test",follow_redirects=False)
            self.assertIn("not_allowed",r.headers["location"])
            self.assertEqual(self.c.get("/api/me").status_code,401)
    def firebase_env(self,**overrides):
        return {"FIREBASE_API_KEY":"fake-firebase-web-key","FIREBASE_PROJECT_ID":"sparebridge-test",
                "SPAREBRIDGE_DEMO_LOGIN":"false","SPAREBRIDGE_OPEN_REGISTRATION":"true",
                "GOOGLE_ORG_MAP":"",**overrides}
    def firebase_client(self):
        return TestClient(main.app,base_url="http://localhost:8000",
                          headers={"X-SpareBridge-CSRF":"1"})
    def firebase_identity(self,email="newstudent@college.ac.in",verified=True):
        return {"sub":"firebase-uid","email":email,"name":"Test User","verified":verified}
    def test_firebase_disabled_and_config_privacy(self):
        with patch.dict(os.environ,{"FIREBASE_API_KEY":"","FIREBASE_PROJECT_ID":""}):
            self.assertFalse(self.c.get("/api/auth/config").json()["firebase_enabled"])
            self.assertEqual(self.firebase_client().post("/api/auth/firebase/login",json={"email":"user@gmail.com","password":"test password"}).status_code,503)
        with patch.dict(os.environ,self.firebase_env()):
            r=self.c.get("/api/auth/config")
            self.assertTrue(r.json()["firebase_enabled"])
            self.assertNotIn("fake-firebase-web-key",r.text)
            self.assertTrue(r.json()["open_registration"])
    def test_firebase_registration_and_resend(self):
        with patch.dict(os.environ,self.firebase_env()),patch.object(main.firebase,"rate_allowed",return_value=True),patch.object(main.firebase,"password_request",return_value={"idToken":"fake-firebase-id-token","refreshToken":"do-not-store"}) as auth,patch.object(main.firebase,"send_verification") as send:
            c=self.firebase_client();body={"email":"NEW@gmail.com","password":"demo-password-only"}
            r=c.post("/api/auth/firebase/register",json=body)
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["status"],"verification_sent")
            auth.assert_called_once_with("signUp","new@gmail.com","demo-password-only")
            send.assert_called_once_with("fake-firebase-id-token")
            self.assertNotIn("fake-firebase-id-token",r.text)
            self.assertNotIn("set-cookie",r.headers)
            self.assertEqual(c.get("/api/me").status_code,401)
            with patch.object(main.firebase,"verify_identity",return_value=self.firebase_identity("new@gmail.com",False)):
                r=c.post("/api/auth/firebase/resend",json=body)
                self.assertEqual(r.status_code,200,r.text)
                self.assertEqual(send.call_count,2)
            with patch.object(main.firebase,"send_verification",side_effect=main.firebase.AuthError("QUOTA_EXCEEDED")):
                r=c.post("/api/auth/firebase/register",json=body)
                self.assertEqual(r.json()["status"],"verification_pending")
    def test_firebase_verified_login_open_registration(self):
        with patch.dict(os.environ,self.firebase_env()),patch.object(main.firebase,"rate_allowed",return_value=True),patch.object(main.firebase,"password_request",return_value={"idToken":"fake-firebase-id-token","refreshToken":"do-not-store"}),patch.object(main.firebase,"verify_identity",return_value=self.firebase_identity()) as verify:
            c=self.firebase_client()
            body={"email":"newstudent@college.ac.in","password":"demo-password-only"}
            self.assertEqual(c.post("/api/login",json={"org":"A"}).status_code,403)
            self.assertEqual(c.get("/api/me",headers=self.a).status_code,401)
            r=c.post("/api/auth/firebase/login",json=body)
            self.assertEqual(r.status_code,200,r.text)
            verify.assert_called_once_with("fake-firebase-id-token")
            self.assertIn("HttpOnly",r.headers["set-cookie"])
            self.assertIn("Max-Age=3600",r.headers["set-cookie"])
            self.assertNotIn("fake-firebase-id-token",r.text)
            me=c.get("/api/me").json()
            self.assertEqual(me["provider"],"firebase")
            self.assertEqual(me["email"],"newstudent@college.ac.in")
            self.assertEqual(me["allowed_orgs"],list("ABCD"))
            self.assertEqual(c.post("/api/auth/switch",json={"org":"D"}).status_code,200)
            self.assertTrue(all(i["org"]=="D" for i in c.get("/api/inventory").json()))
            self.assertEqual(c.post("/api/reset").status_code,403)
            with main.db() as conn:
                data=conn.execute("SELECT * FROM sessions WHERE provider='firebase'").fetchone()
                self.assertNotIn("fake-firebase-id-token",str(dict(data)))
                self.assertNotIn("demo-password-only",str(dict(data)))
                self.assertNotIn("do-not-store",str(dict(data)))
            self.assertEqual(c.post("/api/auth/logout").status_code,200)
            self.assertEqual(c.get("/api/me").status_code,401)
    def test_firebase_reject_unverified_and_explicit_map(self):
        with patch.dict(os.environ,self.firebase_env(GOOGLE_ORG_MAP='{"member@gmail.com":["B"]}')),patch.object(main.firebase,"rate_allowed",return_value=True),patch.object(main.firebase,"password_request",return_value={"idToken":"fake-firebase-id-token"}) as auth:
            c=self.firebase_client()
            body={"email":"member@gmail.com","password":"demo-password-only"}
            with patch.object(main.firebase,"verify_identity",return_value=self.firebase_identity("member@gmail.com",False)):
                self.assertEqual(c.post("/api/auth/firebase/login",json=body).status_code,403)
                self.assertEqual(c.get("/api/me").status_code,401)
            with patch.object(main.firebase,"verify_identity",return_value=self.firebase_identity("another@gmail.com")):
                self.assertEqual(c.post("/api/auth/firebase/login",json=body).status_code,403)
            with patch.object(main.firebase,"verify_identity",return_value=self.firebase_identity("member@gmail.com")):
                self.assertEqual(c.post("/api/auth/firebase/login",json=body).status_code,200)
                self.assertEqual(c.get("/api/me").json()["allowed_orgs"],["B"])
                self.assertEqual(c.post("/api/auth/switch",json={"org":"A"}).status_code,403)
                self.assertEqual(c.post("/api/auth/logout").status_code,200)
            with patch.object(main.firebase,"verify_identity",side_effect=main.firebase.AuthError("TOKEN_VERIFICATION_FAILED")):
                self.assertEqual(c.post("/api/auth/firebase/login",json=body).status_code,401)
    def test_firebase_reset_privacy_csrf_and_validation(self):
        with patch.dict(os.environ,self.firebase_env()),patch.object(main.firebase,"rate_allowed",return_value=True),patch.object(main.firebase,"send_reset") as send:
            c=self.firebase_client()
            data={"email":"user@gmail.com"}
            self.assertEqual(self.c.post("/api/auth/firebase/reset-password",json=data).status_code,403)
            r=c.post("/api/auth/firebase/reset-password",json=data)
            self.assertEqual(r.status_code,200)
            send.assert_called_once_with("user@gmail.com")
            self.assertIn("If an account exists",r.json()["message"])
            self.assertEqual(c.get("/api/me").status_code,401)
            with patch.object(main.firebase,"password_request") as provider:
                r=c.post("/api/auth/firebase/register",json={"email":"user@gmail.com","password":"short"})
                self.assertEqual(r.status_code,400)
                provider.assert_not_called()
                r=c.post("/api/auth/firebase/login",json={"email":"user@gmail.com","password":{"bad":"do-not-echo-secret"}})
                self.assertEqual(r.status_code,422)
                self.assertNotIn("do-not-echo-secret",r.text)
            with patch.object(main.firebase,"rate_allowed",return_value=False):
                self.assertEqual(c.post("/api/auth/firebase/reset-password",json=data).status_code,429)
    def test_firebase_verified_claim_checks(self):
        base={"aud":"sparebridge-test","iss":"https://securetoken.google.com/sparebridge-test",
              "sub":"uid","email":"USER@gmail.com","email_verified":True,
              "firebase":{"sign_in_provider":"password"}}
        with patch.dict(os.environ,self.firebase_env()):
            with patch.object(main.firebase,"decode_token",return_value=base):
                identity=main.firebase.verify_identity("token")
                self.assertTrue(identity["verified"])
                self.assertEqual(identity["email"],"user@gmail.com")
            with patch.object(main.firebase,"decode_token",return_value={**base,"email_verified":False}):
                self.assertFalse(main.firebase.verify_identity("token")["verified"])
            for bad in ({"aud":"other-project"},{"iss":"https://example.invalid"},{"sub":""},{"firebase":{"sign_in_provider":"anonymous"}}):
                with patch.object(main.firebase,"decode_token",return_value={**base,**bad}):
                    with self.assertRaises(main.firebase.AuthError):
                        main.firebase.verify_identity("token")
    def test_firebase_rest_contract(self):
        class Reply:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,n): return b'{"idToken":"example-token"}'
        with patch.dict(os.environ,self.firebase_env()),patch.object(main.firebase,"urlopen",return_value=Reply()) as request:
            main.firebase.password_request("signInWithPassword","user@gmail.com","sample-password")
            req=request.call_args.args[0]
            self.assertEqual(req.full_url,"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key=fake-firebase-web-key")
            self.assertEqual(json.loads(req.data),{"email":"user@gmail.com","password":"sample-password","returnSecureToken":True})
            main.firebase.send_verification("fake-token")
            self.assertEqual(json.loads(request.call_args.args[0].data),{"requestType":"VERIFY_EMAIL","idToken":"fake-token"})
            main.firebase.send_reset("user@gmail.com")
            self.assertEqual(json.loads(request.call_args.args[0].data),{"requestType":"PASSWORD_RESET","email":"user@gmail.com"})
        with patch.object(main.firebase,"call",side_effect=main.firebase.AuthError("EMAIL_NOT_FOUND")):
            main.firebase.send_reset("unknown@gmail.com")
    def firebase_google_env(self,**overrides):
        return self.firebase_env(**{"FIREBASE_GOOGLE_SIGNIN":"true","FIREBASE_EMAIL_SIGNIN":"false",
                                   "FIREBASE_APP_ID":"1:123456:web:abcdef1234",**overrides})
    def test_firebase_google_configuration_and_login(self):
        env=self.firebase_google_env(GEMINI_API_KEY="secret-gemini-key",GOOGLE_CLIENT_SECRET="secret-oauth")
        with patch.dict(os.environ,env),patch.object(main.firebase,"rate_allowed",return_value=True),patch.object(main.firebase,"verify_identity",return_value=self.firebase_identity("googleuser@gmail.com")) as verify:
            c=self.firebase_client()
            status=c.get("/api/auth/config").json()
            self.assertTrue(status["firebase_google_enabled"])
            self.assertFalse(status["firebase_enabled"])
            self.assertEqual(status["firebase_web_config"],{"apiKey":"fake-firebase-web-key","projectId":"sparebridge-test","authDomain":"sparebridge-test.firebaseapp.com","appId":"1:123456:web:abcdef1234"})
            self.assertNotIn("secret-gemini-key",str(status))
            self.assertNotIn("secret-oauth",str(status))
            self.assertEqual(c.get("/static/firebase-google.mjs").status_code,200)
            self.assertEqual(c.post("/api/login",json={"org":"A"}).status_code,403)
            self.assertEqual(c.post("/api/auth/firebase/login",json={"email":"googleuser@gmail.com","password":"example password"}).status_code,503)
            self.assertEqual(c.post("/api/auth/firebase/google",json={"id_token":"verified-firebase-test-token"}).status_code,200)
            verify.assert_called_once_with("verified-firebase-test-token",expected_provider="google.com")
            me=c.get("/api/me").json()
            self.assertEqual(me["provider"],"firebase_google")
            self.assertEqual(me["allowed_orgs"],list("ABCD"))
            self.assertEqual(c.post("/api/auth/switch",json={"org":"C"}).status_code,200)
            self.assertEqual(c.get("/api/me").json()["id"],"C")
            self.assertEqual(c.post("/api/auth/logout").status_code,200)
            self.assertEqual(c.get("/api/me").status_code,401)
    def test_firebase_google_requires_verified_identity_and_membership(self):
        env=self.firebase_google_env(GOOGLE_ORG_MAP='{"member@gmail.com":["B"]}')
        with patch.dict(os.environ,env),patch.object(main.firebase,"rate_allowed",return_value=True):
            c=self.firebase_client()
            data={"id_token":"firebase-token"}
            with patch.object(main.firebase,"verify_identity",return_value=self.firebase_identity("member@gmail.com",False)):
                self.assertEqual(c.post("/api/auth/firebase/google",json=data).status_code,403)
            with patch.object(main.firebase,"verify_identity",return_value=self.firebase_identity("unmapped@gmail.com")):
                self.assertEqual(c.post("/api/auth/firebase/google",json=data).status_code,403)
            with patch.object(main.firebase,"verify_identity",side_effect=main.firebase.AuthError("TOKEN_VERIFICATION_FAILED")):
                self.assertEqual(c.post("/api/auth/firebase/google",json=data).status_code,401)
            self.assertEqual(c.get("/api/me").status_code,401)
            self.assertEqual(self.c.post("/api/auth/firebase/google",json=data).status_code,403)
            with patch.dict(os.environ,{"FIREBASE_APP_ID":""}):
                self.assertIsNone(c.get("/api/auth/config").json()["firebase_web_config"])
                self.assertEqual(c.post("/api/auth/firebase/google",json=data).status_code,503)
    def test_firebase_google_signed_provider_claim(self):
        claims={"aud":"sparebridge-test","iss":"https://securetoken.google.com/sparebridge-test",
                "sub":"google-uid","email":"another@gmail.com","email_verified":True,
                "firebase":{"sign_in_provider":"google.com"}}
        with patch.dict(os.environ,self.firebase_google_env()),patch.object(main.firebase,"decode_token",return_value=claims):
            self.assertTrue(main.firebase.verify_identity("token","google.com")["verified"])
            with self.assertRaises(main.firebase.AuthError):
                main.firebase.verify_identity("token","password")
            with patch.object(main.firebase,"decode_token",return_value={**claims,"aud":"wrong-project"}):
                with self.assertRaises(main.firebase.AuthError):
                    main.firebase.verify_identity("token","google.com")
    def test_gemini_consent_and_only_catalogue_output(self):
        with patch.dict(os.environ,{"GEMINI_API_KEY":"fake-key","GEMINI_MODEL":"gemini-3.8-flash"}),patch.object(main.gemini,"rate_allowed",return_value=True),patch.object(main.gemini,"suggest",return_value=[{"part_id":"6205-2RS","reason":"Sample candidate"},{"part_id":"FAKE-X","reason":"Unknown"}]) as suggest:
            self.assertEqual(self.c.post("/api/ai/suggest",headers=self.a,json={"query":"bearing","consent":False}).status_code,400)
            suggest.assert_not_called()
            r=self.c.post("/api/ai/suggest",headers=self.a,json={"query":"bearing","consent":True})
            self.assertEqual(r.status_code,200,r.text);self.assertEqual([x["part_id"] for x in r.json()["suggestions"]],["6205-2RS"])
            self.assertNotIn("fake-key",r.text)
            q,cat=suggest.call_args.args
            self.assertEqual(q,"bearing");self.assertEqual(len(cat),30)
            self.assertTrue(all("org" not in p and "qty" not in p for p in cat))
            self.assertNotIn("fake-key",self.c.get("/api/auth/config").text)
    def test_gemini_http_contract(self):
        payload={"candidates":[{"content":{"parts":[{"text":json.dumps({"suggestions":[{"part_id":"6205-2RS","reason":"Sample"},{"part_id":"FAKE","reason":"Invalid"}]})}]}}]}
        class Reply:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,n): return json.dumps(payload).encode()
        with patch.dict(os.environ,{"GEMINI_API_KEY":"fake-key","GEMINI_MODEL":"gemini-3.8-flash"}),patch.object(main.gemini,"urlopen",return_value=Reply()) as request:
            result=main.gemini.suggest("bearing",main.PARTS)
            self.assertEqual([x["part_id"] for x in result],["6205-2RS"])
            req=request.call_args.args[0]
            self.assertEqual(req.get_header("X-goog-api-key"),"fake-key")
            self.assertNotIn("fake-key",req.full_url)
            self.assertNotIn("fake-key",req.data.decode())
            self.assertEqual(req.full_url,"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent")
if __name__=="__main__": unittest.main()

