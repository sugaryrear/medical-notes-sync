"""Desktop OAuth and read-only Google REST calls."""
import json
from pathlib import Path
import time
from urllib.parse import urljoin, urlsplit

from model import legacy

SCOPES = ["https://www.googleapis.com/auth/documents.readonly",
          "https://www.googleapis.com/auth/drive.metadata.readonly"]


class GoogleError(ValueError):
    pass


class ExpiredImage(GoogleError):
    pass


class Google:
    def __init__(self, directory, interactive=False):
        import requests
        import win32crypt
        from google.auth.exceptions import RefreshError, TransportError
        from google.auth.transport.requests import AuthorizedSession, Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow

        self.requests = requests
        self.images = requests.Session()
        self.images.trust_env = False
        token = directory / "token.dpapi"
        client = directory / "client.json"
        creds = None
        old = None
        if token.is_file():
            try:
                old = win32crypt.CryptUnprotectData(token.read_bytes(), None, None, None, 1)[1]
                creds = Credentials.from_authorized_user_info(json.loads(old), SCOPES)
                if not creds.valid:
                    creds.refresh(Request())
            except RefreshError:
                if not interactive:
                    raise GoogleError("Google authorization expired. Run auth to reconnect.") from None
                creds = None
            except (ValueError, TransportError, OSError):
                raise GoogleError("Could not read or refresh the Google token. Use the original Windows account and check connectivity.") from None
        if not creds:
            if not interactive:
                raise GoogleError("Google is not connected. Run auth once the Desktop OAuth client is in credentials/client.json.")
            if not client.is_file():
                raise GoogleError(f"Save the Google Desktop OAuth client JSON as {client}, then run auth again.")
            try:
                config = json.loads(client.read_text(encoding="utf-8-sig"))
                if "installed" not in config:
                    raise GoogleError("OAuth client must be of type Desktop app.")
                flow = InstalledAppFlow.from_client_config(config, SCOPES, autogenerate_code_verifier=True)
                creds = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=180,
                    authorization_prompt_message="Complete Google authorization in the browser.",
                    success_message="Google authorization complete. Return to Update Medical Systems.",
                    access_type="offline", prompt="consent")
                if not creds.refresh_token:
                    raise GoogleError("Google did not return offline authorization.")
            except GoogleError:
                raise
            except Exception:
                raise GoogleError("Google sign-in did not complete. Check the OAuth client, consent screen and account access.") from None
        self.directory = directory
        self.session = AuthorizedSession(creds)
        self.credentials = creds
        self.crypt = win32crypt
        self.persist()

    def persist(self):
        from model import tempfile, os
        path = self.directory / "token.dpapi"
        blob = self.crypt.CryptProtectData(self.credentials.to_json().encode(), "Systems Explorer", None, None, None, 1)
        fd, name = tempfile.mkstemp(dir=self.directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(blob)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)

    def get(self, url, params):
        from google.auth.exceptions import GoogleAuthError
        for attempt in range(4):
            try:
                response = self.session.get(url, params=params, timeout=(10, 90))
                if response.ok:
                    return response.json()
                if response.status_code not in (429, 500, 502, 503, 504):
                    raise GoogleError(f"Google returned HTTP {response.status_code}. Check API settings and document access.")
            except GoogleAuthError:
                raise GoogleError("Google authorization failed. Run auth to reconnect.") from None
            except self.requests.RequestException:
                pass
            time.sleep(2**attempt)
        raise GoogleError("Google did not respond after retries. Try again.")

    def metadata(self, ident):
        row = self.get(f"https://www.googleapis.com/drive/v3/files/{ident}",
                       dict(fields="id,name,version,modifiedTime,mimeType,trashed,webViewLink", supportsAllDrives="true"))
        if row.get("id") != ident or row.get("trashed") or row.get("mimeType") != "application/vnd.google-apps.document" or not row.get("version"):
            raise GoogleError("Drive did not return the registered Google Doc with a readable version.")
        return row

    def document(self, ident):
        row = self.get(f"https://docs.googleapis.com/v1/documents/{ident}",
                       dict(includeTabsContent="true", suggestionsViewMode="PREVIEW_WITHOUT_SUGGESTIONS"))
        if row.get("documentId") != ident:
            raise GoogleError("Google Docs returned an unexpected document ID.")
        return row

    def image(self, url):
        for attempt in range(5):
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            if (parsed.scheme != "https" or parsed.username or parsed.port not in (None,443)
                    or not (host in ("docs.google.com", "googleusercontent.com") or host.endswith(".googleusercontent.com"))):
                raise GoogleError("An image points outside Google's supported content host.")
            try:
                with self.images.get(url, allow_redirects=False, timeout=(10,90), stream=True) as response:
                    code = response.status_code
                    if code in (401,403,404,410):
                        raise ExpiredImage("A Google figure URL expired or is inaccessible.")
                    if 300 <= code < 400 and response.headers.get("Location"):
                        url = urljoin(url, response.headers["Location"])
                        continue
                    if code in (429,500,502,503,504):
                        time.sleep(2**attempt)
                        continue
                    if not response.ok:
                        raise GoogleError(f"Google could not deliver a figure (HTTP {code}).")
                    data = bytearray()
                    for chunk in response.iter_content(262144):
                        data.extend(chunk)
                        if len(data) > 100 * 1024**2:
                            raise GoogleError("A figure exceeds the 100 MiB download limit.")
                    return bytes(data)
            except self.requests.RequestException:
                time.sleep(2**attempt)
        raise GoogleError("Could not download a Google figure after retries.")

