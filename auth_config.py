"""Server-only settings and Google OAuth helpers."""
import os, json, base64, hashlib
from pathlib import Path
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env", override=False)
except ImportError:
    pass

def demo_enabled():
    return os.getenv("SPAREBRIDGE_DEMO_LOGIN", "true").strip().lower() in ("1","true","yes")

def open_registration():
    # Separate from guest demo mode: verified accounts can join the fictional
    # network without an explicit membership list. Never use for real data.
    return os.getenv("SPAREBRIDGE_OPEN_REGISTRATION", "false").strip().lower() in ("1","true","yes")

def google_client_id():
    return os.getenv("GOOGLE_CLIENT_ID","").strip()

def google_client_secret():
    return os.getenv("GOOGLE_CLIENT_SECRET","").strip()

def redirect_uri():
    return os.getenv("GOOGLE_REDIRECT_URI","http://localhost:8000/api/auth/google/callback").strip()

def google_enabled():
    return bool(google_client_id() and google_client_secret())

def secure_cookie():
    return urlparse(redirect_uri()).scheme=="https"

def allowed_google_orgs(email, org_ids):
    """Map verified email addresses to fictional org memberships. Fail closed in locked mode."""
    raw=os.getenv("GOOGLE_ORG_MAP","").strip()
    if not raw:
        return list(org_ids) if demo_enabled() or open_registration() else []
    try:
        mapped=json.loads(raw)
        if not isinstance(mapped,dict): return []
        orgs=next((v for k,v in mapped.items() if str(k).strip().lower()==email.strip().lower()),[])
        if isinstance(orgs,str): orgs=[orgs]
        if not isinstance(orgs,list): return []
        return [o for o in org_ids if o in orgs]
    except (ValueError,TypeError):
        return []

def challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")

def authorization_url(state, nonce, verifier):
    return "https://accounts.google.com/o/oauth2/v2/auth?"+urlencode({
        "client_id":google_client_id(),"redirect_uri":redirect_uri(),
        "response_type":"code","scope":"openid email profile",
        "state":state,"nonce":nonce,"code_challenge":challenge(verifier),
        "code_challenge_method":"S256","prompt":"select_account",
    })

def verify_google_code(code, nonce, verifier):
    """Exchange an authorization code then verify the signed Google ID token."""
    # Lazy import: the credential-free local demo does not use this dependency.
    from google.oauth2 import id_token
    from google.auth.transport.requests import Request as GoogleRequest
    body=urlencode({"code":code,"client_id":google_client_id(),
        "client_secret":google_client_secret(),"redirect_uri":redirect_uri(),
        "grant_type":"authorization_code","code_verifier":verifier}).encode()
    req=Request("https://oauth2.googleapis.com/token",data=body,
                headers={"Content-Type":"application/x-www-form-urlencoded"},method="POST")
    with urlopen(req, timeout=15) as response:
        tokens=json.loads(response.read(1024*1024))
    claims=id_token.verify_oauth2_token(tokens["id_token"], GoogleRequest(), google_client_id())
    if claims.get("nonce")!=nonce or claims.get("email_verified") is not True or not claims.get("email") or not claims.get("sub"):
        raise ValueError("Invalid Google identity claims.")
    # For third-party email addresses Google may not be authoritative for current ownership.
    email=claims["email"].strip().lower()
    if not (email.endswith("@gmail.com") or claims.get("hd")):
        raise ValueError("Use a verified Gmail or Google Workspace account.")
    return {"sub":str(claims["sub"]),"email":email,"name":str(claims.get("name") or claims["email"])[:160]}
