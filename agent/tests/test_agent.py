"""The agent loop with a fake OpenAI client and a fake warehouse.

Nothing here touches the network. The fake client returns scripted
responses in the shape the Responses API documents (output items of type
`function_call` with `call_id`, `name` and `arguments`; `usage` with
`input_tokens`, `output_tokens` and their details), and records every
request so the tests can check what the model would have been sent.

What these tests cannot show: that the real API accepts these requests and
answers in this shape. Only a live run shows that (docs/AGENT.md).
"""

import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from agent.agent import LAST_STEP_NOTE, MAX_TOOL_OUTPUT_CHARS, Agent, _rows_for_model, tool_definitions
from agent.catalog import load_catalog, load_gold_models
from agent.docs_index import DocsIndex
from agent.sql_guard import check_sql
from agent.warehouse import QueryResult, WarehouseError

FIXTURES = Path(__file__).parent / "fixtures"


def call(name, arguments, call_id="call_1"):
    return SimpleNamespace(type="function_call", id="fc_" + call_id, call_id=call_id,
                           name=name, arguments=json.dumps(arguments))


def response(*items, input_tokens=100, output_tokens=20, cached=0, reasoning=0, text="",
             status="completed", incomplete_reason=None, cache_write=0):
    return SimpleNamespace(
        output=list(items),
        output_text=text,
        status=status,
        incomplete_details=SimpleNamespace(reason=incomplete_reason) if incomplete_reason else None,
        usage=SimpleNamespace(
            input_tokens=input_tokens, output_tokens=output_tokens,
            input_tokens_details=SimpleNamespace(cached_tokens=cached, cache_write_tokens=cache_write),
            output_tokens_details=SimpleNamespace(reasoning_tokens=reasoning),
        ),
    )


class FakeClient:
    """client.responses.create(...) returns the scripted responses in turn."""

    def __init__(self, *scripted):
        self._scripted = list(scripted)
        self.requests = []
        self.responses = self

    def create(self, **request):
        # Copy the conversation: the agent keeps appending to the same list.
        self.requests.append({**request, "input": list(request["input"])})
        if not self._scripted:
            raise AssertionError("The agent made more requests than the test scripted.")
        item = self._scripted.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeWarehouse:
    """Applies the real guard, then returns canned rows."""

    max_rows = 200

    def __init__(self, columns=("revenue_brl",), rows=(("14738387.06",),), fail_with=None,
                 truncated=False, cells_cut=False):
        self.columns, self.rows, self.fail_with = list(columns), [list(r) for r in rows], fail_with
        self.truncated, self.cells_cut = truncated, cells_cut
        self.statements = []

    def run(self, sql):
        checked = check_sql(sql)
        self.statements.append(checked.executed)
        if self.fail_with:
            raise WarehouseError(self.fail_with, sql_executed=checked.executed)
        return QueryResult(
            sql_submitted=checked.submitted, sql_executed=checked.executed, tables=checked.tables,
            columns=self.columns, rows=self.rows, row_count=len(self.rows), seconds=0.5,
            truncated=self.truncated, cells_cut=self.cells_cut,
        )


def make_agent(client, warehouse=None, **options):
    index = DocsIndex(load_catalog(FIXTURES / "catalog.yml"), load_gold_models(FIXTURES / "manifest.json"))
    options.setdefault("model", "gpt-6-luna")
    return Agent(client=client, warehouse=warehouse or FakeWarehouse(), index=index, **options)


REVENUE_SQL = ("select sum(o.total_order_value) as revenue_brl from gold.obt_orders as o "
               "where o.order_status not in ('canceled', 'unavailable') and o.has_items")
FINAL = {"answer": "Revenue is BRL 14,738,387.06, canceled and unavailable orders excluded.",
         "answerable": True, "metrics_used": ["revenue"]}


