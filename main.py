"""SpareBridge: local, fictional-data hackathon prototype."""
import csv, io, json, os, re, secrets, sqlite3, logging, threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from contextlib import contextmanager
from typing import Optional
from urllib.parse import urlparse
from fastapi import FastAPI, HTTPException, Header, Depends, UploadFile, File, Request, Response
from fastapi.responses import FileResponse, RedirectResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.staticfiles import StaticFiles
from openpyxl import load_workbook
from pydantic import BaseModel, Field, SecretStr
import auth_config as config
import gemini_match as gemini
import firebase_auth as firebase
from demo_data import EXTRA_PARTS, extra_inventory
from cloud_database import cloud_config, TursoConnection, CloudDatabaseError

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get("SPAREBRIDGE_DB", str(ROOT / "data" / "sparebridge.db")))
# Do not let missing cloud settings make Vercel unable to import this module.
# Fail closed, rather than writing sessions to a temporary SQLite file.
CLOUD_CONFIG_ERROR = None
try:
    CLOUD = cloud_config()
except CloudDatabaseError as exc:
    CLOUD = None
    CLOUD_CONFIG_ERROR = exc
DB_READY_LOCK = threading.RLock()
DB_READY_KEY = None
LOG = logging.getLogger(__name__)
app = FastAPI(title="SpareBridge", version="4.0.0")
app.mount("/static", StaticFiles(directory=ROOT/"static"), name="static")

@app.middleware("http")
async def prevent_api_caching(request, call_next):
    response=await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"]="private, no-store"
    return response


@app.exception_handler(CloudDatabaseError)
async def cloud_database_error(request, exc):
    LOG.warning("SpareBridge database unavailable: %s", exc.code)
    return JSONResponse({"detail":"Shared database unavailable. Check /api/health and retry.","code":exc.code},status_code=503)


@app.exception_handler(RequestValidationError)
async def safe_validation_error(request, exc):
    # The default validation response can echo invalid inputs. Never echo
    # submitted email-password form values, including malformed JSON.
    if request.url.path.startswith("/api/auth/firebase/"):
        return JSONResponse({"detail":"Invalid email authentication request."},status_code=422)
    return await request_validation_exception_handler(request,exc)


ORGS = [
 ("A","Factory A","Maintenance & procurement","Pune • Chakan"),
 ("B","Factory B","Manufacturing & stores","Pune • Bhosari"),
 ("C","Dealer C","Industrial parts distributor","Pune • Pimpri"),
 ("D","Repair Shop D","Equipment repair specialist","Pune • Talegaon"),
]
PARTS = [
 {"id":"6205-2RS","name":"Deep groove ball bearing","maker":"Sample bearing catalogue","bore":25,"od":52,"width":15,"seal":"Rubber seals (2RS)","load":"14.0 kN","speed":"12,000 rpm"},
 {"id":"6205-ZZ","name":"Deep groove ball bearing","maker":"Sample bearing catalogue","bore":25,"od":52,"width":15,"seal":"Metal shields (ZZ)","load":"14.0 kN","speed":"14,000 rpm"},
 {"id":"6205","name":"Open deep groove ball bearing","maker":"Sample bearing catalogue","bore":25,"od":52,"width":15,"seal":"Open","load":"14.0 kN","speed":"15,000 rpm"},
 {"id":"6206-2RS","name":"Deep groove ball bearing","maker":"Sample bearing catalogue","bore":30,"od":62,"width":16,"seal":"Rubber seals (2RS)","load":"19.5 kN","speed":"10,000 rpm"},
 {"id":"6204-2RS","name":"Deep groove ball bearing","maker":"Sample bearing catalogue","bore":20,"od":47,"width":14,"seal":"Rubber seals (2RS)","load":"12.8 kN","speed":"14,000 rpm"},
 {"id":"6305-2RS","name":"Deep groove ball bearing","maker":"Sample bearing catalogue","bore":25,"od":62,"width":17,"seal":"Rubber seals (2RS)","load":"22.5 kN","speed":"10,000 rpm"},
]
PARTS.extend(EXTRA_PARTS)
CAT = {p["id"]:p for p in PARTS}
MODES = ["Buy","Borrow","Exchange"]
CONDITIONS = ["New","Used","Reconditioned","Unknown"]
SCHEMA = """
CREATE TABLE IF NOT EXISTS organisations(id TEXT PRIMARY KEY,name TEXT,role TEXT,region TEXT);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,org TEXT,expires TEXT,provider TEXT DEFAULT 'demo',subject TEXT DEFAULT '',email TEXT DEFAULT '',display_name TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS oauth_attempts(state TEXT PRIMARY KEY,nonce TEXT,verifier TEXT,expires TEXT);
CREATE TABLE IF NOT EXISTS app_meta(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE IF NOT EXISTS inventory(id INTEGER PRIMARY KEY AUTOINCREMENT,org TEXT,part TEXT,description TEXT,maker TEXT,qty INTEGER,reserved INTEGER,unavailable INTEGER,condition TEXT,location TEXT,status TEXT,source TEXT,raw TEXT,last_movement TEXT,target INTEGER,blind INTEGER DEFAULT 0,updated TEXT);
CREATE TABLE IF NOT EXISTS offers(id INTEGER PRIMARY KEY AUTOINCREMENT,inventory_id INTEGER,qty INTEGER,mode TEXT,expiry TEXT,active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS requirements(id INTEGER PRIMARY KEY AUTOINCREMENT,org TEXT,part TEXT,qty INTEGER,needed TEXT,condition TEXT,area TEXT,notes TEXT,created TEXT,status TEXT DEFAULT 'Open');
CREATE TABLE IF NOT EXISTS invitations(id INTEGER PRIMARY KEY AUTOINCREMENT,requirement_id INTEGER,owner TEXT,inventory_id INTEGER,status TEXT DEFAULT 'Pending',qty INTEGER DEFAULT 0,reveal INTEGER DEFAULT 0,note TEXT DEFAULT '',updated TEXT);
CREATE TABLE IF NOT EXISTS transactions(id INTEGER PRIMARY KEY AUTOINCREMENT,buyer TEXT,owner TEXT,inventory_id INTEGER,offer_id INTEGER,invite_id INTEGER,qty INTEGER,mode TEXT,terms TEXT,state TEXT,created TEXT,updated TEXT,reveal INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,org TEXT,action TEXT,target TEXT,ts TEXT,detail TEXT);
CREATE TABLE IF NOT EXISTS timeline(id INTEGER PRIMARY KEY AUTOINCREMENT,transaction_id INTEGER,actor TEXT,state TEXT,ts TEXT);
"""
def now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")
def future(days=7): return (datetime.now(timezone.utc)+timedelta(days=days)).isoformat(timespec="seconds")
def days_ago(days): return (datetime.now(timezone.utc)-timedelta(days=days)).date().isoformat()
@contextmanager
def _db_connection():
    if CLOUD_CONFIG_ERROR is not None:
        raise CloudDatabaseError(str(CLOUD_CONFIG_ERROR),CLOUD_CONFIG_ERROR.code)
    if CLOUD:
        c=TursoConnection(*CLOUD)
    else:
        DB.parent.mkdir(parents=True, exist_ok=True)
        c=sqlite3.connect(DB,timeout=15)
        c.row_factory=sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    except:
        c.rollback()
        raise
    finally: c.close()

@contextmanager
def db():
    ensure_database_ready()
    with _db_connection() as c:
        yield c

def rows(c, sql, args=()): return [dict(r) for r in c.execute(sql,args).fetchall()]
def one(c,sql,args=()):
    r=c.execute(sql,args).fetchone()
    return dict(r) if r else None
def event(c,org,action,target,detail=""):
    c.execute("INSERT INTO events(org,action,target,ts,detail) VALUES(?,?,?,?,?)",(org,action,target,now(),detail))
