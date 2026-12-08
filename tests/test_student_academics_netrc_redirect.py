"""The Student Academics download must not send another host's netrc login.

The file-input notebook fetches its sample with ``requests.get`` and leaves
redirects and environment credentials enabled. These tests run that cell.
They fail while a redirect target receives the netrc login for the host named
before the first colon in the redirect URL, and they pass once that login is
not sent and the redirected body is still returned.

Run against the course pin (this fails until the leak is fixed):

    python3 -m pip install 'requests==2.32.3' 'urllib3==2.2.1' \\
        'charset-normalizer==3.3.2' 'idna==3.7' 'certifi==2024.6.2' pytest
    python3 -m pytest tests/test_student_academics_netrc_redirect.py -q
"""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

NOTEBOOK = (
    Path(__file__).resolve().parents[1]
    / "04-Introduction to Pandas"
    / "06-Input-Output.ipynb"
)
DATASET_URL = (
    "https://archive.ics.uci.edu/ml/machine-learning-databases/00467/Sapfile1.arff"
)
# Obvious placeholders. These are not credentials for any real service.
NETRC_HOST = "saved-host.example"
NETRC_LOGIN = "placeholder-login"
NETRC_PASSWORD = "placeholder-password"
REDIRECT_BODY = b"redirect-body"


def _notebook_cells():
    notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
    import_source = None
    download_source = None
    for cell in notebook["cells"]:
        if cell.get("cell_type") != "code":
            continue
        source = "".join(cell["source"])
        if import_source is None and any(
            line.strip() == "import requests" for line in source.splitlines()
        ):
            import_source = source
        if "requests.get(stAcademic_url)" in source and DATASET_URL in source:
            download_source = source
    if import_source is None or download_source is None:
        raise AssertionError(
            "Student Academics download cell was not found in the file-input notebook"
        )
    return import_source, download_source


def _authorization_is_netrc_login(header):
    if not header or not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header.split(" ", 1)[1], validate=True)
    except ValueError:
        return False
    return decoded == f"{NETRC_LOGIN}:{NETRC_PASSWORD}".encode("latin1")


class _QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return


class _DatasetHandler(_QuietHandler):
    def do_GET(self):
        self.server.hit = True
        header = self.headers.get("Authorization")
        self.server.received_netrc_login = _authorization_is_netrc_login(header)
        self.send_response(302)
        self.send_header("Location", self.server.redirect_to)
        self.send_header("Content-Length", "0")
        self.end_headers()


class _RedirectHandler(_QuietHandler):
    def do_GET(self):
        self.server.hit = True
        header = self.headers.get("Authorization")
        self.server.received_netrc_login = _authorization_is_netrc_login(header)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(REDIRECT_BODY)))
        self.end_headers()
        self.wfile.write(REDIRECT_BODY)


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.hit = False
    server.received_netrc_login = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _run_lesson_download(dataset_url, netrc_path, monkeypatch):
    import_source, download_source = _notebook_cells()
    import_line = next(
        line
        for line in import_source.splitlines()
        if line.strip() == "import requests"
    )
    download_source = download_source.replace(DATASET_URL, dataset_url, 1)
    monkeypatch.setenv("NETRC", str(netrc_path))
    namespace = {}
    exec(import_line + "\n" + download_source, namespace)
    return namespace["response"]


def test_dataset_redirect_does_not_receive_other_host_netrc_login(tmp_path, monkeypatch):
    """A dataset redirect must not carry a netrc login stored for another host.

    The dataset server answers with a redirect whose userinfo is the netrc
    machine name and whose connection target is a different host. The lesson
    download may follow that redirect, and the redirect target must not
    receive the saved login.
    """
    netrc_path = tmp_path / "placeholder.netrc"
    netrc_path.write_text(
        f"machine {NETRC_HOST}\nlogin {NETRC_LOGIN}\npassword {NETRC_PASSWORD}\n",
        encoding="utf-8",
    )

    redirect_target = _serve(_RedirectHandler)
    dataset = _serve(_DatasetHandler)
    try:
        redirect_host, redirect_port = redirect_target.server_address
        dataset.redirect_to = (
            f"http://{NETRC_HOST}:@{redirect_host}:{redirect_port}/capture"
        )
        dataset_host, dataset_port = dataset.server_address
        response = _run_lesson_download(
            f"http://{dataset_host}:{dataset_port}/Sapfile1.arff",
            netrc_path,
            monkeypatch,
        )

        assert dataset.hit, "the lesson did not request the dataset URL"
        assert not dataset.received_netrc_login
        assert redirect_target.hit, "the lesson did not follow the dataset redirect"
        assert response.status_code == 200
        assert response.content == REDIRECT_BODY
        assert not redirect_target.received_netrc_login
    finally:
        dataset.shutdown()
        redirect_target.shutdown()
        dataset.server_close()
        redirect_target.server_close()