class HappyPath(unittest.TestCase):

    def setUp(self):
        self.client = FakeClient(
            response(call("search_docs", {"query": "revenue"}, "c1"), input_tokens=900, output_tokens=30),
            response(call("run_sql", {"sql": REVENUE_SQL}, "c2"), input_tokens=1500, output_tokens=60, cached=800),
            response(call("final_answer", FINAL, "c3"), input_tokens=1700, output_tokens=50, cached=1400, reasoning=10),
        )
        self.warehouse = FakeWarehouse()
        self.result = make_agent(self.client, self.warehouse).ask("What is total revenue?")

    def test_answer_and_fields(self):
        result = self.result
        self.assertEqual(result.answer, FINAL["answer"])
        self.assertIs(result.answerable, True)
        self.assertEqual(result.metrics_used, ["revenue"])
        self.assertEqual(result.stopped, "final_answer")
        self.assertEqual(result.warnings, [])
        self.assertTrue(result.grounded)
        self.assertEqual((result.model, result.context_mode), ("gpt-6-luna", "search"))

    def test_sql_is_recorded_with_its_rows(self):
        (run,) = self.result.sql
        self.assertTrue(run.ok)
        self.assertEqual(run.sql_submitted, REVENUE_SQL)
        self.assertEqual(run.sql_executed, self.warehouse.statements[0])
        self.assertEqual((run.columns, run.rows, run.row_count), (["revenue_brl"], [["14738387.06"]], 1))
        self.assertEqual(run.tables, ["gold.obt_orders"])

    def test_usage_is_summed_over_every_request(self):
        usage = self.result.usage
        self.assertEqual(usage.requests, 3)
        self.assertEqual(usage.input_tokens, 4100)
        self.assertEqual(usage.cached_input_tokens, 2200)
        self.assertEqual(usage.output_tokens, 140)
        self.assertEqual(usage.reasoning_tokens, 10)
        # (1900 uncached * 0.10 + 2200 cached * 0.01 + 140 output * 0.50) / 1e6
        self.assertAlmostEqual(self.result.estimated_cost_usd, 0.000282, places=6)

    def test_timings(self):
        self.assertEqual(self.result.sql_seconds, 0.5)
        self.assertGreaterEqual(self.result.latency_seconds, self.result.model_seconds)

    def test_tool_results_go_back_with_their_call_id(self):
        second, third = self.client.requests[1]["input"], self.client.requests[2]["input"]
        self.assertEqual(second[0], {"role": "user", "content": "What is total revenue?"})
        self.assertEqual(second[1].call_id, "c1")            # the model's own item, passed back
        self.assertEqual(second[2]["type"], "function_call_output")
        self.assertEqual(second[2]["call_id"], "c1")
        self.assertIn("METRIC revenue", second[2]["output"])
        sql_output = json.loads(third[4]["output"])
        self.assertEqual(third[4]["call_id"], "c2")
        self.assertEqual(sql_output, {"columns": ["revenue_brl"], "rows": [["14738387.06"]], "row_count": 1})

    def test_request_shape(self):
        request = self.client.requests[0]
        self.assertEqual(request["model"], "gpt-6-luna")
        self.assertEqual([t["name"] for t in request["tools"]], ["run_sql", "search_docs", "final_answer"])
        self.assertNotIn("temperature", request)
        self.assertNotIn("reasoning", request)
        self.assertIn("Every number in your answer must come from the result of a run_sql call",
                      request["instructions"])
        # search mode: the map, not the definitions
        self.assertIn("Metric ids: revenue", request["instructions"])
        self.assertNotIn("sum(o.total_order_value)", request["instructions"])

    def test_trace_and_dict(self):
        kinds = [(entry["type"], entry.get("tool")) for entry in self.result.trace]
        self.assertEqual(kinds, [("model", None), ("tool", "search_docs"), ("model", None),
                                 ("tool", "run_sql"), ("model", None), ("tool", "final_answer")])
        data = self.result.to_dict()
        json.dumps(data)                                      # serialisable as it is
        self.assertTrue(data["grounded"])
        self.assertEqual(data["sql"][0]["rows"], [["14738387.06"]])
        self.assertEqual(data["usage"]["requests"], 3)


