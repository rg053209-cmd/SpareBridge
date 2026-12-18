# SpareBridge — Junction 2027

**Industrial spare-part discovery & sharing network.** A working local hackathon prototype based on the SpareBridge Junction 2027 solution blueprint.

## Start the website

### Prerequisites

- Python 3.9 or newer (Python 3.11 or 3.12 recommended)
- A modern browser
- Internet access to install Python dependencies for the first time

Extract this ZIP, open the **SpareBridge** folder in a terminal, then run:

```sh
python -m venv .venv
```

Activate the environment:

- **macOS / Linux:** `source .venv/bin/activate`
- **Windows PowerShell:** `.\.venv\Scripts\Activate.ps1`
- **Windows Command Prompt:** `.venv\Scripts\activate.bat`

Install dependencies and start the server:

```sh
python -m pip install -r requirements.txt
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Open **http://localhost:8000** in your browser (preferred when configuring Google sign-in). To stop the server, press Ctrl+C.

On macOS/Linux you can run `bash run.sh`; on Windows you can double-click `run.bat`. These scripts create a virtual environment, install dependencies, and start the server.

The app seeds a clean fictional workspace on its first run. The local SQLite file, `data/sparebridge.db`, is created automatically. All major actions persist across browser refreshes. Reset the dataset from **Demo guide → Reset demo**.

## NEW: Firebase one-click Google Sign-In (recommended)

Users choose their Google account in Google's account chooser. They do not
create a separate SpareBridge email/password account. A Gmail account or a
college email linked to Google Workspace is suitable, subject to any Google
or school administrator restrictions.

### 1. Configure Firebase

1. Open [Firebase Console](https://console.firebase.google.com/) and choose
   SpareBridge.
2. Open **Authentication → Get started → Sign-in method → Google**.
3. Enable Google, enter the public-facing name SpareBridge and select your
   support email. Save. **Email/Password is not necessary.**
4. Go to **Authentication → Settings → Authorized domains**. Add
   `localhost` for this local prototype if it is not already listed.
5. Open **Settings → Project settings → General → Your apps**. Register a Web
   app using the `</>` icon, name it SpareBridge Web, and select Register app.
   You do not need to set up Firebase Hosting for local development.
6. From the Web app **SDK setup and configuration**, choose Config and copy
   the three values **projectId**, **apiKey**, and **appId**. The project ID
   is not the project number, and the API key is the Firebase Web API key,
   not the Gemini API key. Use Firebase's standard
   `<projectId>.firebaseapp.com` authDomain. The new login uses this default
   hosted authentication domain automatically.

Firebase's Google provider manages the browser sign-in integration. You do
not have to enter your old Google OAuth client secret into SpareBridge for
this flow, but Google's underlying authorization, branding and organisational
access policies still apply. If Google blocks an account, check your
Firebase Google provider and its underlying Google Cloud OAuth audience.
Publishing is not necessary for basic identity-scope testing when Google
allows it; Firebase is not a way to bypass Google restrictions.

Official documentation: [Google sign-in with Firebase](https://firebase.google.com/docs/auth/web/google-signin)
and [Firebase authorized domains](https://firebase.google.com/docs/auth/faq-and-troubleshooting).

### 2. Run the automatic setup (macOS / VS Code)

Stop any previous server with Control+C. Extract this ZIP to a new folder,
open the extracted SpareBridge folder in VS Code, and choose Terminal →
New Terminal. Run these commands one at a time:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip setuptools wheel
python -m pip install --only-binary=:all: -r requirements.txt
python setup_firebase.py
```

At the prompts, confirm the setup and enter the projectId, apiKey and appId
from your registered Firebase Web app. The API key is hidden as you paste.
The script writes the proper plain-text .env settings automatically. It
enables verified Google-account access to all four **fictional**
organisations, disables unverified guest demo and Firebase email/password
sign-in, and clears the old organisation allowlist on purpose for this demo.
Never use public registration against real or confidential inventory.

Equivalent manual configuration (replace sample values):

```dotenv
FIREBASE_PROJECT_ID=your-firebase-project-id
FIREBASE_API_KEY=your-firebase-web-api-key
FIREBASE_APP_ID=your-firebase-web-app-id
FIREBASE_GOOGLE_SIGNIN=true
FIREBASE_EMAIL_SIGNIN=false
SPAREBRIDGE_DEMO_LOGIN=false
SPAREBRIDGE_OPEN_REGISTRATION=true
GOOGLE_ORG_MAP=
```

