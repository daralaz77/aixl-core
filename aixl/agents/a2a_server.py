"""A REAL A2A agent exposing AIXL 0.3 over the actual Agent2Agent protocol (official `a2a-sdk`, JSON-RPC
over HTTP). Run it directly: `python -m aixl.agents.a2a_server [PORT]`. Any real A2A client (the SDK's
own `ClientFactory`, or another agent) can then call `aixl_compare`/`aixl_negotiate` over a real HTTP
round-trip — this is the piece that used to be `NotImplementedError` in
aixl/adapters/protocol_adapter.py (E-A2A, 2026-09-30), the counterpart of aixl/mcp_server.py for the A2A
protocol instead of MCP.

Exposes two skills:
- `aixl_compare`: immediate-response — a Message carrying `{"a": "...", "b": "..."}`, replied with
  `aixl.compare(a, b).to_dict()`.
- `aixl_negotiate`: a genuine multi-turn A2A TASK (E-A2A-NEGOTIATE, same day), not a single reply — see
  aixl/agents/a2a_negotiate.py for why and how; it pauses (TASK_STATE_INPUT_REQUIRED) and asks a human
  when, and only when, the disagreement involves an irreversible action.
No new negotiation semantics are introduced here; aixl/negotiation.py itself is untouched.

Production readiness (DevOps pass, 2026-10-01): `/healthz`/`/readyz`/`/metrics` routes (see
aixl/agents/observability.py), structured logging, and a container-friendly main() (PORT/host/public
URL all overridable by environment variables, not just the positional CLI arg) — see DEPLOYMENT.md for
the full deployment architecture, CI/CD pipeline, Docker/Kubernetes config and production checklist."""
import json
import logging
import os
import sys

from a2a.helpers.proto_helpers import get_data_parts, new_data_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes.agent_card_routes import create_agent_card_routes
from a2a.server.routes.jsonrpc_routes import create_jsonrpc_routes
from a2a.types.a2a_pb2 import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    Role,
)
from a2a.utils.errors import UnsupportedOperationError

import aixl
from aixl.agents.a2a_negotiate import resume_negotiation, start_negotiation
from aixl.agents.concurrency import run_cpu_bound
from aixl.agents.expiring_task_store import ExpiringTaskStore
from aixl.agents.observability import configure_logging, inc, observability_routes
from aixl.core.limits import max_input_chars
from aixl.negotiation import MAX_ROUNDS

log = logging.getLogger("aixl.a2a_server")

SKILL_ID = "aixl_compare"
NEGOTIATE_SKILL_ID = "aixl_negotiate"
OPEN_SKILL_ID = "aixl_open_signed"


def _signed_skills() -> list:
    """Advertised only when the receiver side is configured (aixl.keys): otherwise the skill answers UNAVAILABLE."""
    if not os.environ.get("AIXL_TRUSTED_KEYS"):
        return []
    return [AgentSkill(id=OPEN_SKILL_ID, name="aixl_open_signed",
                       description="Return the instruction of a signed hand-off (data part: skill, signed_json as a STRING) after checking signer, audience, freshness and replay.",
                       tags=["security", "signing"], input_modes=["application/json"], output_modes=["application/json"])]


def _open_json(signed_json) -> dict:
    """The signed object travels as a JSON STRING: A2A data parts are protobuf structs, which turn every integer into a float and would break the signature."""
    try:
        from aixl.keys import open_from_env
        signed = json.loads(signed_json)
    except ImportError:
        return {"state": "UNAVAILABLE", "text": None, "reason": "the optional dependency is missing: pip install cryptography"}
    except (TypeError, ValueError):
        return {"state": "MALFORMED", "text": None, "reason": "signed_json must be the signed object as a JSON string"}
    return open_from_env(signed)


