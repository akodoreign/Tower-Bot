"""The module grader reported a hardcoded default as a verdict for three months.

campaign_docs/skills/module_quality.md records 54 nightly self-evaluations. The
first 20 have scores that move (0, 1, 2, 3, 4) and gaps that cite exact failing
lines. Every one of the 34 after 2026-05-15 reads exactly "5/10" with "Content
gaps: None identified" -- because 5 was the default in the result dict, the
reply was truncating before OVERALL_SCORE, and the parse failure silently left
the default in place.

A grader that cannot grade has to say so. This is the same failure class as the
learning loop recording a truncated reply as "nothing worth learning today".
"""

import inspect

from src import module_quality_trainer as mqt


def test_score_does_not_default_to_a_number():
    """The default must be None, or a parse failure reads as a real verdict."""
    src = inspect.getsource(mqt._compare_to_reference)
    marker = '"overall_score": None'
    assert marker in src, "overall_score still defaults to a number"
    assert '"overall_score": 5' not in src


def test_failed_critique_is_flagged_not_silently_defaulted():
    src = inspect.getsource(mqt._compare_to_reference)
    assert "critique_ok" in src
    # And it must be derived from actually parsing the score, not assumed.
    assert 'result["critique_ok"] = result["overall_score"] is not None' in src


def test_skill_file_never_prints_a_score_the_grader_did_not_produce():
    src = inspect.getsource(mqt._update_quality_skill_file)
    assert "score_line" in src
    assert "NOT SCORED" in src, "a failed critique still writes a number"


def test_grader_prompt_is_context_sized():
    """~9,500 chars in, ~900 tokens of structured output demanded. Unsized,
    Ollama truncates the REPLY -- which is generated last, so the scores parse
    and the gaps are lost."""
    src = inspect.getsource(mqt._ask_ollama)
    assert "num_ctx" in src and "_fit_ctx" in src
    assert "num_predict" in src


def test_fit_ctx_only_raises():
    fit = mqt._fit_ctx
    assert fit("") >= 8192
    assert fit("x" * 200_000) <= 32768
    sizes = [fit("x" * n) for n in (100, 5_000, 40_000, 120_000)]
    assert sizes == sorted(sizes)


def test_critique_gets_a_thinking_token_budget():
    """qwen3 spends num_predict on thinking as well as visible output. At the
    900 default the reply died mid-format, after the scores and before the gaps."""
    src = inspect.getsource(mqt._compare_to_reference)
    assert "reply_tokens=" in src, "the critique call uses the default budget"


def test_truncation_is_reported():
    src = inspect.getsource(mqt._ask_ollama)
    assert "context overflow" in src


# ---------------------------------------------------------------------------
# Type-aware rubric
#
# A difficulty 8 INVESTIGATION module -- clue web, suspect board, witness
# timelines, and an explicit "No Tactical Map" -- was failed CRITICAL for "No
# stat blocks: enemies cannot be run in combat" and for having no numbered
# areas. Both absences are correct for that type. The rubric hardcoded one
# shape: a dungeon crawl.
#
# `mission_type_templates.combat_posture` already encodes the design intent, so
# the grader reads it rather than inventing a taxonomy.
# ---------------------------------------------------------------------------

def test_posture_drives_statblock_severity():
    from src.module_quality_trainer import _STATBLOCK_SEVERITY

    assert _STATBLOCK_SEVERITY["EXPECTED"] == "CRITICAL"
    # Combat is what happens when these FAIL -- shipping encounters is not the job.
    assert _STATBLOCK_SEVERITY["CONSEQUENCE"] is None
    assert _STATBLOCK_SEVERITY["PERMITTED"] == "LOW"


def test_investigation_not_failed_for_missing_stat_blocks():
    text = ("Case Frame. Core Clue Web. Suspect Board. Witness Timeline. "
            "DC 15 Investigation. On a failure the trail goes cold. "
            "Read Aloud to Players: the shaft breathes cold air.")
    struct = mqt._structural_check(text, mission_type="investigation")
    joined = " ".join(struct["failures"])
    assert "enemies cannot be run in combat" not in joined
    assert struct["combat_posture"] == "CONSEQUENCE"


