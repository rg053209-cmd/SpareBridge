"""Interactive, local-only Firebase setup for the SpareBridge demo."""
from getpass import getpass
from pathlib import Path
import re
import os

ROOT = Path(__file__).resolve().parent
path = ROOT / ".env"


def update(text, key, value):
    # Accept a previously pasted Markdown-style variable name, but save plain text.
    pattern = re.compile(r"(?m)^[ \t]*\**" + re.escape(key) + r"\**[ \t]*=.*$")
    line = key + "=" + value
    if pattern.search(text):
        return pattern.sub(lambda _: line, text)
    return text.rstrip() + "\n" + line + "\n"


def main():
    print("SpareBridge Firebase setup")
    print("Enable Google in Firebase Authentication and authorise localhost first.")
    print("Use the Firebase Web app config: projectId, apiKey and appId (not the Gemini API key).")
    print("This setup enables verified-email access to all fictional organisations")
    print("and disables unverified guest demo access. No real inventory should be used.")
    reply = input("Continue? [Y/n]: ").strip().lower()
    if reply not in ("", "y", "yes"):
        print("No changes made.")
        return
    project = input("Firebase projectId: ").strip()
    key = getpass("Firebase Web apiKey (paste; input is hidden): ").strip()
    app_id = input("Firebase Web appId (starts with 1: and contains :web:): ").strip()
    if not re.fullmatch(r"[a-z][a-z0-9-]{3,62}[a-z0-9]", project):
        print("Invalid project ID. Copy projectId from the Firebase Web app config.")
        return
    if not re.fullmatch(r"[A-Za-z0-9_.-]{15,512}", key):
        print("Invalid Web API key format. No changes made.")
        return
    if not re.fullmatch(r"1:[0-9]+:web:[A-Za-z0-9]+", app_id):
        print("Invalid Web app ID. No changes made.")
        return
    source = path.read_text(encoding="utf-8") if path.exists() else (ROOT / ".env.example").read_text(encoding="utf-8")
    for name, value in {
        "FIREBASE_PROJECT_ID": project,
        "FIREBASE_API_KEY": key,
        "FIREBASE_APP_ID": app_id,
        "FIREBASE_GOOGLE_SIGNIN": "true",
        "FIREBASE_EMAIL_SIGNIN": "false",
        "SPAREBRIDGE_DEMO_LOGIN": "false",
        "SPAREBRIDGE_OPEN_REGISTRATION": "true",
        "GOOGLE_ORG_MAP": "",
    }.items():
        source = update(source, name, value)
    # Restrict the local config file permissions on UNIX-like systems.
    path.touch(mode=0o600, exist_ok=True)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    path.write_text(source, encoding="utf-8")
    print("Firebase settings saved in .env. No credentials were printed.")
    print("Restart with: python -m uvicorn main:app --reload")
    print("Open http://localhost:8000 and click Continue with Google.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nSetup cancelled.")
