"""The guide to writing a quiz, as a model receives it: the ``quiz_authoring_guide`` tool,
the server's instructions, and the session's record that the guide was served.

The guide's text is what the tool gives a model, so these tests read it from the tool's
result through a real MCP client session, never from the module's source.
"""

from __future__ import annotations

import asyncio
import re

import pytest
from fastmcp import Client

from quiz_tools_mcp import quiz
from quiz_tools_mcp.guide import GuideNotRead
from quiz_tools_mcp.server import APP_URL, EARLIER_INSTRUCTIONS_LIMIT, INSTRUCTIONS_LIMIT, instructions
from support import App, synthetic

#: The thirteen craft rules, in their order.
RULES = (
    "Quiz the idea, not the document.", "Paraphrase.", "Solvable cold.", "Fresh scenarios.", "Traps, not giveaways.",
    "Varied difficulty.", "Varied, hidden correct count.", "Teach in the explanation.", "Right-size.", "Score fair.",
    "Justify every question.", "Order-free, or say so.", "Sprinkle the written questions in.",
)
#: The tools that write quiz content, built in later steps: they refuse until the guide has been served.
WRITERS = ("upload_quiz", "replace_question", "add_question")


@pytest.fixture
def app() -> App:
    return App()


@pytest.fixture
def guide(app) -> str:
    return app.call("quiz_authoring_guide")


def part(guide: str, heading: str) -> str:
    """The text under ``heading``, up to the next heading of its level or above. A line inside
    a fenced example is not a heading."""
    level = len(heading) - len(heading.lstrip("#"))
    lines = guide.split("\n")
    start = lines.index(next(line for line in lines if line.startswith(heading)))
    kept, fenced = [lines[start]], False
    for line in lines[start + 1:]:
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(rf"#{{1,{level}}} ", line):
            break
        kept.append(line)
    return "\n" + "\n".join(kept) + "\n"


def handshake(app: App) -> str:
    async def read():
        async with Client(app.server) as mcp_client:
            return mcp_client.instructions
    return asyncio.run(read())


# ── the guide ───────────────────────────────────────────────────────────────


def test_the_guide_holds_every_one_of_the_thirteen_rules_each_with_its_check(guide):
    rules = part(guide, "## The rules")
    for number, title in enumerate(RULES, start=1):
        assert f"\n{number}. **{title}**" in rules, title
    blocks = re.split(r"^\d+\. \*\*", rules, flags=re.M)[1:]
    assert len(blocks) == 13
    assert all(block.count("Check:") == 1 for block in blocks)


def test_the_guide_holds_the_critic_pass_by_a_fresh_reviewer(guide):
    steps = part(guide, "## Steps")
    assert len(re.findall(r"^\d\. \*\*", steps, flags=re.M)) == 7  # inputs, read, write, self-audit, critic, validate, hand over
    critic = steps[steps.index("5. **Critic pass"):steps.index("6. **Validate**")]
    for said in ("Spawn a fresh subagent", "has not seen this conversation", "the source", "the justification sidecar",
                 "per-question verdict", "must not edit", "Rewrite only the failing questions",
                 "after 2 critic rounds", "do not loop a third time",
                 # what it checks of a written question, which the AI evaluator depends on
                 "the prompt bounds the answer", "the model answer alone fully answers it", "the key points are"):
        assert said in " ".join(critic.split()), said
    assert "4. **Self-audit: the craft gate.**" in steps  # the author's own pass comes first


def test_the_guide_holds_the_code_material_guidance(guide):
    code = part(guide, "## Code material")
    for heading in ("### Navigate the code", "### Build the flow map first (ground truth)", "### Question shapes",
                    "### Distractors (the trap, every time)", "### The rule swap (drill)", "### Formatting",
                    "### Justification sidecar (code reword)"):
        assert f"\n{heading}\n" in code, heading
    for shape in ("Trace-the-flow", "Routing / attribution", "Next-hop / branch", "Handoff", "Data-flow",
                  "Name-the-symbol", "Trace-the-output", "Complete-the-code"):
        assert f"- **{shape}**" in part(code, "### Question shapes"), shape
    for kind in ("Flow", "Routing", "Output", "Completion", "Symbol"):
        assert f"- **{kind}:**" in part(code, "### Distractors (the trap, every time)"), kind
    for step in ("Get the code.", "Find the flow.", "Honor the scope.", "Skip noise.", "Size guard."):
        assert f"**{step}**" in part(code, "### Navigate the code"), step
    assert "`<name>.flow-map.md`" in code and "**load-bearing, not incidental**" in code
    assert "Fence all code" in code and "rules 1–8" in code and "(9–13)" in code


def test_the_guide_holds_the_justification_sidecar_step(guide):
    sidecar = part(guide, "## The justification sidecar")
    assert "`<basename>.justification.md`" in sidecar and "one entry per question" in sidecar
    assert "- **Not source-locked:**" in sidecar and "- **Self-explanatory:**" in sidecar
    assert "fails rule 1" in sidecar
    reworded = part(guide, "### Justification sidecar (code reword)")
    assert "- **Load-bearing:**" in reworded and "- **Self-explanatory:**" in reworded
    assert "`<basename>.justification.md`, one entry per question" in " ".join(part(guide, "## Steps").split())


