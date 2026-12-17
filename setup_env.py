"""Optional private server setup. Never prints generated secrets."""
import os, re, secrets, tempfile
from pathlib import Path
root = Path(__file__).resolve().parent
dest = root / ".env"
blank = (root / ".env.example").read_text(encoding="utf-8")
if dest.exists() and dest.read_text(encoding="utf-8") != blank:
    raise SystemExit("Existing .env has changes. Refusing to overwrite it.")
client = input("Spotify Client ID (32 hex characters): ").strip().lower()
origin = input("Private HTTPS URL without /callback: ").strip().rstrip("/")
if not re.fullmatch("[a-f0-9]{32}",client) or not re.fullmatch(r"https://[a-z0-9.-]+(?::[0-9]+)?",origin):
    raise SystemExit("Invalid Client ID or URL. No changes made.")
text = blank
for key,value in {"SPOTIFY_CLIENT_ID":client,"SYNC_PUBLIC_URL":origin,
                  "SYNC_ADMIN_PASSWORD":secrets.token_urlsafe(36),"SYNC_VAULT_SECRET":secrets.token_urlsafe(48)}.items():
    text = text.replace(key+"=\n",key+"="+value+"\n")
with tempfile.NamedTemporaryFile("w", dir=root, delete=False, encoding="utf-8") as f:
    f.write(text)
os.replace(f.name,dest)
print("Saved .env privately. Open it locally for SYNC_ADMIN_PASSWORD. Check the disk path and HTTPS proxy.")
