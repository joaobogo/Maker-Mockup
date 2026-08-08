#!/usr/bin/env python3
"""Stand-in for the Messages API so the full run.sh path is testable offline.

    mock_api.py <port> <mode>

modes:
  good        return a conformant brief
  bad-then-good  first call violates the caps, second is clean — proves the
                 corrective retry works
  always-bad  never conforms — proves the deterministic --fix backstop ships
              something readable anyway
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT, MODE = int(sys.argv[1]), sys.argv[2]

GOOD = """HIGH PRIORITY
- ESL — media plan approval still not received, vehicle locks tomorrow 12:00
- Meta — ad account 118-442 paused for unpaid R$8,410, campaigns off
- Grupo Vertice — inbound lead 30-50k/mo, 11h old, no contact yet
YOU NEED TO DO
- Approve or reject the ESL September media plan before 12:00
- Authorise the Meta billing payment to unpause delivery
TEAM
- Fabiana 2 — oldest: ESL media plan acceptance, 28h overdue
- Kaio 1 — oldest: Meta billing fix, 50h overdue
TODAY
- ESL media plan review 10:00 — deck done, pricing section still open
- 1:1 Kaio 13:30 — not yet accepted
WATCHING
- Nova Onda proposal follow-up went overdue 4h ago
"""

BAD = GOOD.replace("HIGH PRIORITY\n", "Good morning John, here's your brief.\n\nHIGH PRIORITY\n") + \
      "- filler four\n- filler five\n- filler six\n"

calls = {"n": 0}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length", 0)))
        calls["n"] += 1
        if MODE == "good":
            text = GOOD
        elif MODE == "always-bad":
            text = BAD
        else:
            text = BAD if calls["n"] == 1 else GOOD
        body = json.dumps({
            "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": 100, "output_tokens": 50},
        }).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


HTTPServer(("127.0.0.1", PORT), H).serve_forever()