class ContextModes(unittest.TestCase):

    def test_full_mode_has_the_catalog_and_no_search_tool(self):
        client = FakeClient(
            response(call("run_sql", {"sql": REVENUE_SQL}, "c1")),
            response(call("final_answer", FINAL, "c2")),
        )
        result = make_agent(client, context_mode="full").ask("What is total revenue?")
        request = client.requests[0]
        self.assertEqual([t["name"] for t in request["tools"]], ["run_sql", "final_answer"])
        self.assertIn("METRIC revenue", request["instructions"])
        self.assertIn("sum(o.total_order_value)", request["instructions"])
        self.assertIn("is_late (boolean)", request["instructions"])
        self.assertEqual(result.context_mode, "full")

    def test_search_is_not_run_in_full_mode(self):
        client = FakeClient(
            response(call("search_docs", {"query": "revenue"}, "c1")),
            response(call("final_answer", {**FINAL, "answerable": False, "metrics_used": []}, "c2")),
        )
        make_agent(client, context_mode="full").ask("x")
        self.assertIn("Unknown tool", client.requests[1]["input"][2]["output"])

    def test_tools_are_strict(self):
        for tool in tool_definitions("search", 200):
            self.assertEqual(tool["type"], "function")
            self.assertIs(tool["strict"], True)
            self.assertIs(tool["parameters"]["additionalProperties"], False)
            self.assertEqual(sorted(tool["parameters"]["required"]), sorted(tool["parameters"]["properties"]))


