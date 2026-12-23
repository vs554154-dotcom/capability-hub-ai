"""The case flow, as a LangGraph graph.

A case is one person and one project. The graph has a node for each stage a case passes
through, in order, and a few of its own:

    read -> handed_off -> assessed -> learning -> trained -> awaiting_signoff | not_ready | cleared
         -> resume_ready -> started | not_selected -> settle -> (take -> read ...) -> end

* `read` reads the case from the records (journey.case_progress). Nothing about a case is
  kept by the graph: its stage is worked out from what the agents stored, every time, so
  the Workflow page, the orchestrator's rules and the pipeline cannot disagree.
* Each stage node says what the case waits for and who should act; its edge carries the
  case on only as far as the records show it has got.
* `settle` applies the hard stop (an output marked needs review that nobody has checked
  holds the next step) and lists the steps due that need no decision.
* `take` - only when the graph is run to move the case on - takes the first of those steps
  that is not held, claimed once (case_steps), then reads the case again; a decision about
  a person is never a step, so the graph stops where a person must act.

The orchestrator builds the graph once (`build`), giving it how to read a case, how to take
a step, and the agents' names for the hard stop's message.
"""
from __future__ import annotations

from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

# --------------------------------------------------------------------------- #
# The stages, the order rules that hold them, and the hard stop
# --------------------------------------------------------------------------- #

STAGES = [
    ("handed_off", "Handed off"), ("assessed", "Assessed"), ("learning", "Learning"),
    ("trained", "Trained"), ("awaiting_signoff", "Awaiting sign-off"), ("not_ready", "Not ready"),
    ("cleared", "Cleared"), ("resume_ready", "Resume ready"), ("started", "On the project"),
    ("not_selected", "Not selected"),
]
STAGE_LABEL = dict(STAGES)

# The hard stop. An output the verifier marked "needs review" holds every later step of
# its case until a person has checked it: each step below waits for the outputs it builds
# on. There is no going ahead anyway with a reason; the check is the way.
_BEFORE_TRACK = ("handoff", "assessment_builder", "answer_grader", "assessment_scorer")
REVIEWED_BEFORE: dict[str, tuple[str, ...]] = {
    "assessment": ("handoff",),
    "track": _BEFORE_TRACK,
    "post_check": (*_BEFORE_TRACK, "track_assigner"),
    "sign_off": (*_BEFORE_TRACK, "track_assigner", "post_training_check"),
    "resume": (*_BEFORE_TRACK, "track_assigner", "post_training_check"),
    "interview": (*_BEFORE_TRACK, "track_assigner", "post_training_check"),
    "decision": (*_BEFORE_TRACK, "track_assigner", "post_training_check"),
}
# The step each stage waits to take next, and the orchestrator's own steps that are held.
STAGE_NEXT = {"handed_off": "assessment", "assessed": "track", "trained": "post_check", "not_ready": "post_check",
              "awaiting_signoff": "sign_off", "cleared": "resume", "resume_ready": "resume"}
STEP_HELD_BY = {"draft_track": "track", "post_check": "post_check", "client_feedback": "track"}


def held_by(progress: dict[str, Any], step: str | None) -> list[dict[str, Any]]:
    """The unchecked outputs on a case that hold `step`."""
    return [r for r in progress.get("toReview") or [] if step and r["agent"] in REVIEWED_BEFORE[step]]


def furthest(progress: dict[str, Any]) -> str:
    """The furthest stage the records show the case at. Later points win: a decision over
    the resume, the resume over the sign-off, a check over the learning it may have come
    early to, and a track given early over the test it skipped."""
    decision = (progress.get("decision") or {}).get("outcome")
    status = (progress.get("check") or {}).get("status")
    if decision in ("started", "not_selected"):
        return decision
    if progress.get("eligible"):
        return "resume_ready"
    if status in ("cleared", "not_ready"):
        return status
    if status == "pending_signoff":
        return "awaiting_signoff"
    if progress.get("trained"):
        return "trained"
    if progress.get("steps"):
        return "learning"
    if progress.get("assessedAt"):
        return "assessed"
    return "handed_off"


# --------------------------------------------------------------------------- #
# What each stage waits for
# --------------------------------------------------------------------------- #