def test_combat_type_still_requires_stat_blocks():
    text = "1 - The Gate. Read Aloud to Players: horns. DC 15 Athletics. On a failure they fall."
    struct = mqt._structural_check(text, mission_type="battle")
    joined = " ".join(struct["failures"])
    assert "CRITICAL: No stat blocks" in joined, "a battle module must still need stat blocks"


def test_investigation_accepts_a_clue_web_instead_of_numbered_areas():
    """Location-driven play is not how these run."""
    text = ("Case Frame. Core Clue Web. Suspect Board. Witness Timeline - Elira Veyth. "
            "Read Aloud to Players: dust. DC 12 Insight. On a failure she clams up.")
    struct = mqt._structural_check(text, mission_type="investigation")
    joined = " ".join(struct["failures"])
    assert "no navigable spine" not in joined
    assert "locations are not scannable" not in joined


def test_investigation_with_no_spine_at_all_still_fails():
    """The relaxation is not a free pass -- SOME structure has to exist."""
    text = "Some prose about a mine. DC 12 Insight. Read Aloud to Players: dust."
    struct = mqt._structural_check(text, mission_type="investigation")
    assert any("no navigable spine" in f for f in struct["failures"])


# ---------------------------------------------------------------------------
# Component-library check (type-independent)
# ---------------------------------------------------------------------------

def test_component_check_records_hand_rolled_styling():
    """A module built 2026-08-15 carried ZERO renderer classes across all eight
    files and 778 inline style attributes.

    Recorded, but NOT a defect -- see test_component_check_is_informational.
    It explains why class-based markers count zero, so the next reader does not
    mistake a different rendering strategy for missing content.
    """
    html = "<div " + 'style="color:red" ' * 60 + ">text</div>"
    comp = mqt._component_check(html)
    assert comp["component_total"] == 0
    assert comp["inline_styles"] >= 50
    assert any("Styling is inline" in f for f in comp["failures"])


def test_component_check_passes_a_module_that_uses_the_library():
    html = ('<div class="scene-section"><div class="read-aloud">x</div>'
            '<div class="gm-note">y</div><div class="stat-block">z</div>'
            '<div class="transition">w</div></div>')
    comp = mqt._component_check(html)
    assert comp["component_total"] >= 5
    assert comp["failures"] == []


def test_component_check_ignores_css_selectors():
    """The markers must count as USED, not merely defined in a stylesheet."""
    html = "<style>.read-aloud{} .gm-note{} .stat-block{}</style><div>plain</div>"
    comp = mqt._component_check(html)
    assert comp["component_total"] == 0, "CSS selectors counted as usage"


# ---------------------------------------------------------------------------
# Grade what the pipelines actually emit
#
# Decision (2026-08-15): adapt the GRADER to the pipelines, not the pipelines to
# the grader. Two consequences.
#
# 1. These pipelines emit a BOX SET -- module/dm_guide/session/npcs/players_guide
#    /chart_pack/maps. Grading module.html alone judged 37k of 69k characters and
#    then reported the other 46% as missing content.
# 2. They use their own vocabulary. "Scene Secrets" and "Truth Layer" are GM
#    notes. "Witness Timeline" and "NPC Knowledge" are NPC truth. "Core Clue Web"
#    and "Evidence Board" are the clue structure. The rubric now recognises them.
# ---------------------------------------------------------------------------

def test_loader_reads_the_whole_box_set():
    import inspect

    src = inspect.getsource(mqt._load_latest_real_module)
    for doc in ("dm_guide.html", "session.html", "npcs.html"):
        assert doc in src, f"grader still ignores {doc}"


def test_gm_guidance_recognises_pipeline_vocabulary():
    text = "Scene Secrets. Truth Layer. Accusation Standard. Long-Rest Revelation."
    struct = mqt._structural_check(text, mission_type="investigation")
    assert struct["gm_notes"] >= 4, "Scene Secrets / Truth Layer are GM notes"
    assert not any("No GM NOTE boxes" in f for f in struct["failures"])


def test_npc_truth_recognises_witness_timelines():
    text = ("Witness Timeline - Elara Veyne. Witness Timeline - Elira Veyth. "
            "NPC Knowledge Reference. Suspect Board.")
    struct = mqt._structural_check(text, mission_type="investigation")
    assert struct["npc_truth_elements"] >= 4


def test_clue_structure_recognises_the_clue_web():
    text = "Core Clue Web. Evidence Board. Leads. Layers To Investigate."
    struct = mqt._structural_check(text, mission_type="investigation")
    assert struct["clue_indicators"] >= 4
    assert not any("three-clue rule requires" in f for f in struct["failures"])


