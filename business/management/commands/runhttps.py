"""Run Django's development server over HTTPS for trusted LAN camera access."""

import os
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from django.conf import settings
from django.core.management.base import CommandError
from django.core.management.commands.runserver import Command as RunserverCommand
from django.core.servers.basehttp import ThreadedWSGIServer
from django.http.request import split_domain_port, validate_host


class HTTPSRedirectHandler(BaseHTTPRequestHandler):
    https_port = 8443

    def _redirect_to_https(self):
        host = self.headers.get("Host", "")
        domain, _port = split_domain_port(host)
        if not domain or not validate_host(domain, settings.ALLOWED_HOSTS):
            self.send_error(400, "Invalid host")
            return

        request_target = urlsplit(self.path)
        path = request_target.path or "/"
        if not path.startswith("/") or path.startswith("//"):
            self.send_error(400, "Invalid request path")
            return
        if request_target.query:
            path = f"{path}?{request_target.query}"

        authority_host = f"[{domain}]" if ":" in domain else domain
        location = f"https://{authority_host}:{self.https_port}{path}"
        self.send_response(307)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self._redirect_to_https()

    def do_HEAD(self):
        self._redirect_to_https()

    def do_POST(self):
        self.send_error(426, "Open the HTTPS address before submitting forms")

    def do_PUT(self):
        self.send_error(426, "Open the HTTPS address before submitting forms")

    def do_PATCH(self):
        self.send_error(426, "Open the HTTPS address before submitting forms")

    def do_DELETE(self):
        self.send_error(426, "Open the HTTPS address before submitting forms")

    def log_message(self, format, *args):
        # Keep the helper listener quiet; Django logs requests on HTTPS.
        return


class TLSWSGIServer(ThreadedWSGIServer):
    ssl_context = None

    def get_request(self):
        request, client_address = super().get_request()
        try:
            request = self.ssl_context.wrap_socket(request, server_side=True)
        except Exception:
            request.close()
            raise
        return request, client_address


class Command(RunserverCommand):
    help = "Starts Django over HTTPS and redirects LAN HTTP page requests to HTTPS."
    protocol = "https"
    default_addr = "0.0.0.0"
    default_port = "8443"
    server_cls = TLSWSGIServer

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument(
            "--http-port",
            type=int,
            default=8000,
            help="Port that redirects HTTP page requests to the HTTPS server (default: 8000).",
        )
        parser.add_argument(
            "--cert",
            default=os.environ.get("MSV_HTTPS_CERT"),
            help="Path to the PEM certificate chain (or set MSV_HTTPS_CERT).",
        )
        parser.add_argument(
            "--key",
            default=os.environ.get("MSV_HTTPS_KEY"),
            help="Path to the PEM private key (or set MSV_HTTPS_KEY).",
        )

    def inner_run(self, *args, **options):
        cert_path = options.get("cert") or settings.BASE_DIR / "certs" / "lan-cert.pem"
        key_path = options.get("key") or settings.BASE_DIR / "certs" / "lan-key.pem"
        cert_path = Path(cert_path).expanduser()
        key_path = Path(key_path).expanduser()

        if not cert_path.is_file() or not key_path.is_file():
            raise CommandError(
                "HTTPS certificate files were not found. Run "
                "scripts\\windows\\setup_lan_https.ps1 first, or pass --cert and --key."
            )

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        try:
            context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        except (OSError, ssl.SSLError) as exc:
            raise CommandError(f"Could not load the HTTPS certificate/key: {exc}") from exc

        self.server_cls.ssl_context = context
        redirect_handler = type(
            "ConfiguredHTTPSRedirectHandler",
            (HTTPSRedirectHandler,),
            {"https_port": int(self.port)},
        )
        try:
            redirect_server = ThreadingHTTPServer(
                (self.addr, int(options["http_port"])), redirect_handler
            )
        except OSError as exc:
            raise CommandError(
                f"Could not start the HTTP redirect listener on {self.addr}:{options['http_port']}: {exc}. "
                "Stop any existing runserver using that port."
            ) from exc

        redirect_thread = Thread(
            target=redirect_server.serve_forever,
            name="msv-http-to-https-redirect",
            daemon=True,
        )
        redirect_thread.start()
        try:
            super().inner_run(*args, **options)
        finally:
            redirect_server.shutdown()
            redirect_server.server_close()