Firebase Web configuration is inherently public and sent to the browser;
it is not a service account credential or Gemini key. The API key should
be limited to the required Firebase APIs. Keep the Gemini key and direct
OAuth client secret private on the server. No credential is bundled.

To restrict which verified accounts have access to organisations, disable
SPAREBRIDGE_OPEN_REGISTRATION and use an explicit GOOGLE_ORG_MAP. An explicit
map overrides open registration.

In the same terminal:

```sh
python -m uvicorn main:app --reload
```

Open http://localhost:8000 and wait for **Continue with Google** to become
available. Click the button, allow the popup if your browser blocks it, and
choose your Google account. The browser loads the version-pinned Firebase
Web SDK from Google's CDN only when configured. Internet access is needed.
After the server verifies the Firebase identity, the dashboard opens. If
you already have a demo session, sign out from Account first.

### Troubleshooting

- **Unauthorized domain**: add localhost in Firebase Authentication settings.
- **Operation not allowed**: enable the Google provider in Firebase.
- **Popup blocked**: allow popups from localhost; the button preloads the SDK
  to preserve the browser click gesture. If Safari is restrictive, try Chrome.
- **Invalid API key/project**: copy all three values from the same Web app.
- **Address already in use**: stop the previous server with Control+C.
- **Firebase setup not reflected**: restart the server. If shell settings
  override .env, unset FIREBASE_PROJECT_ID, FIREBASE_API_KEY, FIREBASE_APP_ID,
  FIREBASE_GOOGLE_SIGNIN, FIREBASE_EMAIL_SIGNIN, SPAREBRIDGE_DEMO_LOGIN,
  SPAREBRIDGE_OPEN_REGISTRATION and GOOGLE_ORG_MAP in that terminal.
- If pip cannot find a compatible binary wheel, recreate the environment with
  a supported Python 3.11 or 3.12 version. No new Python dependencies are required.

### Optional email/password login

The previous Firebase email/password method remains available as an option.
Enable Email/Password in Firebase, and set FIREBASE_EMAIL_SIGNIN=true in .env.
Users create a separate SpareBridge password and must verify their email
before entering the workspace. This is disabled by the Google-only setup.

### Security and testing

The Firebase Web SDK handles the Google account chooser. SpareBridge
exchanges the signed Firebase ID token for its own HTTP-only local session
after checking its signature, expiry, project audience, issuer, provider,
verified-email claim and organisation membership. The SDK uses in-memory
persistence and signs out its local Firebase session after the exchange.
No Google password, ID token or refresh token is saved to SQLite. Local
sessions last at most one hour; a remote account disablement may not
immediately revoke a previously issued local session. Do not treat this
fictional-data prototype as production identity or tenant provisioning.
Public deployment requires HTTPS and production rate limiting, revocation,
privacy disclosures, and restricted access for real organisational data.

Automated tests use mocked Firebase provider responses and validate the
server's security and access behaviour; real Google popup, real signed
tokens and live Firebase configuration must be tested on your machine.
See the separate direct Google OAuth and Gemini instructions below.

## Optional: Direct Google OAuth and Gemini AI

The credential-free demo works immediately. **No Google credentials are bundled in this ZIP.** If you choose direct Google OAuth instead of Firebase, create your own OAuth client. Gemini AI remains optional. Keep private credentials secret.

### 1. Configure your credentials

On macOS in the VS Code terminal, in the extracted SpareBridge folder:

```sh
test -f .env || cp .env.example .env
```

On Windows PowerShell: `Copy-Item .env.example .env`.

Open **.env** in VS Code and fill in the missing values:

```dotenv
GOOGLE_CLIENT_ID=your_oauth_client_id.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=your_oauth_client_secret
GOOGLE_REDIRECT_URI=http://localhost:8000/api/auth/google/callback
GEMINI_API_KEY=your_google_ai_studio_api_key
GEMINI_MODEL=gemini-3.8-flash
SPAREBRIDGE_DEMO_LOGIN=true
```

The .env file is loaded server-side and ignored by Git. **Never commit it or put credentials in JavaScript / HTML.** Restart the server after editing .env.

### 2. Set up Google OAuth