def test_transitions_recognise_timelines_and_followups():
    text = "Multi-Day Timeline. Witness Timeline. Butterfly Effects. Follow-up recon."
    struct = mqt._structural_check(text, mission_type="investigation")
    assert struct["transitions"] >= 3


def test_component_check_is_informational_not_a_failure():
    """Inline styling is a deliberate pipeline choice. The grader records it so
    the next reader knows why class-based markers count zero, but it is not a
    defect -- structure is graded from the text."""
    html = "<div " + 'style="color:red" ' * 60 + ">text</div>"
    comp = mqt._component_check(html)
    assert comp["failures"], "the observation should still be recorded"
    assert all(f.startswith("INFO") for f in comp["failures"])
    assert not any("CRITICAL" in f for f in comp["failures"])


# ---------------------------------------------------------------------------
# The LLM half had the SAME two blind spots the structural half had
#
# Found 2026-08-17, the first night the critique actually ran after the busy-flag
# self-deadlock was fixed. It scored a CONSEQUENCE-posture investigation 0/10 for
# NUMBERED_AREAS and 0/10 for INLINE_STAT_BLOCKS -- for correctly shipping
# neither -- and judged all ten criteria on test_content[:4000], 5.9% of a
# 67,964-character box set.
# ---------------------------------------------------------------------------

import pytest


@pytest.fixture(autouse=True)
def mission_type_catalog(monkeypatch):
    """Grade against a small campaign catalog without querying a real database."""
    from src import db_api

    def lookup(sql, params=()):
        assert "FROM mission_type_templates" in sql
        postures = {"investigation": "CONSEQUENCE", "battle": "EXPECTED"}
        value = postures.get(params[0])
        return [{"combat_posture": value}] if value else []

    monkeypatch.setattr(db_api, "raw_query", lookup)


def _capture_prompt(monkeypatch, posture):
    """Run the critique with a stub model and hand back the prompt it built."""
    seen = {}

    async def fake_ask(prompt, system="", timeout=300, reply_tokens=900, **kw):
        seen["prompt"] = prompt
        seen["system"] = system
        seen["reply_tokens"] = reply_tokens
        return (
            "READ_ALOUD_FORMAT: [3/10] - thin\n"
            "NUMBERED_AREAS: [8/10] - clue web present\n"
            "CONVERSATION_BRANCHES: [4/10] - partial\n"
            "INLINE_STAT_BLOCKS: [10/10] - none needed\n"
            "GM_NOTES: [5/10] - present\n"
            "THREE_CLUE_RULE: [4/10] - stacked\n"
            "FAILURE_CONSEQUENCES: [3/10] - missing\n"
            "NPC_TRUTH_SHEETS: [2/10] - implied only\n"
            "TRANSITIONS: [5/10] - ok\n"
            "PLAYABILITY: [5/10] - runnable\n"
            "OVERALL_SCORE: [5/10]\n"
        )

    monkeypatch.setattr(mqt, "_ask_ollama", fake_ask)
    monkeypatch.setattr(mqt, "_combat_posture", lambda mt: posture)
    return seen


@pytest.mark.asyncio
async def test_consequence_rubric_does_not_demand_numbered_areas(monkeypatch):
    seen = _capture_prompt(monkeypatch, "CONSEQUENCE")
    await mqt._compare_to_reference("module text", "reference", mission_type="investigation")
    prompt = seen["prompt"]

    assert "COMBAT POSTURE: CONSEQUENCE" in prompt
    assert "do NOT penalise missing" in prompt
    assert "clue web" in prompt.lower()
    # The dungeon-crawl standard must be gone, not merely softened.
    assert 'only "N - Name" is correct' not in prompt
    assert "automatic 0" not in prompt


@pytest.mark.asyncio
async def test_combat_rubric_keeps_the_strict_standard(monkeypatch):
    seen = _capture_prompt(monkeypatch, "EXPECTED")
    await mqt._compare_to_reference("module text", "reference", mission_type="battle")
    prompt = seen["prompt"]

    assert 'only "N - Name" is correct' in prompt
    assert "automatic 0" in prompt
    assert "do NOT penalise missing" not in prompt


