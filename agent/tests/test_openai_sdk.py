"""The agent loop through the real `openai` client, with no network.

test_agent.py replaces the whole client with a fake, so it cannot notice a
request the real SDK would refuse to build or a response the loop would
misread once the SDK has parsed it into its own types. Here the real
`OpenAI` client is used, with its HTTP transport replaced by a function
that records each request body and answers with JSON in the documented
shape of the Responses API. The key is a placeholder and no socket is
opened.

What this shows: the SDK accepts the arguments the loop passes, the SDK's
own output items can be sent back as input (the pattern the documentation
uses), and the loop reads `output`, `usage` and `status` off the SDK's
response type.

What it cannot show: that the API accepts these requests, since the JSON
answers here were written by hand from the documentation.
"""

import json
import os
import unittest
from pathlib import Path

from agent.agent import Agent
from agent.catalog import load_catalog, load_gold_models
from agent.docs_index import DocsIndex
from agent.tests.test_agent import FINAL, REVENUE_SQL, FakeWarehouse

try:
    from openai import OpenAI
except ImportError:          # the agent's other tests do not need the package
    OpenAI = None
else:
    # The HTTP library is whichever one the installed SDK is built on:
    # `httpx2` for the pinned version, `httpx` for older ones. With the SDK
    # installed, a missing HTTP library is an error, not a reason to skip.
    try:
        import httpx2 as httpx
    except ImportError:
        import httpx

FIXTURES = Path(__file__).parent / "fixtures"
# Skipped on a machine without the package; in CI (which sets CI=true and
# installs requirements.txt) a missing package fails these tests instead.
SKIP = OpenAI is None and not os.environ.get("CI")


def api_response(number, items, usage):
    return {
        "id": f"resp_{number}", "object": "response", "created_at": 1765000000,
        "status": "completed", "model": "gpt-6-luna", "error": None, "incomplete_details": None,
        "instructions": None, "metadata": {}, "parallel_tool_calls": True, "temperature": None,
        "tool_choice": "auto", "tools": [], "top_p": None, "output": items, "usage": usage,
    }


def function_call(call_id, name, arguments):
    return {"type": "function_call", "id": f"fc_{call_id}", "call_id": call_id, "name": name,
            "arguments": json.dumps(arguments), "status": "completed"}


def usage(input_tokens, output_tokens, cached=0, reasoning=0):
    return {"input_tokens": input_tokens, "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "input_tokens_details": {"cached_tokens": cached},
            "output_tokens_details": {"reasoning_tokens": reasoning}}


