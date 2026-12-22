"""Long Horizon Coding: built-in SwarmFlow orchestration.

This script only orchestrates. Every stage, prompt and policy lives in the
built-in ``jiuwenswarm.long_horizon`` package; the host binds a run to its
project only when this exact published script is launched (digest-checked).
A resumed run calls the same stages again: each returns its saved outcome
when it already finished, so the run continues where it was interrupted.
"""

from swarmflow import phase

from jiuwenswarm.long_horizon.flow import lh

META = {
    "name": "long-horizon-coding",
    "description": "Long-horizon coding on the Team Code project: P0 draft, clarification and planning on the frozen start, public checks, implementation and independent review until acceptance",
    "whenToUse": "The Long Horizon Coding built-in skill launches this workflow; do not call it directly",
    "phases": [
        {"title": "P0", "detail": "Freeze the starting state and write the first implementation draft"},
        {"title": "Understand", "detail": "Clarify the requirement, recall memory and localize code on the frozen start"},
        {"title": "Plan", "detail": "Derive the Goal Contract and the Initial Plan"},
        {"title": "Public checks", "detail": "Generate and independently review executable checks per criterion"},
        {"title": "Implement", "detail": "Implement the plan on top of P0 (P1)"},
        {"title": "Review", "detail": "Alternate independent review and rework until acceptance; audit coverage"},
        {"title": "Deliver", "detail": "Report the delivered candidate, checks and open questions"},
    ],
}


async def run(args):
    state = await lh.start(args)
    early = lh.early_report(state)
    if early is not None:
        return early
    try:
        phase("P0")
        s0 = await lh.freeze(state)
        p0 = await lh.implement_p0(state, s0)
        phase("Understand")
        understanding = await lh.understand(state, s0)
        phase("Plan")
        await lh.plan(state, s0, understanding)
        phase("Public checks")
        checks = await lh.public_checks(state, s0)
        if not lh.may_implement(state, checks):
            phase("Deliver")
            return await lh.deliver_partial(state, p0, checks)
        phase("Implement")
        p1 = await lh.implement_p1(state, p0)
        phase("Review")
        outcome = await lh.review(state, p1)
        phase("Deliver")
        return await lh.deliver(state, outcome)
    except lh.RECOVERABLE as exc:
        return await lh.deliver_failure(state, exc)