def _waiting(stage: str, p: dict[str, Any]) -> tuple[Any, str, str]:
    """Since when the case has been at `stage`, who it waits for, and what they should do."""
    check = p.get("check") or {}
    decision = p.get("decision") or {}
    interview = (p.get("interview") or {}).get("outcome")
    done, steps = p.get("stepsDone") or 0, p.get("steps") or 0
    return {
        "handed_off": (p.get("lastCapturedAt"), "employee", "Take the Level-1 assessment"),
        "assessed": (p.get("assessedAt"), "manager", "Give a learning track (manager or L&D)"),
        "learning": (p.get("lastCapturedAt"), "employee",
                     f"Finish the learning track: {done} of {steps} step{'' if steps == 1 else 's'} done"),
        "trained": (p.get("trainedAt"), "manager", "Run the post-training check"),
        "awaiting_signoff": (check.get("createdAt"), "manager", "Sign off the post-training check: cleared or not ready"),
        "not_ready": (check.get("signedOffAt"), "manager", "Agree more learning, then run a new post-training check"),
        "cleared": (check.get("signedOffAt"), "manager",
                    (p.get("reasons") or [None])[0] or "Check what still blocks the client resume"),
        "resume_ready": (check.get("signedOffAt"), "manager",
                         "Generate the client resume" if not p.get("resumeAt")
                         else "Record the client interview, or the client's decision" if not interview
                         else "Record the client's decision: started on the project, or not selected"
                         if interview == "passed"
                         else "Record the client's decision: the interview was not passed, so not selected"),
        "started": (decision.get("startedOn"), "nobody",
                    f"On the project since {decision.get('startedOn')}: nothing more to do on this case"),
        "not_selected": (decision.get("recordedAt"), "nobody",
                         "The client did not select them: hand them off to another project when one fits"),
    }[stage]


def _due(stage: str, p: dict[str, Any]) -> list[tuple[str, str]]:
    """The steps due on a case at `stage` that need no decision, each with the moment it
    became due (which keys its claim, so a step is taken once per moment)."""
    told = [] if not p.get("handedOff") or p.get("toldOfHandoff", True) else \
        [("handoff_notice", p.get("handedOffAt") or p.get("lastCapturedAt") or "")]
    check = p.get("check") or {}
    interview = p.get("interview") or {}
    # The client named skills it found weak: they are gaps now, so a track on them is drafted
    # for the manager and the person is told. Due once the interview is kept, at any stage after.
    client = [("client_feedback", interview.get("recordedAt") or "")] \
        if interview.get("weakSkills") and stage in ("resume_ready", "started", "not_selected") else []
    if stage == "assessed":
        return told + [("draft_track", p.get("assessedAt") or "")]
    if stage == "trained" and not p.get("pendingEvidence"):
        return told + [("post_check", p.get("trainedAt") or "")]
    if (stage == "awaiting_signoff" and not p.get("pendingEvidence") and p.get("lastProofAt")
            and p["lastProofAt"] > (check.get("createdAt") or "")):
        # Proof approved after the check was drafted: draft it again, so it sees the proof.
        return told + [("post_check", p["lastProofAt"])]
    if stage == "resume_ready":
        return told + [("cleared_notice", check.get("signedOffAt") or "")] + client
    if stage == "not_ready":
        return told + [("not_ready_notice", check.get("signedOffAt") or "")]
    return told + client


# --------------------------------------------------------------------------- #
# The graph
# --------------------------------------------------------------------------- #

class Case(TypedDict, total=False):
    user_id: str
    demand_id: str
    act: bool                          # take the steps that are due, or only say where the case is
    progress: dict[str, Any] | None    # what the records say; read by `read`
    stage: str
    since: Any
    waiting_for: str
    next_action: str
    held: list[str]                    # outputs marked needs review that hold the next step
    due: list[tuple[str, str]]
    taken: list[str]                   # steps taken on this run
    tried: list[str]                   # due steps already taken, claimed elsewhere or held, this run