class WhenThingsGoWrong(unittest.TestCase):

    def test_refused_sql_is_reported_to_the_model_and_recorded(self):
        client = FakeClient(
            response(call("run_sql", {"sql": "select * from bronze.orders"}, "c1")),
            response(call("run_sql", {"sql": "drop table gold.obt_orders"}, "c2")),
            response(call("run_sql", {"sql": REVENUE_SQL}, "c3")),
            response(call("final_answer", FINAL, "c4")),
        )
        warehouse = FakeWarehouse()
        result = make_agent(client, warehouse).ask("What is total revenue?")
        self.assertEqual([run.ok for run in result.sql], [False, False, True])
        self.assertIn("refused", result.sql[0].error)
        self.assertIsNone(result.sql[0].sql_executed)
        self.assertEqual(len(warehouse.statements), 1)        # only the good one ran
        self.assertIn("Refused before running", client.requests[1]["input"][2]["output"])
        self.assertEqual(result.warnings, [])

    def test_warehouse_error_goes_back_to_the_model(self):
        client = FakeClient(
            response(call("run_sql", {"sql": REVENUE_SQL}, "c1")),
            response(call("final_answer", {"answer": "I could not run the query.",
                                           "answerable": False, "metrics_used": []}, "c2")),
        )
        result = make_agent(client, FakeWarehouse(fail_with="ServerOperationError: boom")).ask("x")
        self.assertEqual(json.loads(client.requests[1]["input"][2]["output"]),
                         {"error": "ServerOperationError: boom"})
        self.assertFalse(result.grounded)
        self.assertIs(result.answerable, False)
        # the statement that failed is on record, as it was sent
        self.assertEqual(result.sql[0].sql_executed, check_sql(REVENUE_SQL).executed)
        self.assertEqual(result.sql[0].error, "ServerOperationError: boom")

    def test_query_that_reads_no_table_does_not_ground_an_answer(self):
        for sql in ("select 14738387.06 as revenue_brl", "select * from values (1) as t(n)"):
            client = FakeClient(
                response(call("run_sql", {"sql": sql}, "c1")),
                response(call("final_answer", FINAL, "c2")),
            )
            result = make_agent(client).ask("What is total revenue?")
            self.assertTrue(result.sql[0].ok, msg=sql)
            self.assertEqual(result.sql[0].tables, [])
            self.assertFalse(result.grounded, msg=sql)
            self.assertTrue(any("not grounded" in warning for warning in result.warnings), msg=sql)

    def test_final_answer_in_the_same_response_as_its_query(self):
        client = FakeClient(response(call("run_sql", {"sql": REVENUE_SQL}, "c1"),
                                     call("final_answer", FINAL, "c2")))
        result = make_agent(client).ask("What is total revenue?")
        self.assertEqual(result.stopped, "final_answer")
        self.assertTrue(any("same response as other tool calls (run_sql)" in warning
                            for warning in result.warnings))

    def test_search_that_raises_does_not_end_the_question(self):
        client = FakeClient(
            response(call("search_docs", {"query": "revenue"}, "c1")),
            response(call("final_answer", {**FINAL, "answerable": False, "metrics_used": []}, "c2")),
        )
        agent = make_agent(client)
        agent.index.search = lambda query: 1 / 0
        result = agent.ask("x")
        self.assertIn("The search failed (ZeroDivisionError)", client.requests[1]["input"][2]["output"])
        self.assertEqual(result.stopped, "final_answer")

    def test_search_output_is_capped(self):
        client = FakeClient(
            response(call("search_docs", {"query": "revenue"}, "c1")),
            response(call("final_answer", {**FINAL, "answerable": False, "metrics_used": []}, "c2")),
        )
        agent = make_agent(client)
        agent.index.search = lambda query: [SimpleNamespace(text="y" * 50000)]
        agent.ask("x")
        sent = client.requests[1]["input"][2]["output"]
        self.assertLess(len(sent), MAX_TOOL_OUTPUT_CHARS + 100)
        self.assertIn("cut for length", sent)

    def test_unanswerable_question(self):
        client = FakeClient(
            response(call("search_docs", {"query": "profit margin"}, "c1")),
            response(call("final_answer", {"answer": "Gold has no costs, so profit cannot be computed.",
                                           "answerable": False, "metrics_used": []}, "c2")),
        )
        result = make_agent(client).ask("What was the profit margin in 2017?")
        self.assertIs(result.answerable, False)
        self.assertEqual(result.sql, [])
        self.assertEqual(result.warnings, [])
        self.assertIn("NOT AVAILABLE IN GOLD", client.requests[1]["input"][2]["output"])

    def test_answer_without_a_query_is_flagged(self):
        client = FakeClient(response(call("final_answer", FINAL, "c1")))
        result = make_agent(client).ask("What is total revenue?")
        self.assertFalse(result.grounded)
        self.assertTrue(any("not grounded" in warning for warning in result.warnings))

    def test_unknown_metric_id_is_flagged(self):
        client = FakeClient(
            response(call("run_sql", {"sql": REVENUE_SQL}, "c1")),
            response(call("final_answer", {**FINAL, "metrics_used": ["net_revenue"]}, "c2")),
        )
        result = make_agent(client).ask("x")
        self.assertTrue(any("not in the catalog" in warning for warning in result.warnings))

    def test_no_metric_cited_is_flagged(self):
        client = FakeClient(
            response(call("run_sql", {"sql": REVENUE_SQL}, "c1")),
            response(call("final_answer", {**FINAL, "metrics_used": []}, "c2")),
        )
        result = make_agent(client).ask("x")
        self.assertTrue(any("No catalog metric was cited" in warning for warning in result.warnings))

    def test_prose_instead_of_final_answer(self):
        client = FakeClient(response(text="Revenue is about 14 million."))
        result = make_agent(client).ask("x")
        self.assertEqual(result.stopped, "text")
        self.assertEqual(result.answer, "Revenue is about 14 million.")
        self.assertIsNone(result.answerable)
        self.assertTrue(result.warnings)

    def test_response_cut_short_is_not_called_an_answer(self):
        client = FakeClient(response(status="incomplete", incomplete_reason="max_output_tokens",
                                     output_tokens=4000))
        result = make_agent(client).ask("x")
        self.assertEqual(result.stopped, "incomplete")
        self.assertIsNone(result.answerable)
        self.assertTrue(any("max_output_tokens" in warning for warning in result.warnings))
        self.assertEqual(result.usage.output_tokens, 4000)     # still paid for, still counted

    def test_step_limit(self):
        client = FakeClient(
            response(call("search_docs", {"query": "revenue"}, "c1")),
            response(call("search_docs", {"query": "orders"}, "c2")),
            response(call("final_answer", {"answer": "Not established.", "answerable": False,
                                           "metrics_used": []}, "c3")),
        )
        result = make_agent(client, max_steps=3).ask("x")
        last = client.requests[2]
        # The last request offers only final_answer, requires a call, and says so.
        self.assertEqual([t["name"] for t in last["tools"]], ["final_answer"])
        self.assertEqual(last["tool_choice"], "required")
        self.assertNotIn("tool_choice", client.requests[0])
        self.assertEqual(last["input"][-1], {"role": "user", "content": LAST_STEP_NOTE})
        self.assertEqual(result.stopped, "final_answer")
        self.assertEqual(result.usage.requests, 3)

    def test_step_limit_without_an_answer(self):
        client = FakeClient(*[response(call("search_docs", {"query": "revenue"}, f"c{i}"))
                              for i in range(2)])
        result = make_agent(client, max_steps=2).ask("x")
        self.assertEqual(result.stopped, "max_steps")
        self.assertIsNone(result.answerable)
        self.assertTrue(any("No final answer" in warning for warning in result.warnings))

    def test_api_error_gives_a_result_not_an_exception(self):
        client = FakeClient(RuntimeError("Incorrect API key provided: sk-abc123***xyz. Check it."))
        result = make_agent(client).ask("x")
        self.assertEqual(result.stopped, "api_error")
        self.assertNotIn("sk-abc123", " ".join(result.warnings))
        self.assertEqual(result.usage.requests, 0)

    def test_api_error_hides_organisation_and_project_ids(self):
        client = FakeClient(RuntimeError("Rate limit reached for org-AbC123xyz in project proj_Zz9 on requests."))
        text = " ".join(make_agent(client).ask("x").warnings)
        self.assertNotIn("AbC123xyz", text)
        self.assertNotIn("Zz9", text)
        self.assertIn("Rate limit reached", text)

    def test_bad_arguments(self):
        bad = SimpleNamespace(type="function_call", id="fc", call_id="c1", name="run_sql", arguments="{not json")
        client = FakeClient(response(bad), response(call("final_answer", {**FINAL, "answerable": False,
                                                                           "metrics_used": []}, "c2")))
        result = make_agent(client).ask("x")
        self.assertIn("not valid JSON", client.requests[1]["input"][2]["output"])
        self.assertEqual(result.sql, [])

    def test_two_tool_calls_in_one_response(self):
        client = FakeClient(
            response(call("search_docs", {"query": "revenue"}, "c1"), call("run_sql", {"sql": REVENUE_SQL}, "c2")),
            response(call("final_answer", FINAL, "c3")),
        )
        result = make_agent(client).ask("x")
        sent = client.requests[1]["input"]
        self.assertEqual([item["call_id"] for item in sent if isinstance(item, dict) and "call_id" in item],
                         ["c1", "c2"])
        self.assertTrue(result.grounded)


