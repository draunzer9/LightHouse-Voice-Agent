from app.prompts import REALTIME_TOOLS, build_system_prompt


def test_system_prompt_contains_required_script_and_guardrails():
    prompt = build_system_prompt(agent_name="Alex", hotel_name="Grand Horizon Hotel")

    assert "Alex" in prompt
    assert "Grand Horizon Hotel" in prompt
    assert "Revenue Manager or the person responsible for room pricing" in prompt
    assert "20-minute online demonstration" in prompt
    assert "Never guarantee a particular increase in occupancy, visibility, or revenue" in prompt
    assert "Never invent prices or promise discounts" in prompt
    assert "check_calendar_availability" in prompt
    assert "lookup_product_faq" in prompt
    assert "English or Hindi" in prompt


def test_realtime_tools_schema_completeness():
    tool_names = {tool["name"] for tool in REALTIME_TOOLS}
    assert tool_names == {
        "check_calendar_availability",
        "book_demo",
        "record_callback",
        "record_call_outcome",
        "lookup_product_faq",
        "end_call",
    }

    book_demo = next(t for t in REALTIME_TOOLS if t["name"] == "book_demo")
    required_fields = set(book_demo["parameters"]["required"])
    assert required_fields == {
        "name",
        "designation",
        "hotel_name",
        "business_email",
        "meeting_date",
        "meeting_time",
    }