# The path a case takes: each stage's next, and where it may branch.
_NEXT: dict[str, Callable[[str], str]] = {
    "handed_off": lambda f: "assessed",
    "assessed": lambda f: "learning",
    "learning": lambda f: "trained",
    "trained": lambda f: f if f in ("awaiting_signoff", "not_ready") else "cleared",
    "cleared": lambda f: "resume_ready",
    "resume_ready": lambda f: f,
}
_BRANCHES = {
    "handed_off": ["assessed"], "assessed": ["learning"], "learning": ["trained"],
    "trained": ["awaiting_signoff", "not_ready", "cleared"], "cleared": ["resume_ready"],
    "resume_ready": ["started", "not_selected"],
}


def build(
    read_case: Callable[[str, str], dict[str, Any] | None],
    take_step: Callable[[str, str, str, str], bool],
    agent_label: Callable[[str], str],
) -> Any:
    """The compiled graph. `read_case(user_id, demand_id)` gives the case's progress, or
    None when the person or the project is gone; `take_step(user_id, demand_id, step,
    moment)` takes a step once, True if it was taken now; `agent_label` names an agent."""

    def read(state: Case) -> Case:
        if state.get("progress") is not None and not state.get("taken") and not state.get("tried"):
            return {}                                       # given: only say where it is
        return {"progress": read_case(state["user_id"], state["demand_id"])}

    def at(stage: str) -> Callable[[Case], Case]:
        def node(state: Case) -> Case:
            since, waiting, step = _waiting(stage, state["progress"])
            return {"stage": stage, "since": since, "waiting_for": waiting, "next_action": step}
        node.__name__ = stage
        return node

    def onward(stage: str) -> Callable[[Case], str]:
        def edge(state: Case) -> str:
            reached = furthest(state["progress"])
            return "settle" if reached == stage else _NEXT[stage](reached)
        return edge

    def settle(state: Case) -> Case:
        stage, progress = state["stage"], state["progress"]
        held = held_by(progress, STAGE_NEXT.get(stage))
        out: Case = {"held": [r["id"] for r in held], "due": _due(stage, progress)}
        if held:
            out["waiting_for"] = "manager"
            out["next_action"] = "Check what the verifier marked first: " + ", ".join(
                sorted({agent_label(r["agent"]) for r in held}))
        return out

    def _open(state: Case) -> list[tuple[str, str]]:
        tried = set(state.get("tried") or [])
        return [(step, moment) for step, moment in state.get("due") or []
                if f"{step}:{moment}" not in tried]

    def after_settling(state: Case) -> str:
        return "take" if state.get("act") and _open(state) else END

    def take(state: Case) -> Case:
        step, moment = _open(state)[0]
        tried = [*(state.get("tried") or []), f"{step}:{moment}"]
        if held_by(state["progress"], STEP_HELD_BY.get(step)):
            return {"tried": tried}                         # the hard stop: a person checks first
        taken = take_step(state["user_id"], state["demand_id"], step, moment)
        return {"tried": tried, "taken": [*(state.get("taken") or []), step] if taken else state.get("taken") or []}

    graph = StateGraph(Case)
    graph.add_node("read", read)
    for stage, _ in STAGES:
        graph.add_node(stage, at(stage))
    graph.add_node("settle", settle)
    graph.add_node("take", take)

    graph.add_edge(START, "read")
    graph.add_conditional_edges("read", lambda s: "handed_off" if s.get("progress") else END, ["handed_off", END])
    for stage, _ in STAGES:
        if stage in _BRANCHES:
            graph.add_conditional_edges(stage, onward(stage), [*_BRANCHES[stage], "settle"])
        else:
            graph.add_edge(stage, "settle")                 # awaiting_signoff, not_ready, started, not_selected
    graph.add_conditional_edges("settle", after_settling, ["take", END])
    graph.add_edge("take", "read")
    return graph.compile()


# A case passes at most a dozen nodes; each step taken reads it again.
LIMIT = {"recursion_limit": 120}


def where(flow: Any, progress: dict[str, Any]) -> Case:
    """Where a case stands, from progress already read: no step is taken."""
    return flow.invoke({"progress": progress, "act": False}, LIMIT)


def move_on(flow: Any, user_id: str, demand_id: str) -> list[str]:
    """Take every step that is due on the case, once each, reading it again after each.
    Returns the steps taken."""
    return flow.invoke({"user_id": user_id, "demand_id": demand_id, "act": True}, LIMIT).get("taken") or []
