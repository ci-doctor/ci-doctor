"""registry.internal: the mirrored matchers as files on 443, and as a git repository on 8443."""

import ssl
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from wsgiref.simple_server import make_server

from dulwich.repo import Repo
from dulwich.server import DictBackend
from dulwich.web import make_wsgi_chain

REGISTRY = "/registry"

tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls.minimum_version = ssl.TLSVersion.TLSv1_2
tls.load_cert_chain("/home/dev/cert.pem", "/home/dev/key.pem")
files = ThreadingHTTPServer(("", 443), partial(SimpleHTTPRequestHandler, directory=REGISTRY))
git = make_server("", 8443, make_wsgi_chain(DictBackend({"/matchers": Repo(REGISTRY)})))
for server in (files, git):
    server.socket = tls.wrap_socket(server.socket, server_side=True)
Thread(target=files.serve_forever, daemon=True).start()
git.serve_forever()