def fail(code, detail): raise HTTPException(code,detail)
def inventory_add(c,org,p,desc,maker,qty,res,unavail,cond,loc,status,source,raw,movement,target,blind):
    return c.execute("""INSERT INTO inventory(org,part,description,maker,qty,reserved,unavailable,condition,location,status,source,raw,last_movement,target,blind,updated)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",(org,p,desc,maker,qty,res,unavail,cond,loc,status,source,raw,movement,target,int(blind),now())).lastrowid
def seed(c):
    c.executemany("INSERT INTO organisations VALUES(?,?,?,?)",ORGS)
    data=[
     ("A","6204-2RS",5,1,0,"New","Rack A-12",43,5,0),
     ("A","6305-2RS",9,0,0,"New","Rack A-07",412,3,0),
     ("A","6206-2RS",4,2,0,"New","Rack A-04",95,4,0),
     ("B","6205-2RS",8,3,1,"New","Store B-02",21,6,1),
     ("B","6205-ZZ",12,2,0,"New","Store B-05",387,4,1),
     ("B","6206-2RS",4,0,1,"New","Store B-08",201,4,0),
     ("C","6205-2RS",20,2,0,"New","Shelf C-01",14,8,1),
     ("C","6205-ZZ",15,0,0,"New","Shelf C-03",60,8,1),
     ("D","6205-ZZ",3,0,0,"Reconditioned","Shop D-02",310,1,1),
    ]
    for org,p,q,r,u,cond,loc,age,target,blind in data:
        i=inventory_add(c,org,p,CAT[p]["name"],CAT[p]["maker"],q,r,u,cond,loc,"Available","Seeded demo","Synthetic inventory",days_ago(age),target,blind)
        if org=="C": c.execute("INSERT INTO offers(inventory_id,qty,mode,expiry) VALUES(?,?,?,?)",(i,min(q-r-u,6),"Buy",future(30)))
        if org=="D": c.execute("INSERT INTO offers(inventory_id,qty,mode,expiry) VALUES(?,?,?,?)",(i,2,"Exchange",future(30)))
    for org,*_ in ORGS: event(c,org,"Workspace initialised","Demo dataset","Fictional sample data loaded.")
def expand_demo(c):
    if one(c,"SELECT value FROM app_meta WHERE key='expanded_demo_v2'"): return
    ids={}
    for org,p,q,r,u,cond,loc,age,target,blind,status in extra_inventory():
        i=inventory_add(c,org,p["id"],p["name"],p["maker"],q,r,u,cond,loc,status,
                        "Seeded demo v2","Synthetic inventory",days_ago(age),target,blind)
        ids[(org,p["id"])]=i
        if status=="Available" and ((org in ("C","D") and int(p["id"][:4])%3!=0) or (org=="B" and int(p["id"][:4])%5==0)):
            mode=MODES[(i+len(org))%3]
            c.execute("INSERT INTO offers(inventory_id,qty,mode,expiry) VALUES(?,?,?,?)",(i,min(6,q-r-u),mode,future(30)))
    # A set of example requests / owner responses / handover histories.
    examples=[("A","C","6002-2RS","Available","Owner notified","Buy"),
              ("A","D","6207-ZZ","Partially available","Accepted","Borrow"),
              ("B","C","6004-ZZ","Available","Reserved","Exchange"),
              ("C","B","6306-ZZ","Available","Handover pending","Buy"),
              ("D","A","6208-ZZ","Pending",None,"Buy"),
              ("B","D","6307-ZZ","Available","Completed","Buy")]
    for buyer,owner,part,reply,state,mode in examples:
        iid=ids[(owner,part)]
        stock=one(c,"SELECT * FROM inventory WHERE id=?",(iid,))
        if stock["status"]!="Available" or stock["qty"]-stock["reserved"]-stock["unavailable"]<3: continue
        # Seed owner opt-in for all explicitly represented sample enquiries.
        c.execute("UPDATE inventory SET blind=1 WHERE id=?",(iid,))
        req_status="Fulfilled" if state=="Completed" else "Open"
        rid=c.execute("INSERT INTO requirements(org,part,qty,needed,condition,area,notes,created,status) VALUES(?,?,?,?,?,?,?,?,?)",
          (buyer,part,3,future(9)[:10],stock["condition"],"Pune industrial cluster","Fictional preventive-maintenance request",now(),req_status)).lastrowid
        qty=0 if reply=="Pending" else 2 if reply=="Partially available" else 3
        reveal=int(state in ("Accepted","Reserved","Handover pending","Completed"))
        vid=c.execute("INSERT INTO invitations(requirement_id,owner,inventory_id,status,qty,reveal,note,updated) VALUES(?,?,?,?,?,?,?,?)",
          (rid,owner,iid,reply,qty,reveal,"Synthetic sample response" if qty else "",now())).lastrowid
        event(c,buyer,"Requirement created",f"REQ-{rid:03}",part)
        event(c,owner,"Private enquiry received",f"REQ-{rid:03}",part)
        if state:
            tid=c.execute("INSERT INTO transactions(buyer,owner,inventory_id,invite_id,qty,mode,terms,state,created,updated,reveal) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
             (buyer,owner,iid,vid,qty,mode,"Fictional demo handover terms",state,now(),now(),reveal)).lastrowid
            states=["Submitted","Owner notified","Accepted","Reserved","Handover pending","Completed"]
            for st in states[:states.index(state)+1]:
                c.execute("INSERT INTO timeline(transaction_id,actor,state,ts) VALUES(?,?,?,?)",(tid,buyer if st in states[:2] else owner,st,now()))
            if state in ("Reserved","Handover pending"):
                c.execute("UPDATE inventory SET reserved=reserved+? WHERE id=?",(qty,iid))
            if state=="Completed":
                c.execute("UPDATE inventory SET qty=qty-?,last_movement=? WHERE id=?",(qty,days_ago(1),iid))
            event(c,buyer,"Transaction submitted",f"TX-{tid:03}",mode)
            event(c,owner,"Transaction status changed",f"TX-{tid:03}",state)
    c.execute("INSERT INTO app_meta(key,value) VALUES('expanded_demo_v2','1')")

def cloud_seed_statements():
    """Prepare fictional seed data before taking a remote write lock."""
    staging=sqlite3.connect(":memory:")
    staging.row_factory=sqlite3.Row
    try:
        staging.executescript(SCHEMA)
        seed(staging)
        expand_demo(staging)
        staging.commit()
        statements=[]
        # Only fixed internal table names. Group rows to reduce network round trips.
        for table in ("organisations","inventory","offers","requirements","invitations",
                      "transactions","events","timeline","app_meta"):
            records=staging.execute(f"SELECT * FROM {table}").fetchall()
            if not records:
                continue
            fields=len(records[0])
            item="("+",".join("?" for _ in range(fields))+")"
            for i in range(0,len(records),40):
                group=records[i:i+40]
                sql=f"INSERT INTO {table} VALUES "+",".join([item]*len(group))
                params=tuple(value for row in group for value in row)
                statements.append((sql,params))
        return statements
    finally:
        staging.close()

def cloud_seed(c):
    c.batch(cloud_seed_statements())

def init():
    with _db_connection() as c:
        if CLOUD:
            present=one(c,"SELECT name FROM sqlite_master WHERE type='table' AND name='app_meta'")
            if present and one(c,"SELECT value FROM app_meta WHERE key='expanded_demo_v2'"):
                return
            # Stage before BEGIN: Turso's network transaction window is short.
            statements=cloud_seed_statements()
            c.execute("BEGIN IMMEDIATE")
            c.executescript(SCHEMA)
            if one(c,"SELECT value FROM app_meta WHERE key='expanded_demo_v2'"):
                return
            if one(c,"SELECT id FROM organisations LIMIT 1"):
                raise CloudDatabaseError("Existing database has no SpareBridge seed marker. Use a new empty Turso database or restore from backup.","DATABASE_NOT_EMPTY")
            c.batch(statements)
        else:
            c.executescript(SCHEMA)
            columns={r["name"] for r in c.execute("PRAGMA table_info(sessions)")}
            for k,definition in (("provider","TEXT DEFAULT 'demo'"),("subject","TEXT DEFAULT ''"),("email","TEXT DEFAULT ''"),("display_name","TEXT DEFAULT ''")):
                if k not in columns: c.execute(f"ALTER TABLE sessions ADD COLUMN {k} {definition}")
            if not one(c,"SELECT id FROM organisations LIMIT 1"): seed(c)
            expand_demo(c)

def ensure_database_ready():
    """Lazy, retryable initialization. No network access at module import."""
    global DB_READY_KEY
    if CLOUD_CONFIG_ERROR is not None:
        raise CloudDatabaseError(str(CLOUD_CONFIG_ERROR),CLOUD_CONFIG_ERROR.code)
    key=("cloud",CLOUD[0]) if CLOUD else ("local",str(DB))
    if DB_READY_KEY==key:
        return
    with DB_READY_LOCK:
        if DB_READY_KEY!=key:
            init()
            DB_READY_KEY=key

@app.get("/api/health", include_in_schema=False)
def database_health():
    """A public, credential-free readiness probe, not a data or identity endpoint."""
    try:
        # Check the real connection even if this worker has initialized it already.
        with db() as c:
            c.execute("SELECT 1").fetchone()
        return {"status":"ok","database":"turso" if CLOUD else "sqlite"}
    except CloudDatabaseError as exc:
        LOG.warning("SpareBridge health check failed: %s",exc.code)
        return JSONResponse({"status":"unavailable","code":exc.code,"detail":str(exc)},status_code=503)
    except sqlite3.Error:
        LOG.warning("SpareBridge local database check failed")
        return JSONResponse({"status":"unavailable","code":"LOCAL_DATABASE_ERROR","detail":"Could not initialize local storage."},status_code=503)

def free(i):
    return max(0,i["qty"]-i["reserved"]-i["unavailable"]) if i["status"]=="Available" else 0
def permitted_google_orgs(email):
    return config.allowed_google_orgs(email,[o[0] for o in ORGS])

def create_session(c,org,provider="demo",subject="",email="",display_name="",expires=None):
    token=secrets.token_urlsafe(32)
    c.execute("INSERT INTO sessions(token,org,expires,provider,subject,email,display_name) VALUES(?,?,?,?,?,?,?)",
              (token,org,expires or future(1),provider,subject,email,display_name))
    return token

def session_auth(request:Request,authorization:str=Header(default="")):
    # A Google HTTP-only cookie takes priority over a stale demo bearer token.
    cookie=request.cookies.get("sparebridge_session","")
    token=cookie or (authorization[7:].strip() if authorization.startswith("Bearer ") else "")
    if cookie and request.method not in ("GET","HEAD","OPTIONS"):
        if request.headers.get("X-SpareBridge-CSRF")!="1":
            fail(403,"Missing browser request protection.")
    with db() as c:
        r=one(c,"SELECT * FROM sessions WHERE token=? AND expires>?",(token,now()))
    if not r: fail(401,"Please sign in to SpareBridge.")
    if r["provider"]=="google":
        if not config.google_enabled() or r["org"] not in permitted_google_orgs(r["email"]): fail(401,"Google workspace access is no longer available.")
    elif r["provider"] in ("firebase","firebase_google"):
        if not (firebase.google_enabled() if r["provider"]=="firebase_google" else firebase.email_enabled()) or r["org"] not in permitted_google_orgs(r["email"]): fail(401,"Email workspace access is no longer available.")
    elif r["provider"]!="demo" or not config.demo_enabled(): fail(401,"Demo sign-in is disabled. Sign in with a verified account.")
    return r

def auth(session=Depends(session_auth)): return session["org"]

def owned(c,org,i):
    r=one(c,"SELECT * FROM inventory WHERE id=? AND org=?",(i,org))
    if not r: 
        event(c,org,"Access denied",f"Inventory #{i}","Tenant protection")
        c.commit()
        fail(404,"Inventory record not found in your organisation.")
    return r
def norm(s): return re.sub(r"[\s_-]+","",str(s or "").upper())
def resolve_part(s):
    n=norm(s)
    for p in CAT:
        if norm(p)==n: return p
    # Recognise identifiers embedded in messy descriptions without collapsing
    # an unrecognised suffix (e.g. 6205-2RSX) into a known bearing model.
    raw=str(s or "").strip().upper()
    for p in sorted(CAT,key=len,reverse=True):
        if "-" in p:
            base,suffix=p.split("-",1)
            pattern=rf"(?<![A-Z0-9]){base}[\s_-]*{suffix}(?![A-Z0-9_-])"
        else:
            pattern=rf"(?<![A-Z0-9]){p}(?![A-Z0-9_-]|[\s]+(?:2RS|ZZ|RS|Z|NR|N)\b)"
        if re.search(pattern,raw): return p
    return raw[:80]
def match_part(query,part):
    if not query: return "Network offer"
    if norm(query)==norm(part) or (resolve_part(query) in CAT and resolve_part(query)==part): return "Exact match"
    a,b=CAT.get(resolve_part(query)),CAT.get(part)
    if a and b and all(a[k]==b[k] for k in ("bore","od","width")): return "Candidate match"
    if norm(query) in norm(part): return "Text match"
    if str(query).lower() in (b or {}).get("name","").lower(): return "Text match"
    return None
def compare(query,part):
    a,b=CAT.get(resolve_part(query)),CAT.get(part)
    result=[]
    for k,label in [("bore","Bore (mm)"),("od","Outer diameter (mm)"),("width","Width (mm)"),("seal","Seal type"),("load","Sample dynamic load"),("speed","Sample speed limit")]:
        x,y=(a or {}).get(k),(b or {}).get(k)
        result.append({"label":label,"requested":x,"candidate":y,"state":"Unknown" if x is None or y is None else "Match" if x==y else "Different"})
    return result
def as_inventory(r):
    r=dict(r); r["available"]=free(r); return r
def valid_date(s):
    try: return datetime.fromisoformat(s.replace("Z","+00:00"))
    except: fail(400,"Enter a valid date.")
def validate_qty(q):
    if not isinstance(q,int) or q<1 or q>100000: fail(400,"Quantity must be a positive whole number.")
def active_offer(c,id):
    return one(c,"""SELECT o.*,i.org,i.part,i.description,i.condition,i.qty AS onhand,i.reserved,i.unavailable,i.status FROM offers o JOIN inventory i ON i.id=o.inventory_id
        WHERE o.id=? AND o.active=1 AND o.expiry>?""",(id,now()))
def offer_results(c,query="",condition="Any",qty=1,exclude=None):
    result=[]
    for o in rows(c,"SELECT o.*,i.org,i.part,i.description,i.condition,i.qty AS onhand,i.reserved,i.unavailable,i.status FROM offers o JOIN inventory i ON i.id=o.inventory_id WHERE o.active=1 AND o.expiry>?",(now(),)):
        available=min(o["qty"],max(0,o["onhand"]-o["reserved"]-o["unavailable"]))
        mt=match_part(query,o["part"])
        if o["org"]==exclude or o["status"]!="Available" or available<qty or not mt or (condition!="Any" and condition!=o["condition"]): continue
        result.append({"id":o["id"],"part":o["part"],"description":o["description"],"condition":o["condition"],"quantity":available,"mode":o["mode"],"expiry":o["expiry"],"match":mt,"region":"Pune industrial cluster","attributes":compare(query,o["part"])})
    return sorted(result,key=lambda x:{"Exact match":0,"Candidate match":1,"Text match":2,"Network offer":3}[x["match"]])

@app.get("/")
def index(): return FileResponse(ROOT/"static"/"index.html")
@app.get("/api/organisations")
def organisations():
    return [dict(zip(("id","name","role","region"),o)) for o in ORGS]

@app.get("/api/auth/config")
def auth_status():
    return {"google_enabled":config.google_enabled(), "demo_enabled":config.demo_enabled(),
            "firebase_enabled":firebase.email_enabled(), "firebase_google_enabled":firebase.google_enabled(),
            "firebase_web_config":firebase.browser_config(), "open_registration":config.open_registration(),
            "gemini_enabled":gemini.enabled(),"gemini_model":gemini.model() if gemini.enabled() else None}

class Login(BaseModel): org:str
@app.post("/api/login")
def login(body:Login,response:Response):
    if not config.demo_enabled(): fail(403,"Demo sign-in is disabled. Sign in with a verified account.")
    if body.org not in [o[0] for o in ORGS]: fail(400,"Unknown demo organisation.")
    with db() as c:
        token=create_session(c,body.org)
        event(c,body.org,"Signed in","Demo workspace")
    response.delete_cookie("sparebridge_session",path="/")
    return {"token":token}

@app.get("/api/auth/google/start")
def google_start(request:Request):
    if not config.google_enabled(): fail(503,"Google OAuth is not configured. See the setup guide.")
    # Start on the same canonical origin as the callback so the state cookie survives.
    canonical=urlparse(config.redirect_uri())
    current=urlparse(str(request.url))
    if canonical.scheme not in ("http","https") or not canonical.netloc:
        fail(503,"Google callback configuration is invalid.")
    if (current.scheme,current.netloc)!=(canonical.scheme,canonical.netloc):
        return RedirectResponse(f"{canonical.scheme}://{canonical.netloc}/api/auth/google/start",status_code=303)
    state,nonce,verifier=(secrets.token_urlsafe(32),secrets.token_urlsafe(32),secrets.token_urlsafe(64))
    with db() as c:
        c.execute("DELETE FROM oauth_attempts WHERE expires<=?",(now(),))
        expires=(datetime.now(timezone.utc)+timedelta(minutes=10)).isoformat(timespec="seconds")
        c.execute("INSERT INTO oauth_attempts VALUES(?,?,?,?)",(state,nonce,verifier,expires))
    response=RedirectResponse(config.authorization_url(state,nonce,verifier),status_code=303)
    response.set_cookie("sparebridge_oauth_state",state,max_age=600,httponly=True,
                         samesite="lax",secure=config.secure_cookie(),path="/api/auth/google/callback")
    return response

def oauth_result(status):
    response=RedirectResponse("/?google="+status,status_code=303)
    response.delete_cookie("sparebridge_oauth_state",path="/api/auth/google/callback")
    return response

@app.get("/api/auth/google/callback")
def google_callback(request:Request, state:str="",code:str="",error:str=""):
    cookie=request.cookies.get("sparebridge_oauth_state","")
    if not config.google_enabled() or not state or not cookie or not secrets.compare_digest(state,cookie):
        return oauth_result("invalid_state")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        attempt=one(c,"SELECT * FROM oauth_attempts WHERE state=? AND expires>?",(state,now()))
        c.execute("DELETE FROM oauth_attempts WHERE state=?",(state,))
    if not attempt or not code or error: return oauth_result("cancelled")
    try:
        identity=config.verify_google_code(code,attempt["nonce"],attempt["verifier"])
        permitted=permitted_google_orgs(identity["email"])
        if not permitted: return oauth_result("not_allowed")
        org=permitted[0]
        with db() as c:
            prior=request.cookies.get("sparebridge_session","")
            if prior: c.execute("DELETE FROM sessions WHERE token=?",(prior,))
            token=create_session(c,org,"google",identity["sub"],identity["email"],identity["name"])
            event(c,org,"Google sign-in","Workspace","Verified Google identity")
        response=oauth_result("success")
        response.set_cookie("sparebridge_session",token,max_age=86400,httponly=True,
                            samesite="lax",secure=config.secure_cookie(),path="/")
        return response
    except Exception:
        # Don't return upstream responses or secrets to the browser.
        return oauth_result("failed")

# Email/password accounts use Firebase, not Google OAuth. The browser
# receives only a SpareBridge session cookie, never the Firebase tokens.
class EmailAuth(BaseModel):
    email: str = ""
    password: SecretStr = SecretStr("")


def firebase_guard(request,action):
    if not (firebase.google_enabled() if action=="google" else firebase.email_enabled()):
        fail(503,"This Firebase sign-in method is not configured. Run python setup_firebase.py.")
    if request.headers.get("X-SpareBridge-CSRF")!="1":
        fail(403,"Missing browser request protection.")
    if request.url.scheme!="https" and request.url.hostname not in ("localhost","127.0.0.1","::1"):
        fail(403,"Email login requires HTTPS outside local development.")
    address=request.client.host if request.client else "unknown"
    if not firebase.rate_allowed(address,action):
        fail(429,"Too many attempts. Wait a minute and try again.")


def email_input(body, password_required=True, registering=False):
    email=body.email.strip().lower()
    if len(email)>254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",email):
        fail(400,"Enter a valid email address.")
    password=body.password.get_secret_value()
    if password_required and (not password or len(password)>4096):
        fail(400,"Enter a valid SpareBridge password.")
    if registering and len(password)<8:
        fail(400,"Choose a SpareBridge password of at least 8 characters.")
    return email,password


def firebase_error(exc):
    if exc.code in {"INVALID_LOGIN_CREDENTIALS","EMAIL_NOT_FOUND","INVALID_PASSWORD","USER_DISABLED","INVALID_CREDENTIAL"}:
        fail(401,"Email or SpareBridge password is incorrect, or the account is disabled.")
    if exc.code in {"EMAIL_EXISTS"}:
        fail(400,"Cannot create this account. Try signing in or resetting your password.")
    if exc.code in {"WEAK_PASSWORD","PASSWORD_DOES_NOT_MEET_REQUIREMENTS"}:
        fail(400,"Choose a stronger password that meets Firebase's password policy.")
    if exc.code in {"TOO_MANY_ATTEMPTS_TRY_LATER","QUOTA_EXCEEDED"}:
        fail(429,"Firebase is limiting requests. Try again later.")
    if exc.code in {"OPERATION_NOT_ALLOWED","API_KEY_INVALID","PROJECT_NOT_FOUND","NOT_CONFIGURED","CONFIGURATION_NOT_FOUND","API_KEY_SERVICE_BLOCKED"}:
        fail(503,"Check your Firebase project, Web API key, and Email/Password sign-in setting.")
    if exc.code=="TOKEN_VERIFICATION_FAILED":
        fail(401,"Could not verify the Firebase identity. Check that the project ID matches the Web API key.")
    fail(502,"Firebase could not complete the request. Check your internet connection, settings and quota.")


@app.post("/api/auth/firebase/register")
def firebase_register(body:EmailAuth,request:Request):
    firebase_guard(request,"register")
    email,password=email_input(body,registering=True)
    # Non-members cannot create a local workspace session in locked mode.
    if not permitted_google_orgs(email):
        fail(403,"This email does not have access to a SpareBridge workspace.")
    try:
        result=firebase.password_request("signUp",email,password)
        try:
            firebase.send_verification(result.get("idToken"))
        except firebase.AuthError:
            return {"status":"verification_pending","message":"Account created, but the email could not be sent. Use Resend verification on the sign-in page."}
    except firebase.AuthError as exc:
        firebase_error(exc)
    return {"status":"verification_sent","message":"Account created. Open your email verification link, then sign in."}


@app.post("/api/auth/firebase/login")
def firebase_login(body:EmailAuth,request:Request,response:Response):
    firebase_guard(request,"login")
    email,password=email_input(body)
    try:
        result=firebase.password_request("signInWithPassword",email,password)
        identity=firebase.verify_identity(result.get("idToken"))
    except firebase.AuthError as exc:
        firebase_error(exc)
    return create_firebase_session(identity,request,response,"firebase")


class FirebaseGoogleToken(BaseModel):
    id_token: SecretStr = SecretStr("")


@app.post("/api/auth/firebase/google")
def firebase_google_login(body:FirebaseGoogleToken,request:Request,response:Response):
    firebase_guard(request,"google")
    token=body.id_token.get_secret_value()
    try:
        identity=firebase.verify_identity(token,expected_provider="google.com")
    except firebase.AuthError as exc:
        firebase_error(exc)
    return create_firebase_session(identity,request,response,"firebase_google")


def create_firebase_session(identity,request,response,provider):
    if not identity["verified"]:
        fail(403,"Your Google account email must be verified." if provider=="firebase_google" else "Verify your email before signing in. Use Resend verification if needed.")
    permitted=permitted_google_orgs(identity["email"])
    if not permitted:
        fail(403,"This verified email does not have access to a SpareBridge workspace.")
    org=permitted[0]
    expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat(timespec="seconds")
    with db() as c:
        prior=request.cookies.get("sparebridge_session","")
        bearer=request.headers.get("Authorization","")
        # Remove a prior session from this browser without storing provider tokens.
        for old in (prior,bearer[7:].strip() if bearer.startswith("Bearer ") else ""):
            if old: c.execute("DELETE FROM sessions WHERE token=?",(old,))
        token=create_session(c,org,provider,identity["sub"],identity["email"],identity["name"],expires)
        event(c,org,"Google sign-in" if provider=="firebase_google" else "Email sign-in","Workspace","Verified Firebase identity")
    response.set_cookie("sparebridge_session",token,max_age=3600,httponly=True,
                        samesite="lax",secure=bool(os.getenv("VERCEL")=="1" or request.url.scheme=="https"),path="/")
    return {"ok":True}


@app.post("/api/auth/firebase/resend")
def firebase_resend(body:EmailAuth,request:Request):
    firebase_guard(request,"resend")
    email,password=email_input(body)
    try:
        result=firebase.password_request("signInWithPassword",email,password)
        token=result.get("idToken")
        identity=firebase.verify_identity(token)
        if identity["verified"]:
            return {"message":"Your email is already verified. You can sign in."}
        firebase.send_verification(token)
    except firebase.AuthError as exc:
        firebase_error(exc)
    return {"message":"Verification email sent. Check your inbox and spam folder."}


@app.post("/api/auth/firebase/reset-password")
def firebase_reset_password(body:EmailAuth,request:Request):
    firebase_guard(request,"reset")
    email,_=email_input(body,password_required=False)
    try:
        firebase.send_reset(email)
    except firebase.AuthError as exc:
        firebase_error(exc)
    return {"message":"If an account exists, Firebase will send a password reset link. Check your inbox."}


@app.post("/api/auth/switch")
def switch_workspace(body:Login,session=Depends(session_auth)):
    allowed=permitted_google_orgs(session["email"]) if session["provider"] in ("google","firebase","firebase_google") else [o[0] for o in ORGS]
    if body.org not in allowed: fail(403,"You do not have access to this organisation.")
    with db() as c:
        c.execute("UPDATE sessions SET org=? WHERE token=?",(body.org,session["token"]))
        event(c,body.org,"Switched workspace","Organisation")
    return {"ok":True}

@app.post("/api/auth/logout")
def logout(response:Response,session=Depends(session_auth)):
    with db() as c: c.execute("DELETE FROM sessions WHERE token=?",(session["token"],))
    response.delete_cookie("sparebridge_session",path="/")
    return {"ok":True}

@app.get("/api/me")
def me(session=Depends(session_auth)):
    with db() as c: result=one(c,"SELECT * FROM organisations WHERE id=?",(session["org"],))
    allowed=permitted_google_orgs(session["email"]) if session["provider"] in ("google","firebase","firebase_google") else [o[0] for o in ORGS]
    result.update({"provider":session["provider"],"display_name":session["display_name"] or result["name"],
                   "email":session["email"],"allowed_orgs":allowed})
    return result

class AISearch(BaseModel):
    query:str=Field(min_length=1,max_length=250)
    consent:bool=False

@app.post("/api/ai/suggest")
def ai_suggestions(body:AISearch,session=Depends(session_auth)):
    if not gemini.enabled(): fail(503,"Gemini API key is not configured. See .env.example.")
    if not body.consent: fail(400,"Confirm that the search text may be sent to Gemini.")
    if not gemini.rate_allowed(session["org"]): fail(429,"Please wait a few seconds before another AI request.")
    try:
        candidates=gemini.suggest(body.query,PARTS)
    except Exception:
        fail(502,"Gemini is unavailable. Check your API key, configured model and quota. Normal PartDNA search still works.")
    # Validate again independently. Never rely on model output as an engineering or stock verdict.
    suggestions=[]
    for item in candidates:
        if not isinstance(item,dict) or item.get("part_id") not in CAT: continue
        part=CAT[item["part_id"]]
        suggestions.append({"part_id":part["id"],"name":part["name"],"reason":str(item.get("reason",""))[:280],
                            "attributes":compare(body.query,part["id"])})
    return {"suggestions":suggestions[:5],"model":gemini.model(),
            "disclaimer":"AI catalogue suggestions only. Verify manufacturer specifications and engineering suitability. No private inventory was sent."}

@app.get("/api/catalogue")
def catalogue(org=Depends(auth)): return PARTS
@app.get("/api/inventory")
def inventory(org=Depends(auth)):
    with db() as c: return [as_inventory(i) for i in rows(c,"SELECT * FROM inventory WHERE org=? ORDER BY id DESC",(org,))]
@app.get("/api/inventory/{id}")
def inventory_detail(id:int,org=Depends(auth)):
    with db() as c: return as_inventory(owned(c,org,id))
class InventoryInput(BaseModel):
    part:str=Field(min_length=1,max_length=80)
    description:str=""
    maker:str=""
    qty:int=Field(ge=0,le=100000)
    reserved:int=Field(default=0,ge=0)
    unavailable:int=Field(default=0,ge=0)
    condition:str="Unknown"
    location:str=""
    status:str="Available"
    source:str="Manual entry"
    raw:str=""
    last_movement:str=""
    target:int=Field(default=0,ge=0)
    blind:bool=False
def validated_record(b):
    if b.reserved+b.unavailable>b.qty: fail(400,"Reserved and unavailable quantities exceed on-hand quantity.")
    if b.condition not in CONDITIONS or b.status not in ["Available","Reserved","Quarantined","Damaged","Obsolete","Unknown"]: fail(400,"Invalid stock status or condition.")
    if b.last_movement: valid_date(b.last_movement)
    return resolve_part(b.part),b.description or CAT.get(resolve_part(b.part),{}).get("name","Uncatalogued part")
@app.post("/api/inventory")
def add_inventory(b:InventoryInput,org=Depends(auth)):
    p,d=validated_record(b)
    with db() as c:
        i=inventory_add(c,org,p,d,b.maker,b.qty,b.reserved,b.unavailable,b.condition,b.location,b.status,b.source,b.raw,b.last_movement or days_ago(0),b.target,b.blind)
        event(c,org,"Inventory record reviewed",f"Inventory #{i}",p)
        return {"id":i}
@app.patch("/api/inventory/{id}")
def edit_inventory(id:int,b:InventoryInput,org=Depends(auth)):
    p,d=validated_record(b)
    with db() as c:
        r=owned(c,org,id)
        # Do not allow stock edits to undo reservations.
        if b.reserved<r["reserved"]: fail(400,"Reserved units cannot be reduced through inventory editing.")
        c.execute("""UPDATE inventory SET part=?,description=?,maker=?,qty=?,reserved=?,unavailable=?,condition=?,location=?,status=?,last_movement=?,target=?,blind=?,updated=? WHERE id=?""",(p,d,b.maker,b.qty,b.reserved,b.unavailable,b.condition,b.location,b.status,b.last_movement or days_ago(0),b.target,int(b.blind),now(),id))
        event(c,org,"Inventory updated",f"Inventory #{id}",p)
        return {"id":id}

ALIASES={
 "part":["part","part number","part no","part_number","sku","code","item code","item","model","part id"],
 "description":["description","part description","material","name","item name"],
 "qty":["qty","quantity","on hand","on_hand_qty","stock","count","balance"],
 "maker":["maker","manufacturer","brand"],"location":["location","bin","warehouse","rack"],
 "condition":["condition","quality"],"reserved":["reserved","reserved_qty"],"unavailable":["unavailable","damaged","quarantined"],
 "last_movement":["last movement","last_movement","last used","movement date"],"target":["target","target qty","minimum","min"],"status":["status","stock status"]
}
def fields_from_raw(raw,filename):
    normalized={str(k).lower().strip().replace("_"," "):v for k,v in raw.items()}
    def val(key,default=""):
        for a in ALIASES[key]:
            if a.replace("_"," ") in normalized and normalized[a.replace("_"," ")] not in (None,""): return str(normalized[a.replace("_"," ")]).strip()
        return default
    flags=[]
    def integer(key,default=0):
        s=val(key)
        if not s:
            if key=="qty": flags.append("Missing quantity")
            return default
        try:
            n=float(s)
            if n<0 or not n.is_integer() or n>100000: raise ValueError
            return int(n)
        except: flags.append("Invalid "+key); return default
    part=resolve_part(val("part") or val("description"))
    if not part: flags.append("Missing part number")
    elif part not in CAT: flags.append("Uncatalogued part")
    qty,res,un=integer("qty"),integer("reserved"),integer("unavailable")
    if res+un>qty: flags.append("Reserved/unavailable exceed quantity")
    cond=val("condition","Unknown").capitalize()
    if cond not in CONDITIONS: flags.append("Unknown condition");cond="Unknown"
    status=val("status","Unknown").capitalize()
    if status not in ["Available","Reserved","Quarantined","Damaged","Obsolete","Unknown"]: flags.append("Unknown status");status="Unknown"
    movement=val("last_movement",days_ago(0))[:10]
    try: datetime.fromisoformat(movement)
    except: flags.append("Invalid movement date");movement=days_ago(0)
    return {"part":part,"description":val("description",CAT.get(part,{}).get("name","")),"maker":val("maker"),"qty":qty,"reserved":res,"unavailable":un,"condition":cond,"location":val("location"),"status":status,"source":filename,"raw":json.dumps(raw,default=str),"last_movement":movement,"target":integer("target"),"blind":False,"flags":flags}
@app.post("/api/import/preview")
async def import_preview(file:UploadFile=File(...),org=Depends(auth)):
    content=await file.read(3_000_001)
    if len(content)>3_000_000: fail(400,"Maximum file size is 3 MB.")
    name=file.filename or "inventory.csv"
    try:
        if name.lower().endswith(".csv"):
            reader=csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
            raw=list(reader)
        elif name.lower().endswith(".xlsx"):
            w=load_workbook(io.BytesIO(content),read_only=True,data_only=True)
            it=w.active.values; headers=next(it); raw=[dict(zip(headers,r)) for r in it if any(x is not None for x in r)]; w.close()
        else: fail(400,"Use a CSV or XLSX file.")
        if not raw or len(raw)>500: fail(400,"Upload 1–500 inventory rows.")
    except HTTPException: raise
    except Exception: fail(400,"File could not be parsed. Check the template and file format.")
    result=[fields_from_raw(r,name) for r in raw]
    seen=set()
    for r in result:
        key=(r["part"],r["location"])
        if key in seen: r["flags"].append("Possible duplicate")
        seen.add(key)
    return {"rows":result,"total":len(result),"flagged":sum(bool(r["flags"]) for r in result)}
class Batch(BaseModel): rows:list[InventoryInput]=Field(min_length=1,max_length=500)
@app.post("/api/import/commit")
def import_commit(b:Batch,org=Depends(auth)):
    clean=[validated_record(r) for r in b.rows]
    with db() as c:
        if CLOUD:
            statement="""INSERT INTO inventory(org,part,description,maker,qty,reserved,unavailable,condition,location,status,source,raw,last_movement,target,blind,updated)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
            c.executemany(statement,[(org,p,d,r.maker,r.qty,r.reserved,r.unavailable,r.condition,r.location,r.status,r.source,r.raw,r.last_movement or days_ago(0),r.target,int(r.blind),now()) for (p,d),r in zip(clean,b.rows)])
        else:
            for (p,d),r in zip(clean,b.rows):
                inventory_add(c,org,p,d,r.maker,r.qty,r.reserved,r.unavailable,r.condition,r.location,r.status,r.source,r.raw,r.last_movement or days_ago(0),r.target,r.blind)
        event(c,org,"Inventory imported","GhostStock",f"{len(clean)} reviewed records")
    return {"imported":len(clean)}

@app.get("/api/search")
def search(q:str="",condition:str="Any",qty:int=1,org=Depends(auth)):
    validate_qty(qty)
    with db() as c:
        public=offer_results(c,q,condition,qty,org)
        local=[{**as_inventory(i),"match":match_part(q,i["part"])} for i in rows(c,"SELECT * FROM inventory WHERE org=?",(org,)) if match_part(q,i["part"]) and free(i)>=qty and (condition=="Any" or i["condition"]==condition)]
    return {"offers":public,"internal":local,"target":CAT.get(resolve_part(q)), "catalogue":[{"part":p["id"],"match":match_part(q,p["id"]),"attributes":compare(q,p["id"])} for p in PARTS if q and match_part(q,p["id"])]}
class Req(BaseModel):
    part:str=Field(min_length=1,max_length=80); qty:int=Field(ge=1,le=100000); needed:str; condition:str="Any"; area:str="Pune industrial cluster"; notes:str=""
@app.post("/api/requirements")
def requirement(b:Req,org=Depends(auth)):
    valid_date(b.needed)
    if b.condition not in CONDITIONS+["Any"]: fail(400,"Invalid condition.")
    p=resolve_part(b.part)
    with db() as c:
        i=c.execute("INSERT INTO requirements(org,part,qty,needed,condition,area,notes,created) VALUES(?,?,?,?,?,?,?,?)",(org,p,b.qty,b.needed,b.condition,b.area,b.notes,now())).lastrowid
        event(c,org,"Requirement created",f"REQ-{i:03}",p)
    return {"id":i}
@app.post("/api/requirements/{id}/invite")
def invite(id:int,org=Depends(auth)):
    with db() as c:
        r=one(c,"SELECT * FROM requirements WHERE id=? AND org=?",(id,org))
        if not r: fail(404,"Requirement not found.")
        if r["status"]!="Open": fail(400,"Requirement is closed.")
        count=0
        candidates=rows(c,"SELECT * FROM inventory WHERE org<>? AND blind=1",(org,))
        # One invitation per organisation, prioritising an exact part and usable stock.
        candidates.sort(key=lambda i:(match_part(r["part"],i["part"])!="Exact match",-free(i)))
        used={x["owner"] for x in rows(c,"SELECT owner FROM invitations WHERE requirement_id=?",(id,))}
        for i in candidates:
            if not free(i) or not match_part(r["part"],i["part"]) or i["org"] in used or (r["condition"]!="Any" and r["condition"]!=i["condition"]): continue
            c.execute("INSERT INTO invitations(requirement_id,owner,inventory_id,updated) VALUES(?,?,?,?)",(id,i["org"],i["id"],now()))
            used.add(i["org"]);count+=1
            event(c,i["org"],"Private enquiry received",f"REQ-{id:03}",r["part"])
        event(c,org,"BlindMatch enquiry sent",f"REQ-{id:03}","Sent to opted-in participants")
    # Do not disclose even the number of private inventory matches before a reply.
    return {"message":"Enquiry sent to eligible opted-in participants. Replies appear after owners respond."}
@app.get("/api/requirements")
def requirements(org=Depends(auth)):
    with db() as c:
        result=rows(c,"SELECT * FROM requirements WHERE org=? ORDER BY id DESC",(org,))
        for r in result:
            replies=[]
            for x in rows(c,"SELECT v.*,i.part,i.condition FROM invitations v JOIN inventory i ON i.id=v.inventory_id WHERE v.requirement_id=? AND v.status<>'Pending'",(r["id"],)):
                allow=x["status"] in ("Available","Partially available")
                replies.append({"id":x["id"],"status":x["status"],"quantity":x["qty"] if allow else 0,"owner":one(c,"SELECT name FROM organisations WHERE id=?",(x["owner"],))["name"] if x["reveal"] else "Private participant","part":x["part"] if allow else None,"condition":x["condition"] if allow else None,"match":match_part(r["part"],x["part"]) if allow else None,"note":x["note"],"updated":x["updated"]})
            r["responses"]=replies
        return result
@app.get("/api/inbox")
def inbox(org=Depends(auth)):
    with db() as c:
        result=rows(c,"""SELECT v.id,v.status,v.qty,v.reveal,v.note,v.updated,r.id AS requirement_id,r.part AS requested,r.qty AS requested_qty,r.needed,r.condition AS requested_condition,r.area,r.notes,i.id AS inventory_id,i.part,i.condition,i.qty AS onhand,i.reserved,i.unavailable,i.status AS stock_status FROM invitations v JOIN requirements r ON v.requirement_id=r.id JOIN inventory i ON i.id=v.inventory_id WHERE v.owner=? ORDER BY v.id DESC""",(org,))
        for x in result:
            x["available"]=max(0,x["onhand"]-x["reserved"]-x["unavailable"]) if x["stock_status"]=="Available" else 0
            x["match"]=match_part(x["requested"],x["part"])
        return result
class Reply(BaseModel): status:str; qty:int=0; reveal:bool=False; note:str=""
@app.post("/api/inbox/{id}/respond")
def reply(id:int,b:Reply,org=Depends(auth)):
    if b.status not in ["Available","Partially available","Unavailable","Need clarification"]: fail(400,"Invalid response.")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        v=one(c,"SELECT * FROM invitations WHERE id=? AND owner=?",(id,org))
        if not v: fail(404,"Enquiry not found.")
        i=owned(c,org,v["inventory_id"]); r=one(c,"SELECT * FROM requirements WHERE id=?",(v["requirement_id"],))
        if r["status"]!="Open": fail(400,"Requirement is closed.")
        q=b.qty if b.status in ("Available","Partially available") else 0
        if q<0 or q>min(free(i),r["qty"]) or (b.status=="Available" and q!=r["qty"]) or (b.status=="Partially available" and not 0<q<r["qty"]): fail(400,"Confirm a valid quantity within current availability and the requested amount.")
        c.execute("UPDATE invitations SET status=?,qty=?,reveal=?,note=?,updated=? WHERE id=?",(b.status,q,int(b.reveal),b.note[:500],now(),id))
        event(c,org,"Availability response sent",f"REQ-{r['id']:03}",b.status)
        event(c,r["org"],"Private response received",f"REQ-{r['id']:03}",b.status)
    return {"ok":True}
@app.get("/api/deadstock")
def deadstock(org=Depends(auth)):
    with db() as c:
        result=[]
        for i in rows(c,"SELECT * FROM inventory WHERE org=?",(org,)):
            try: age=(datetime.now(timezone.utc).date()-datetime.fromisoformat(i["last_movement"]).date()).days
            except: age=0
            reasons=[]
            if age>=180: reasons.append(f"No recorded movement for {age} days")
            if i["qty"]>i["target"]: reasons.append(f"On hand exceeds target ({i['target']} units)")
            if i["status"]=="Obsolete": reasons.append("Marked obsolete by owner")
            if reasons:
                listed=one(c,"SELECT SUM(qty) AS q FROM offers WHERE inventory_id=? AND active=1 AND expiry>?",(i["id"],now()))["q"] or 0
                result.append({**as_inventory(i),"age":age,"reasons":reasons,"listed":listed})
        return result
class Offer(BaseModel): inventory_id:int; qty:int=Field(ge=1); mode:str; days:int=Field(default=7,ge=1,le=30)
@app.post("/api/offers")
def offer(b:Offer,org=Depends(auth)):
    if b.mode not in MODES: fail(400,"Invalid exchange mode.")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        i=owned(c,org,b.inventory_id)
        already=one(c,"SELECT COALESCE(SUM(qty),0) AS q FROM offers WHERE inventory_id=? AND active=1 AND expiry>?",(i["id"],now()))["q"]
        if b.qty>free(i)-already: fail(400,"Quantity exceeds unlisted, available stock.")
        oid=c.execute("INSERT INTO offers(inventory_id,qty,mode,expiry) VALUES(?,?,?,?)",(i["id"],b.qty,b.mode,future(b.days))).lastrowid
        event(c,org,"Owner approved a network offer",f"Offer #{oid}",f"{b.qty} units • {b.mode}")
        return {"id":oid}
@app.get("/api/offers")
def own_offers(org=Depends(auth)):
    with db() as c: return rows(c,"SELECT o.*,i.part,i.condition,i.description FROM offers o JOIN inventory i ON i.id=o.inventory_id WHERE i.org=? ORDER BY o.id DESC",(org,))
@app.delete("/api/offers/{id}")
def withdraw(id:int,org=Depends(auth)):
    with db() as c:
        o=one(c,"SELECT o.id FROM offers o JOIN inventory i ON i.id=o.inventory_id WHERE o.id=? AND i.org=?",(id,org))
        if not o: fail(404,"Offer not found.")
        c.execute("UPDATE offers SET active=0 WHERE id=?",(id,));event(c,org,"Offer withdrawn",f"Offer #{id}")
    return {"ok":True}

class Transaction(BaseModel):
    offer_id: Optional[int] = None
    invite_id: Optional[int] = None
    qty: int = Field(ge=1)
    mode: str
    terms: str = ""
@app.post("/api/transactions")
def transaction(b:Transaction,org=Depends(auth)):
    if b.mode not in MODES or (b.offer_id is None)==(b.invite_id is None): fail(400,"Choose an offer or confirmed response and a valid mode.")
    if b.mode in ("Borrow","Exchange") and not b.terms.strip(): fail(400,"Add return-date or exchange terms.")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if b.offer_id:
            o=active_offer(c,b.offer_id)
            if not o or o["org"]==org or o["mode"]!=b.mode or o["status"]!="Available" or b.qty>min(o["qty"],max(0,o["onhand"]-o["reserved"]-o["unavailable"])): fail(400,"Offer is not currently available.")
            owner,i,reveal=o["org"],o["inventory_id"],0
        else:
            v=one(c,"SELECT v.*,r.org AS buyer,r.status AS req_status FROM invitations v JOIN requirements r ON r.id=v.requirement_id WHERE v.id=? AND r.org=?",(b.invite_id,org))
            if not v or v["req_status"]!="Open" or v["status"] not in ["Available","Partially available"] or v["qty"]<b.qty or v["updated"]<(datetime.now(timezone.utc)-timedelta(days=1)).isoformat(timespec="seconds"): fail(400,"Private confirmation is unavailable or expired.")
            irow=one(c,"SELECT * FROM inventory WHERE id=?",(v["inventory_id"],))
            if free(irow)<b.qty: fail(400,"Stock is no longer available.")
            owner,i,reveal=v["owner"],v["inventory_id"],v["reveal"]
        ts=now()
        id=c.execute("INSERT INTO transactions(buyer,owner,inventory_id,offer_id,invite_id,qty,mode,terms,state,created,updated,reveal) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(org,owner,i,b.offer_id,b.invite_id,b.qty,b.mode,b.terms[:600],"Owner notified",ts,ts,reveal)).lastrowid
        for state in ("Submitted","Owner notified"): c.execute("INSERT INTO timeline(transaction_id,actor,state,ts) VALUES(?,?,?,?)",(id,org,state,ts))
        event(c,org,"Transaction submitted",f"TX-{id:03}",b.mode)
        event(c,owner,"Transaction received",f"TX-{id:03}",b.mode)
        return {"id":id}
def tx_view(c,t,org):
    if t["buyer"]==org:
        other=one(c,"SELECT name FROM organisations WHERE id=?",(t["owner"],))["name"] if t["reveal"] else "Private participant"
    else: other=one(c,"SELECT name FROM organisations WHERE id=?",(t["buyer"],))["name"]
    result={k:t[k] for k in ["id","qty","mode","terms","state","created","updated","part","condition"]}
    result.update({"direction":"Outgoing" if t["buyer"]==org else "Incoming","counterparty":other,"actions":actions(t,org),"timeline":[{"state":r["state"],"ts":r["ts"],"actor":"Your organisation" if r["actor"]==org else "Counterparty"} for r in rows(c,"SELECT * FROM timeline WHERE transaction_id=? ORDER BY id",(t["id"],))]})
    return result
def actions(t,org):
    owner=t["owner"]==org; s=t["state"]
    if s=="Owner notified": return ["Accepted","Rejected","Clarification needed"] if owner else ["Cancelled"]
    if s=="Clarification needed": return ["Accepted","Rejected"] if owner else ["Owner notified","Cancelled"]
    if s=="Accepted": return ["Reserved","Rejected"] if owner else ["Cancelled"]
    if s=="Reserved": return ["Handover pending","Cancelled"] if owner else ["Cancelled"]
    if s=="Handover pending": return ["Completed","Cancelled"] if owner else ["Cancelled"]
    return []
@app.get("/api/transactions")
def transactions(org=Depends(auth)):
    with db() as c:
        ts=rows(c,"SELECT t.*,i.part,i.condition FROM transactions t JOIN inventory i ON i.id=t.inventory_id WHERE t.buyer=? OR t.owner=? ORDER BY t.id DESC",(org,org))
        return [tx_view(c,t,org) for t in ts]
class Transition(BaseModel): state:str
@app.patch("/api/transactions/{id}")
def transition(id:int,b:Transition,org=Depends(auth)):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        t=one(c,"SELECT * FROM transactions WHERE id=? AND (buyer=? OR owner=?)",(id,org,org))
        if not t: fail(404,"Transaction not found.")
        if b.state not in actions(t,org): fail(400,"This status change is not permitted.")
        i=one(c,"SELECT * FROM inventory WHERE id=?",(t["inventory_id"],))
        reveal=t["reveal"]
        if b.state=="Accepted": reveal=1
        if b.state=="Reserved":
            if free(i)<t["qty"]: fail(409,"Insufficient available stock. Another request may have reserved it.")
            if t["offer_id"]:
                o=active_offer(c,t["offer_id"])
                if not o or o["qty"]<t["qty"]: fail(409,"Offer expired or insufficient offerable quantity.")
                c.execute("UPDATE offers SET qty=qty-? WHERE id=?",(t["qty"],t["offer_id"]))
            c.execute("UPDATE inventory SET reserved=reserved+?,updated=? WHERE id=?",(t["qty"],now(),i["id"]))
        if t["state"] in ("Reserved","Handover pending") and b.state in ("Completed","Cancelled"):
            c.execute("UPDATE inventory SET reserved=reserved-?,qty=qty-?,last_movement=?,updated=? WHERE id=?",(t["qty"],t["qty"] if b.state=="Completed" else 0,days_ago(0),now(),i["id"]))
            if b.state=="Cancelled" and t["offer_id"]: c.execute("UPDATE offers SET qty=qty+? WHERE id=?",(t["qty"],t["offer_id"]))
        c.execute("UPDATE transactions SET state=?,updated=?,reveal=? WHERE id=?",(b.state,now(),reveal,id))
        c.execute("INSERT INTO timeline(transaction_id,actor,state,ts) VALUES(?,?,?,?)",(id,org,b.state,now()))
        for a in {t["buyer"],t["owner"]}: event(c,a,"Transaction status changed",f"TX-{id:03}",b.state)
    return {"ok":True}
@app.get("/api/audit")
def audit(org=Depends(auth)):
    with db() as c: return rows(c,"SELECT action,target,ts,detail FROM events WHERE org=? ORDER BY id DESC LIMIT 100",(org,))
@app.get("/api/dashboard")
def dashboard(org=Depends(auth)):
    with db() as c:
        i=rows(c,"SELECT * FROM inventory WHERE org=?",(org,))
        return {"inventory":len(i),"units":sum(free(x) for x in i),"requirements":one(c,"SELECT COUNT(*) AS n FROM requirements WHERE org=? AND status='Open'",(org,))["n"],"inbox":one(c,"SELECT COUNT(*) AS n FROM invitations WHERE owner=? AND status='Pending'",(org,))["n"],"transactions":one(c,"SELECT COUNT(*) AS n FROM transactions WHERE (buyer=? OR owner=?) AND state NOT IN ('Completed','Rejected','Cancelled')",(org,org))["n"],"network_offers":len(offer_results(c,exclude=org)),"surplus":sum(x["qty"]>x["target"] or (x["last_movement"] and x["last_movement"]<days_ago(180)) for x in i),"activity":rows(c,"SELECT action,target,ts,detail FROM events WHERE org=? ORDER BY id DESC LIMIT 5",(org,))}
@app.post("/api/reset")
def reset(response:Response,org=Depends(auth)):
    if not config.demo_enabled(): fail(403,"Reset is only available in demo mode.")
    with db() as c:
        tables=("timeline","events","transactions","invitations","requirements","offers","inventory","organisations","sessions","oauth_attempts","app_meta","sqlite_sequence")
        if CLOUD:
            c.batch([(f"DELETE FROM {t}",()) for t in tables])
            cloud_seed(c)
        else:
            for t in tables: c.execute(f"DELETE FROM {t}")
            seed(c)
            expand_demo(c)
    response.delete_cookie("sparebridge_session",path="/")
    return {"ok":True}

@app.get("/api/sample.csv")
def sample_csv(): return FileResponse(ROOT/"data"/"sample_inventory.csv",filename="sample_inventory.csv",media_type="text/csv")

class CloseRequirement(BaseModel): status:str
@app.post("/api/requirements/{id}/close")
def close_requirement(id:int,b:CloseRequirement,org=Depends(auth)):
    if b.status not in ("Fulfilled","Partially fulfilled","Not found","Expired","Cancelled"): fail(400,"Invalid final outcome.")
    with db() as c:
        r=one(c,"SELECT * FROM requirements WHERE id=? AND org=?",(id,org))
        if not r: fail(404,"Requirement not found.")
        if r["status"]!="Open": fail(400,"Requirement is already closed.")
        c.execute("UPDATE requirements SET status=? WHERE id=?",(b.status,id))
        event(c,org,"Requirement closed",f"REQ-{id:03}",b.status)
    return {"ok":True}

@app.get("/api/extended-sample.csv")
def extended_sample_csv(): return FileResponse(ROOT/"data"/"extended_inventory.csv",filename="extended_inventory.csv",media_type="text/csv")


