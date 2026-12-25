"""HTTP servers for loopback stand-ins, which start without a name lookup.

`http.server.HTTPServer.server_bind` looks up the bound host's name for display. On a hosted
macOS runner the first such lookup in a process takes about 35 seconds, and the first test that
starts a server pays for it (Consiliency/jevdrill#62).
"""

import http.server
import socketserver


class _NoNameLookup:
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class LoopbackHTTPServer(_NoNameLookup, http.server.HTTPServer):
    pass


class ThreadingLoopbackHTTPServer(_NoNameLookup, http.server.ThreadingHTTPServer):
    pass