class NotesToTheModel(unittest.TestCase):

    def test_no_note_when_nothing_was_shortened(self):
        self.assertNotIn("notes", json.loads(_rows_for_model(["n"], [[1]], False, 200)))

    def test_row_limit_and_length_are_both_said(self):
        rows = [[f"category_{i:04d}", "1234567.89"] for i in range(200)]
        sent = json.loads(_rows_for_model(["c", "v"], rows, True, 200))
        self.assertEqual(len(sent["notes"]), 2)
        self.assertIn("more than 200 rows", sent["notes"][0])
        self.assertIn("Only the first", sent["notes"][1])
        self.assertLess(len(sent["rows"]), 200)

    def test_all_three(self):
        rows = [["x" * 500 + "... [cut: the value has 9000 characters]"] for _ in range(200)]
        text = _rows_for_model(["j"], rows, True, 200, cells_cut=True)
        sent = json.loads(text)
        self.assertEqual(len(sent["notes"]), 3)
        self.assertIn("too long and was cut", sent["notes"][1])
        self.assertLessEqual(len(text), MAX_TOOL_OUTPUT_CHARS)
        self.assertGreater(len(sent["rows"]), 0)       # the model still sees something

    def test_cut_cell_reaches_the_model_and_the_warnings(self):
        warehouse = FakeWarehouse(columns=("j",), rows=(("x" * 500 + "... [cut: the value has 9000 characters]",),),
                                  cells_cut=True, truncated=True)
        client = FakeClient(
            response(call("run_sql", {"sql": "select 1 from gold.obt_orders"}, "c1")),
            response(call("final_answer", FINAL, "c2")),
        )
        result = make_agent(client, warehouse).ask("x")
        sent = json.loads(client.requests[1]["input"][2]["output"])
        self.assertEqual(len(sent["notes"]), 2)
        self.assertTrue(result.sql[0].cells_cut)
        self.assertTrue(any("cell limit" in warning for warning in result.warnings))
        self.assertTrue(any("row limit" in warning for warning in result.warnings))