@unittest.skipIf(SKIP, "the openai package is not installed")
class ThroughTheRealClient(unittest.TestCase):

    def setUp(self):
        self.bodies, self.paths, self.headers = [], [], []
        scripted = [
            api_response(1, [
                {"type": "reasoning", "id": "rs_1", "summary": []},
                function_call("call_a", "search_docs", {"query": "revenue"}),
            ], usage(900, 40, reasoning=12)),
            api_response(2, [function_call("call_b", "run_sql", {"sql": REVENUE_SQL})],
                         usage(1500, 60, cached=800)),
            api_response(3, [function_call("call_c", "final_answer", FINAL)],
                         usage(1700, 50, cached=1400)),
        ]

        def handler(request):
            self.paths.append(request.url.path)
            self.headers.append(dict(request.headers))
            self.bodies.append(json.loads(request.content))
            return httpx.Response(200, json=scripted[len(self.bodies) - 1])

        client = OpenAI(api_key="placeholder-not-a-key", max_retries=0,
                        http_client=httpx.Client(transport=httpx.MockTransport(handler)))
        index = DocsIndex(load_catalog(FIXTURES / "catalog.yml"),
                          load_gold_models(FIXTURES / "manifest.json"))
        self.result = Agent(client=client, warehouse=FakeWarehouse(), index=index,
                            model="gpt-6-luna").ask("What is total revenue?")

    def test_the_loop_reads_the_sdk_types(self):
        result = self.result
        self.assertEqual(result.stopped, "final_answer")
        self.assertEqual(result.answer, FINAL["answer"])
        self.assertIs(result.answerable, True)
        self.assertEqual(result.metrics_used, ["revenue"])
        self.assertEqual(result.warnings, [])
        self.assertTrue(result.grounded)
        self.assertEqual(result.sql[0].rows, [["14738387.06"]])
        self.assertEqual((result.usage.requests, result.usage.input_tokens, result.usage.output_tokens,
                          result.usage.cached_input_tokens, result.usage.reasoning_tokens),
                         (3, 4100, 150, 2200, 12))
        self.assertEqual([entry["status"] for entry in result.trace if entry["type"] == "model"],
                         ["completed"] * 3)

    def test_requests_go_to_the_responses_endpoint(self):
        self.assertEqual(len(self.bodies), 3)
        self.assertTrue(all(path.endswith("/responses") for path in self.paths))

    def test_first_request_body(self):
        body = self.bodies[0]
        self.assertEqual(body["model"], "gpt-6-luna")
        self.assertEqual(body["input"], [{"role": "user", "content": "What is total revenue?"}])
        self.assertIn("run_sql", body["instructions"])
        self.assertEqual(body["max_output_tokens"], 4000)
        for absent in ("temperature", "top_p", "reasoning", "tool_choice"):
            self.assertNotIn(absent, body)
        self.assertEqual([tool["name"] for tool in body["tools"]], ["run_sql", "search_docs", "final_answer"])
        for tool in body["tools"]:
            # flat: no nested "function" object, as the Responses API wants
            self.assertEqual(sorted(tool), ["description", "name", "parameters", "strict", "type"])
            self.assertEqual(tool["type"], "function")

    def test_sdk_output_items_are_sent_back_as_input(self):
        second, third = self.bodies[1]["input"], self.bodies[2]["input"]
        # question, the model's reasoning item, its function call, our result
        self.assertEqual([item.get("type", item.get("role")) for item in second],
                         ["user", "reasoning", "function_call", "function_call_output"])
        self.assertEqual(second[1]["id"], "rs_1")
        sent_call = second[2]
        self.assertEqual((sent_call["call_id"], sent_call["name"]), ("call_a", "search_docs"))
        self.assertEqual(json.loads(sent_call["arguments"]), {"query": "revenue"})
        self.assertEqual(second[3]["call_id"], "call_a")
        self.assertIn("METRIC revenue", second[3]["output"])
        # and the query result, as JSON text, against the second call
        self.assertEqual(third[-1]["type"], "function_call_output")
        self.assertEqual(third[-1]["call_id"], "call_b")
        self.assertEqual(json.loads(third[-1]["output"]),
                         {"columns": ["revenue_brl"], "rows": [["14738387.06"]], "row_count": 1})

    def test_every_body_is_plain_json(self):
        # Nothing the SDK could not serialise slipped into a request.
        for body in self.bodies:
            json.dumps(body)


@unittest.skipIf(SKIP, "the openai package is not installed")
class LastStepAndErrors(unittest.TestCase):

    def agent(self, handler, **options):
        client = OpenAI(api_key="placeholder-not-a-key", max_retries=0,
                        http_client=httpx.Client(transport=httpx.MockTransport(handler)))
        index = DocsIndex(load_catalog(FIXTURES / "catalog.yml"),
                          load_gold_models(FIXTURES / "manifest.json"))
        return Agent(client=client, warehouse=FakeWarehouse(), index=index, model="gpt-6-luna", **options)

    def test_last_step_requires_the_only_tool(self):
        bodies = []
        scripted = [
            api_response(1, [function_call("a", "search_docs", {"query": "revenue"})], usage(10, 5)),
            api_response(2, [function_call("b", "final_answer",
                                           {"answer": "Not established.", "answerable": False,
                                            "metrics_used": []})], usage(10, 5)),
        ]

        def handler(request):
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json=scripted[len(bodies) - 1])

        result = self.agent(handler, max_steps=2).ask("x")
        self.assertEqual(bodies[1]["tool_choice"], "required")
        self.assertEqual([tool["name"] for tool in bodies[1]["tools"]], ["final_answer"])
        self.assertEqual(result.stopped, "final_answer")

    def test_incomplete_response(self):
        def handler(request):
            body = api_response(1, [], usage(100, 4000, reasoning=4000))
            body["status"] = "incomplete"
            body["incomplete_details"] = {"reason": "max_output_tokens"}
            return httpx.Response(200, json=body)

        result = self.agent(handler).ask("x")
        self.assertEqual(result.stopped, "incomplete")
        self.assertTrue(any("max_output_tokens" in warning for warning in result.warnings))

    def test_http_error_becomes_a_result(self):
        def handler(request):
            return httpx.Response(401, json={"error": {
                "message": "Incorrect API key provided: sk-abc123***xyz for org-AbC123.",
                "type": "invalid_request_error", "code": "invalid_api_key"}})

        result = self.agent(handler).ask("x")
        self.assertEqual(result.stopped, "api_error")
        text = " ".join(result.warnings)
        self.assertIn("AuthenticationError", text)
        self.assertNotIn("sk-abc123", text)
        self.assertNotIn("AbC123", text)


if __name__ == "__main__":
    unittest.main()