def _agent_card(url: str) -> AgentCard:
    return AgentCard(
        name="aixl-core",
        description="Compares two instructions (or AIXL messages) for semantic equivalence, "
                    "similarity, drift; negotiates disagreements, escalating to a human when an "
                    "irreversible action is in dispute.",
        version=aixl.__version__,
        supported_interfaces=[AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0")],
        capabilities=AgentCapabilities(streaming=False),
        default_input_modes=["application/json"],
        default_output_modes=["application/json"],
        skills=[
            AgentSkill(
                id=SKILL_ID, name="aixl_compare",
                description="Compare two instructions for semantic equivalence, similarity and drift.",
                tags=["semantics", "equivalence"], input_modes=["application/json"], output_modes=["application/json"],
            ),
            AgentSkill(
                id=NEGOTIATE_SKILL_ID, name="aixl_negotiate",
                description="Resolve a disagreement between a sender and a receiver instruction via a "
                            "bounded, multi-turn A2A Task; pauses and asks a human when the disagreement "
                            "involves an irreversible action.",
                tags=["semantics", "negotiation"], input_modes=["application/json"], output_modes=["application/json"],
            ),
            *_signed_skills(),
        ],
    )


def request_problem(req) -> str:
    """Why this data part cannot be served ('' if it can). Checked first: a wrong type must answer a clean refusal, not an internal error with a traceback."""
    if not isinstance(req, dict):
        return "the data part must be an object"
    skill = req.get("skill")
    if skill == OPEN_SKILL_ID:
        return ""
    if skill == NEGOTIATE_SKILL_ID:
        names = ("sender_text", "receiver_text")
        rounds = req.get("max_rounds", 3)                    # protobuf data parts carry every number as a float
        if isinstance(rounds, bool) or not isinstance(rounds, (int, float)) or rounds != int(rounds) or not 0 <= rounds <= MAX_ROUNDS:
            return f"max_rounds must be a whole number from 0 to {MAX_ROUNDS}"
    else:
        names = ("a", "b")
    if not all(isinstance(req.get(n, ""), str) for n in names):
        return f"{names[0]} and {names[1]} must be strings"
    if skill == NEGOTIATE_SKILL_ID and any(len(req.get(n, "")) > max_input_chars() for n in names):
        return f"a text is over the analysis limit of {max_input_chars()} characters"
    return ""


class AixlAgentExecutor(AgentExecutor):
    """`aixl_compare` is immediate-response-only (one reply Message, never a Task). `aixl_negotiate` is
    the one case this agent genuinely needs A2A's stateful Task model for — see a2a_negotiate.py."""

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        inc("aixl_requests_total")
        data_parts = get_data_parts(context.message.parts) if context.message else []
        req = data_parts[0] if data_parts else {}

        try:
            problem = "" if context.current_task is not None and isinstance(req, dict) else request_problem(req)
            if problem:
                inc("aixl_errors_total")
                await event_queue.enqueue_event(new_data_message({"error": "invalid_request", "reason": problem}, role=Role.ROLE_AGENT,
                                                                 context_id=context.context_id, task_id=context.task_id))
                return
            if context.current_task is not None:
                await resume_negotiation(context, event_queue, req)
                return
            if req.get("skill") == NEGOTIATE_SKILL_ID:
                inc("aixl_negotiate_started_total")
                await start_negotiation(context, event_queue, req)
                return

            if req.get("skill") == OPEN_SKILL_ID:
                inc("aixl_open_signed_total")
                opened = await run_cpu_bound(_open_json, req.get("signed_json"))
                await event_queue.enqueue_event(new_data_message(opened, role=Role.ROLE_AGENT, context_id=context.context_id, task_id=context.task_id))
                return

            inc("aixl_compare_total")
            # aixl.compare() is CPU-bound, regex-heavy, synchronous code. Calling it directly here, or
            # even via a bare asyncio.to_thread, lets an unbounded number of OS threads all contend for
            # the GIL and the container's real CPU budget at once — confirmed for real: a burst of 900
            # concurrent aixl_compare calls on 1 CPU still pushed /healthz latency past 4s even after
            # switching to asyncio.to_thread alone, because ~32 default ThreadPoolExecutor workers were
            # all fighting over the same single core. run_cpu_bound() (aixl/agents/concurrency.py) adds
            # a small semaphore on top, so only a few calls run at once and /healthz actually gets
            # scheduled promptly in between — re-verified with the same 900-request burst after adding it.
            a, b = req.get("a", ""), req.get("b", "")
            result = await run_cpu_bound(aixl.compare_verified, a, b)          # dict; never EQUIVALENT without proof
            reply = new_data_message(result, role=Role.ROLE_AGENT,
                                      context_id=context.context_id, task_id=context.task_id)
            await event_queue.enqueue_event(reply)
        except Exception:
            inc("aixl_errors_total")
            log.exception("execute() failed")
            raise

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise UnsupportedOperationError("aixl-core's A2A agent does not support cancelling a "
                                         "negotiation task mid-flight yet")


def build_app(url: str, guard=None):
    """`guard`: a GuardConfig (default: from the environment). Pass `False` to build the bare app (tests of the protocol itself)."""
    from starlette.applications import Starlette

    from aixl.agents.guard import Guard, GuardConfig

    card = _agent_card(url)
    handler = DefaultRequestHandler(AixlAgentExecutor(), ExpiringTaskStore(), card)
    routes = (observability_routes() + create_agent_card_routes(card)
              + create_jsonrpc_routes(handler, rpc_url="/"))
    app = Starlette(routes=routes)
    if guard is False:
        return app
    return Guard(app, guard or GuardConfig.from_env())


def main():
    import uvicorn

    configure_logging()
    port = int(os.environ.get("PORT") or (sys.argv[1] if len(sys.argv) > 1 else 8766))
    host = os.environ.get("AIXL_A2A_HOST", "127.0.0.1")
    public_url = os.environ.get("AIXL_A2A_PUBLIC_URL") or f"http://127.0.0.1:{port}/"
    from aixl.agents.guard import GuardConfig, startup_problem
    cfg = GuardConfig.from_env()
    problem = startup_problem(host, cfg)
    if problem:
        log.error(problem)
        sys.exit(2)
    if not cfg.token:
        log.warning("running WITHOUT authentication (loopback only or AIXL_A2A_ALLOW_ANONYMOUS=1); rate limit %s/min per client", cfg.rate_per_min)
    app = build_app(public_url, cfg)
    log.info("starting aixl a2a agent on %s:%s (public url: %s)", host, port, public_url)
    uvicorn.run(app, host=host, port=port, log_level=os.environ.get("AIXL_LOG_LEVEL", "info").lower(),
                log_config=None)


if __name__ == "__main__":
    main()