class CostAndOptions(unittest.TestCase):

    def test_cache_write_tokens_are_priced(self):
        client = FakeClient(
            response(call("run_sql", {"sql": REVENUE_SQL}, "c1"), input_tokens=10000, output_tokens=100,
                     cache_write=9000),
            response(call("final_answer", FINAL, "c2"), input_tokens=10500, output_tokens=100, cached=9000),
        )
        result = make_agent(client).ask("x")
        self.assertEqual(result.usage.cache_write_tokens, 9000)
        # plain (20500 - 9000 - 9000) * 0.10 + cached 9000 * 0.01 + written 9000 * 0.125 + output 200 * 0.50
        self.assertAlmostEqual(result.estimated_cost_usd, (2500 * 0.10 + 90 + 1125 + 100) / 1e6, places=6)

    def test_unknown_model_has_no_cost(self):
        client = FakeClient(response(call("final_answer", {**FINAL, "answerable": False, "metrics_used": []})))
        result = make_agent(client, model="some-future-model").ask("x")
        self.assertIsNone(result.estimated_cost_usd)
        self.assertEqual(result.model, "some-future-model")

    def test_reasoning_effort_is_sent_only_when_set(self):
        client = FakeClient(response(call("final_answer", {**FINAL, "answerable": False, "metrics_used": []})))
        make_agent(client, reasoning_effort="low").ask("x")
        self.assertEqual(client.requests[0]["reasoning"], {"effort": "low"})

    def test_long_result_is_shortened_for_the_model_only(self):
        rows = [[f"category_{i:04d}", "1234567.89"] for i in range(200)]
        warehouse = FakeWarehouse(columns=("product_category", "revenue_brl"), rows=rows)
        client = FakeClient(
            response(call("run_sql", {"sql": "select 1 from gold.obt_orders"}, "c1")),
            response(call("final_answer", FINAL, "c2")),
        )
        result = make_agent(client, warehouse).ask("x")
        sent = json.loads(client.requests[1]["input"][2]["output"])
        self.assertLess(len(sent["rows"]), 200)
        self.assertEqual(len(sent["notes"]), 1)
        self.assertIn("Only the first", sent["notes"][0])
        self.assertEqual(result.sql[0].row_count, 200)        # the record keeps them all


if __name__ == "__main__":
    unittest.main()