@pytest.mark.asyncio
async def test_criterion_names_are_stable_across_postures(monkeypatch):
    """The parser keys on these and the journal compares them run to run."""
    names = ["READ_ALOUD_FORMAT:", "NUMBERED_AREAS:", "CONVERSATION_BRANCHES:",
             "INLINE_STAT_BLOCKS:", "GM_NOTES:", "THREE_CLUE_RULE:",
             "FAILURE_CONSEQUENCES:", "NPC_TRUTH_SHEETS:", "TRANSITIONS:",
             "PLAYABILITY:", "OVERALL_SCORE:"]
    for posture in ("CONSEQUENCE", "EXPECTED"):
        seen = _capture_prompt(monkeypatch, posture)
        await mqt._compare_to_reference("m", "r", mission_type="x")
        for n in names:
            assert n in seen["prompt"], f"{n} missing under {posture}"


@pytest.mark.asyncio
async def test_whole_module_is_graded_not_the_first_4000_chars(monkeypatch):
    """A 68k box set was judged on its opening 4,000 characters."""
    seen = _capture_prompt(monkeypatch, "CONSEQUENCE")
    module = "A" * 30_000 + "UNIQUE_TAIL_MARKER" + "B" * 30_000
    await mqt._compare_to_reference(module, "reference", mission_type="investigation")

    assert "UNIQUE_TAIL_MARKER" in seen["prompt"], "content past 4k never reached the model"
    assert "complete module" in seen["prompt"]


@pytest.mark.asyncio
async def test_an_oversized_module_is_announced_not_silently_cut(monkeypatch):
    """Silent truncation makes the model report present sections as absent."""
    seen = _capture_prompt(monkeypatch, "EXPECTED")
    module = "Z" * 400_000
    await mqt._compare_to_reference(module, "reference", mission_type="battle")

    assert "EXCERPT ONLY" in seen["prompt"]
    assert "omitted" in seen["prompt"]
    assert "Judge only what you can see" in seen["prompt"]


@pytest.mark.asyncio
async def test_a_budgeted_prompt_still_fits_the_context_cap(monkeypatch):
    """The budget and _fit_ctx must not drift apart -- that is how the reply
    gets truncated and the gaps are lost."""
    seen = _capture_prompt(monkeypatch, "EXPECTED")
    await mqt._compare_to_reference("Q" * 500_000, "R" * 3000, mission_type="battle")

    # _ask_ollama sizes on system + prompt, so measure the same thing it does.
    sized = seen["system"] + seen["prompt"]
    ctx = mqt._fit_ctx(sized, seen["reply_tokens"])
    assert ctx <= mqt._CTX_CAP
    needed = len(sized) // 4 + seen["reply_tokens"] + mqt._CTX_HEADROOM
    assert needed <= mqt._CTX_CAP, (
        f"prompt outgrew the window it will be given: {needed} > {mqt._CTX_CAP}")


def test_truth_sheet_accepts_labelled_equivalents():
    """The standard is scannability, not one exact word."""
    text = ("Motivation: she wants the deed back. Knowledge: the vial was swapped. "
            "Secret: she signed the forged writ herself.")
    struct = mqt._structural_check(text, mission_type="investigation")
    assert struct["npc_wants"] >= 1
    assert struct["npc_knows"] >= 1
    assert struct["npc_hides"] >= 1
    assert not any("Missing NPC truth sheet" in f for f in struct["failures"])


def test_truth_sheet_rejects_prose_motivation():
    """Unlabelled prose is not a scannable truth sheet."""
    text = ("The sample clockmaker is mending a brass dial. "
            "Motivation She wants to finish the repair before noon.")
    struct = mqt._structural_check(text, mission_type="investigation")
    assert struct["npc_wants"] == 0
    assert any("Missing NPC truth sheet" in f for f in struct["failures"])


@pytest.mark.asyncio
async def test_llm_criterion_matches_the_structural_standard(monkeypatch):
    """The two halves disagreed: structural found Wants:0/Hides:0, the LLM gave
    6/10 by reading prose motivation as a truth sheet and inflating the overall."""
    seen = _capture_prompt(monkeypatch, "CONSEQUENCE")
    await mqt._compare_to_reference("m", "r", mission_type="investigation")
    prompt = seen["prompt"]

    assert "LABELLED" in prompt
    assert "does NOT count" in prompt
    assert "score 2 max" in prompt, "a generous score is still available with no labels"
