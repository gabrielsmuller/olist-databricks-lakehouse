"""An agent that answers business questions from the gold schema.

See docs/AGENT.md. The pieces:

    catalog.py      loads metrics/catalog.yml and the dbt manifest; validates them
    sql_guard.py    refuses anything but one SELECT on gold
    warehouse.py    run_sql: runs the checked statement, with a row limit and a timeout
    docs_index.py   search_docs: keyword search over the catalog and the dbt descriptions
    pricing.py      model names and prices, dated
    agent.py        the loop around the OpenAI API, and the structured result
"""

from agent.agent import Agent, AgentResult, SqlRun, Usage, ask

__all__ = ["Agent", "AgentResult", "SqlRun", "Usage", "ask"]
