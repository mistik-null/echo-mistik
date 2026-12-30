"""Loopback SDK and memory disclosure checks. No external API or credentials."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
import sl08_checks
from echo_app import provider


class Release(unittest.TestCase):
    def setUp(self):
        self.http = sl08_checks.app.test_client()
        self.http.post("/clear-local-memory", json={})
        self.requests = []
        self.answers = []
        calls, answers = self.requests, self.answers

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                calls.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                data = json.dumps(dict(id="local", object="chat.completion", created=1,
                    model="test", choices=[dict(index=0, finish_reason="stop",
                    message=dict(role="assistant",content=answers.pop(0) if answers else "OK"))])).encode()
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = ThreadingHTTPServer(("127.0.0.1",0),Endpoint)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever,args=(0.02,),daemon=True).start()
        self.addCleanup(server.shutdown)
        self.enterContext(patch.dict("os.environ",{"NO_PROXY":"127.0.0.1","no_proxy":"127.0.0.1"}))
        self.enterContext(patch.object(provider,"GROQ_BASE_URL","http://127.0.0.1:%d/v1"%server.server_port))

    def send(self,message,sid="a"):
        r=self.http.post("/chat",json=dict(message=message,session_id=sid,api_key="gsk_"+"z"*24))
        self.assertEqual(r.status_code,200,r.json)
        return r.json

    def test_disclosure(self):
        for k in ("city tax number","bank account","pet insurance policy","emergency contact"):
            self.send("/remember "+k+" = SENSITIVE")
        for k,v in (("city","Oslo"),("language","Greek"),("pet","Luna")):
            self.send("/remember "+k+" = "+v)
        self.assertFalse(self.requests)
        for q,expected in [
                ("Tell me about my pet",["pet"]),("Explain bank erosion",[]),
                ('Translate "where I live" into French',[]),("What is the city skyline like?",[]),
                ("What is a programming language?",[]),("Suggest a pet toy",["pet"]),
                ("Can I contact you?",[]),("Plan a city walk",["city"]),
                ("What is my pet insurance policy called?",[])]:
            with self.subTest(q=q):
                self.assertEqual(self.send(q,q)["supplied_keys"],expected)
                payload=json.loads(self.requests[-1]["messages"][-1]["content"])
                self.assertEqual([x["key"] for x in payload["confirmed_facts"]],expected)
                self.assertNotIn("SENSITIVE",str(self.requests))

    def test_custom_field_is_local(self):
        self.send("/remember bank account = SENSITIVE")
        self.answers[:]=["Your bank account is locked."]
        r=self.send("My bank account is locked.")
        self.assertEqual(r["supplied_keys"],[])
        self.assertEqual(r["sophrometis"]["verification"],"incomplete")
        self.assertNotIn("SENSITIVE",str(self.requests))
        self.assertIn("SENSITIVE",self.send("/recall bank account")["reply"])

    def test_sdk_review_and_history(self):
        self.answers[:]=["Your boat is orange.",'{"supported":false,"reason":"no evidence"}']
        r=self.send("Tell me about my boat")
        self.assertEqual(r["sophrometis"]["unsupported_count"],1)
        self.assertEqual(len(self.requests),2)
        self.send("Go on")
        self.assertNotIn("orange",str(self.requests[-1]))

    def test_sdk_correction(self):
        self.send("/remember city = Porto")
        self.answers[:]=["Your city is Milan."]
        r=self.send("Discuss my city")
        self.assertIn("Porto",r["reply"])
        self.assertNotIn("Milan",r["reply"])
        self.assertEqual(len(self.requests),1)


if __name__=="__main__":
    unittest.main()