1. Open [Google Cloud Console](https://console.cloud.google.com/). Create or select a project.
2. Open Google Auth Platform and configure the Branding and Audience settings. For a local testing project, add your Google account as a test user if the application is in testing mode.
3. Under Clients, create an OAuth client of type **Web application**.
4. Set the authorized redirect URI to exactly:
   `http://localhost:8000/api/auth/google/callback`
5. Copy the client ID and client secret into the two corresponding .env fields.
6. Start SpareBridge and open http://localhost:8000. Use **Continue with Google** on the sign-in screen or **Account → Continue with Google** in the demo workspace.

The app uses the authorization-code flow, server-verified ID tokens, state, PKCE, nonce, and an HTTP-only session cookie. The Google profile is used for identification only; it does not access Drive, Gmail or calendars. The callback URI must match the URI registered in Google Cloud exactly. The 127.0.0.1 address and localhost are different origins; use localhost with the default configuration.

### 3. Set up Gemini-assisted PartDNA

1. Open [Google AI Studio API keys](https://aistudio.google.com/apikey).
2. Create an API key and copy it into `GEMINI_API_KEY` in .env.
3. Leave the model as `gemini-3.8-flash` or set a supported model available to your account in `GEMINI_MODEL`.
4. Restart the server, open PartDNA, click **Gemini AI match**, enter a part question, confirm consent and select **Find suggestions**.
5. Use **Search this part** on a suggestion to return to the normal database search for owner-approved offers.

Gemini receives only the entered query and the 30-model **synthetic sample catalogue**, not inventory, stock quantities, organisation identities, Google profile, session cookies, or transaction details. Do not enter confidential information. AI suggestions are not certified replacements or guarantees of safety. Manufacturer and engineering review remains required. Gemini calls may incur charges or consume quota. There is a simple local per-workspace cooldown; this is not a production rate limiter.

### 4. Demo or login-required mode

The default is a **local fictional hackathon demo**. With `SPAREBRIDGE_DEMO_LOGIN=true`, anyone with local access can select fictional organisations, and account sign-in is optional. Do not expose this mode to the public internet or add real confidential stock.

To require verified account sign-in and assign explicit workspace permissions, set:

```dotenv
SPAREBRIDGE_DEMO_LOGIN=false
SPAREBRIDGE_OPEN_REGISTRATION=false
GOOGLE_ORG_MAP={"your.email@gmail.com":["A"],"teammate@gmail.com":["B","C"]}
```

Use your actual Gmail or Google Workspace email addresses. If this map is provided, only listed emails may sign in, even in demo mode; Verified accounts with multiple membership IDs can switch among those workspaces. Locked mode disables open demo sign-in, prior demo sessions and the data-reset endpoint. It is still a prototype, not production-ready security.

### Expanded fictional data

The upgraded app seeds **30 bearing models, 105 inventory records, 35 owner-approved offers, 6 requests/enquiries, and 5 transactions**, including varied conditions, locations, slow-moving stock, available/partial/pending responses, and multiple handover states. It includes `data/extended_inventory.csv` for additional import practice. The original four-row CSV is preserved for the demo walkthrough.

Existing local databases receive the expanded dataset once, without replacing your previous stock or transactions. If just demonstrating, use **Demo guide → Reset demo** for a clean expanded sample dataset (this deletes local demo edits).

## Demo walkthrough

1. Start as **Factory A**. Explore the overview and PartDNA search for `6205-2RS`, quantity 2, condition New. Compare the exact result with a `6205-ZZ` candidate; the seal arrangement and sample ratings differ.
2. Switch to **Factory B** (top-right organisation selector). Open GhostStock and upload `data/sample_inventory.csv`. Review the preview and correct flagged rows; you may skip rows that duplicate seeded records.
3. Switch back to Factory A and confirm the owner-only GhostStock table shows only Factory A records.
4. Create a requirement for `6205-2RS`, quantity 2, needed tomorrow, condition New. Keep “Send a private BlindMatch enquiry immediately” checked.
5. Switch to Factory B → BlindMatch → Incoming enquiries. Confirm 2 units as Available. Leave the identity disclosure checkbox unchecked.
6. Back as Factory A → BlindMatch → My requirements. The reply is anonymous. Create a **Borrow** request with a return date (or a **Buy** request with proposed terms).
7. Switch back to Factory B → SpareShare → Incoming. Accept (which reveals the owner name), reserve, mark handover pending, then confirm handover. Switch to Factory A to see the timeline and close the requirement as Fulfilled.
8. As Factory B → DeadStock Exchange, review the flagged `6205-ZZ` stock and explicitly approve an offer. Search as Factory A to see the new discoverable offer.
9. Open the Audit log for organisation-scoped events.

The **Demo guide** in the website provides these steps and a reset option.

## Implemented

The Google OAuth and Gemini integrations are optional. They are configured with environment variables, not hardcoded API keys.

| Module | Working features |
| --- | --- |
| GhostStock | CSV/XLSX parsing, alias-based column mapping, missing/invalid field flags, duplicate suggestion, original row preservation, owner review and edit, separated quantities |
| PartDNA | Exact identifier matching, dimension-filtered bearing candidates, attribute comparisons, quantity/condition filters, private local inventory lookup |
| BlindMatch | Owner opt-in, structured requirements, limited private invitations, owner response, anonymous replies, explicit identity reveal, 24-hour response validity |
| SpareShare | Buy/borrow/exchange requests, owner acceptance, rejection, clarification, atomic reservation, status history, cancellation and simulated handover |
| DeadStock Exchange | 180-day movement and above-target flags, owner-controlled offer approval, expiry, offer withdrawal |
| Shared | Four fictional organisations, scoped API sessions, tenant isolation, audit trail, persistent SQLite storage, reset, responsive interface |

## Project layout

```
SpareBridge/
  main.py                       FastAPI routes, service rules, SQLite schema and seed
  requirements.txt               Runtime dependencies
  requirements-dev.txt           Test dependencies
  static/
    index.html                  Application shell
    styles.css                  Responsive dashboard and modules
    app.js                      Browser UI and API interaction
  data/
    sample_inventory.csv        Example import with one missing quantity
  tests/
    test_workflows.py           Backend integration tests
  run.sh                        macOS / Linux startup script
  run.bat                       Windows startup script
  README.md
```

FastAPI provides the API and serves the UI on the same origin. Interactive API documentation is available at `/docs` for local debugging.

## Run the backend integration tests

From the project folder and activated virtual environment:

```sh
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

The tests use isolated temporary SQLite data (no changes to your live demo file), and cover static assets, authentication, cross-organisation access, CSV/XLSX imports, exact/candidate matching, consent, workflow transitions, over-reservation prevention, and surplus approval.

## Prototype decisions and limitations

- The original blueprint *recommends* React + Vite and PostgreSQL. This package instead uses plain HTML/CSS/JavaScript with FastAPI and SQLite so you can run the entire demo with one local server and no Node or database installation. It is not a production deployment.
- Accounts are intentionally switchable fictional demo sessions, not password-protected production identities. API access is scoped to the issued organisation token; the demo login permits selecting any fictional organisation. Do not put real confidential inventory into this app or expose it to the public internet.
- Bearing attributes and ratings are synthetic demonstration values, not manufacturer specifications. A candidate is never a certified substitute; confirm fit, material, load, operating limits and qualified engineering approval.
- Column mapping uses common header aliases and source-row traceability. The review editor handles corrections; custom arbitrary header mapping, OCR and automated ERP integration are not included.
- BlindMatch responds against authorised, opted-in records. Invitations use the sample Pune cluster (not real geospatial routing); identities are masked until explicit response consent or owner acceptance. Availability replies expire after 24 hours. Transaction data is simulated; lifecycle starts at submission, not a saved draft, and pending transactions are not auto-expired.
- Buy, borrow, and exchange record proposed terms and simulated handover. Loan returns and exchanged incoming stock are not separately reconciled; no actual financial, transport or legal agreement is processed.
- The dead-stock rules are flags only, not a recommendation to dispose of critical spares.
- No real factories, live inventory feeds, MachineSOS, map or OCR integration are represented. All sample organisations and stock are fictional.

A real deployment should add production identity and RBAC, stronger tenant isolation, security/abuse testing, validated part data and engineering checks, proper migration tooling, a managed database, offer/transaction expiry jobs, and full audit retention and agreements.


## Authentication and Gemini testing

Run `python -m unittest discover -s tests -v` after installing the development requirements. Tests cover the Google callback state, verified-identity session creation, access map, logout, restricted mode, Gemini consent, server-only key handling, invalid catalogue IDs and all original workflows. Google and Gemini upstream calls are mocked: live end-to-end authentication and generation require your own credentials. Python 3.9-compatible syntax is checked, but integration tests were run on Python 3.12.

Official setup references: [Google OpenID Connect](https://developers.google.com/identity/openid-connect/openid-connect), [Google ID-token verification](https://developers.google.com/identity/gsi/web/guides/verify-google-id-token), [Gemini API models](https://ai.google.dev/gemini-api/docs/models).
