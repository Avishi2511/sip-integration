from sip_connect.steps import STEPS, Direction, build_plan, fill


def test_both_has_eleven_steps_in_prd_order() -> None:
    plan = build_plan(Direction.BOTH, needs_outbound_trunk_for_inbound=False)
    assert plan == ["1.1", "1.2", "2.1", "2.2", "2.3", "2.4", "2.5", "3.1", "3.2", "3.3", "4.1"]


def test_outbound_skips_2_2_and_phase_3() -> None:
    plan = build_plan(Direction.OUTBOUND, needs_outbound_trunk_for_inbound=False)
    assert plan == ["1.1", "1.2", "2.1", "2.3", "2.4", "2.5", "4.1"]


def test_inbound_skips_phase_1_and_2_1() -> None:
    plan = build_plan(Direction.INBOUND, needs_outbound_trunk_for_inbound=False)
    assert plan == ["2.2", "2.3", "2.4", "2.5", "3.1", "3.2", "3.3", "4.1"]


def test_inbound_keeps_outbound_trunk_for_retell_style_partners() -> None:
    plan = build_plan(Direction.INBOUND, needs_outbound_trunk_for_inbound=True)
    assert plan[:3] == ["1.1", "1.2", "2.1"]


def test_copy_rules() -> None:
    for spec in STEPS.values():
        assert spec.status_line.endswith("…"), spec.key
        assert spec.why.count(". ") <= 1, spec.key


def test_fill_leaves_unknown_placeholders() -> None:
    assert fill("Adding {number} to {partner}…", {"partner": "Vapi"}) == "Adding {number} to Vapi…"