def test_the_guide_holds_the_audiences_the_file_shape_and_the_written_question_craft(guide):
    for audience in ("`domain` (default)", "`studied`", "`general`", "`drill`"):
        assert f"- {audience}:" in part(guide, "## The audience"), audience
    shape = part(guide, "## The shape of a quiz file")
    for field in ("topic", "subtopic", "difficulty", "style", "scoring_policy", "time_limit_minutes", "max_attempts",
                  "shuffle_questions", "shuffle_options", "reveal_answers", "visibility", "questions", "model_answer",
                  "key_points"):
        assert f"`{field}`" in shape, field
    written = part(guide, "### Written questions")
    for said in ("**Ask for a bounded answer.**", "**The model answer is the answer a strong solver would write**",
                 "**Key points: 2 to 4 of them, the model answer's essentials.**", "on five levels"):
        assert said in written, said


def test_the_guide_points_the_validator_step_at_validate_quiz_and_carries_no_skill_mechanics(guide):
    steps = " ".join(part(guide, "## Steps").split())
    assert "6. **Validate** the mechanics: call `validate_quiz` with the file's path." in steps
    assert "`valid: true` with an empty `warnings` list" in steps
    for mechanic in ("validate.py", "<scripts>", "CLAUDE_PLUGIN_ROOT", "SKILL.md", "CODE-MATERIAL.md", "quiz-create",
                     "quiz-upload", "ask_user_question", "Gmail", "cloudflared", "one-time code"):
        assert mechanic not in guide, mechanic


def test_what_the_guide_says_validate_quiz_returns_is_what_it_returns(app, guide):
    checked = app.call("validate_quiz", path=app.file("good.json", synthetic()))
    assert (checked["valid"], checked["warnings"]) == (True, [])
    refused = app.call("validate_quiz", path=app.file("bad.json", {**synthetic(), "questions": []}))
    assert refused["valid"] is False and refused["errors"]


def test_the_guide_sends_nothing_to_the_app_and_needs_no_sign_in():
    app = App(signed_in=False)
    assert app.call("quiz_authoring_guide").startswith("# Writing a quiz set for the quiz app")
    assert app.edge.requests == [] and app.cloudflared.calls == []


# ── the server's instructions ───────────────────────────────────────────────


def test_the_instructions_fit_what_claude_code_shows_of_them(app):
    for shown in (handshake(app), instructions(APP_URL)):  # as served, and for the live app's address
        assert len(shown) < INSTRUCTIONS_LIMIT == 4096


def test_the_instructions_say_to_read_the_guide_before_writing_and_to_validate_before_upload(app):
    shown = handshake(app)
    assert "Before writing or rewriting any quiz or any question, call quiz_authoring_guide and follow it" in shown
    assert "Before any upload, run validate_quiz on the file" in shown
    # What must be acted on comes first, so a harness with the earlier, shorter limit still shows it.
    for must in ("call quiz_authoring_guide", "run validate_quiz", "cloudflared access login"):
        assert shown.index(must) + len(must) < EARLIER_INSTRUCTIONS_LIMIT, must
        assert instructions(APP_URL).index(must) + len(must) < EARLIER_INSTRUCTIONS_LIMIT, must


def test_the_instructions_carry_the_rules_that_matter_most(app):
    shown = handshake(app)
    for rule in ("Quiz the idea, not the document", "Solvable cold", "Paraphrase", "Fresh scenarios",
                 "traps, not giveaways", "never says how many are correct", "why each wrong option is wrong",
                 "About one question in five is written", "Order-free", "justification sidecar", "fresh reviewer"):
        assert rule in shown, rule


# ── the session's record that the guide was served ──────────────────────────


@pytest.mark.parametrize("writer", WRITERS)
def test_a_tool_that_writes_quiz_content_is_refused_until_the_guide_has_been_served(app, writer):
    with pytest.raises(GuideNotRead) as refused:
        app.guide.require(writer)
    assert str(refused.value) == (
        f"{writer} writes quiz content, and quiz_authoring_guide has not been called in this session. Call "
        f"quiz_authoring_guide, follow it for what you are writing, then call {writer} again.")
    assert isinstance(refused.value, quiz.Problem)  # the kind of failure every tool reports as a message, not a crash

    app.call("quiz_authoring_guide")
    app.guide.require(writer)  # no refusal now


def test_only_the_guide_tool_sets_the_record(app):
    set_id = app.edge.seed()
    app.call("whoami")
    app.call("list_quizzes")
    app.call("get_quiz", set_id=set_id)
    app.call("get_question", set_id=set_id, position=1)
    app.call("export_quiz", set_id=set_id, path=app.path("out.json"))
    app.call("validate_quiz", path=app.file("good.json", synthetic()))
    assert app.result("get_quiz", set_id=999).is_error
    assert app.guide.served is False
    with pytest.raises(GuideNotRead):
        app.guide.require("upload_quiz")


def test_the_record_belongs_to_one_server_session(app):
    app.call("quiz_authoring_guide")
    app.call("quiz_authoring_guide")  # asking again is fine
    assert app.guide.served is True
    another = App()
    assert another.guide.served is False
    with pytest.raises(GuideNotRead):
        another.guide.require("upload_quiz")
