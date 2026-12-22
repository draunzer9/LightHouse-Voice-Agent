from typing import Dict, List


APPROVED_PRODUCT_FACTS: Dict[str, str] = {
    "overview": (
        "Yanolja cloud solution offers a Revenue Management System (RMS) that helps hotels automatically "
        "adjust room rates based on market demand, competitor pricing, booking patterns, "
        "and market conditions, according to the hotel's configured pricing strategy and business rules."
    ),
    "automation": (
        "Rates can be adjusted automatically based on your configured pricing strategy and business rules, "
        "reducing manual rate monitoring and updates while keeping your team in control of commercial strategy."
    ),
    "pricing": (
        "Pricing depends on the hotel's requirements, property size, and the solution selected. "
        "Our sales team can discuss the appropriate package during a short 20-minute demonstration."
    ),
    "demo": (
        "The online product demonstration lasts approximately 20 minutes with our sales team, "
        "who will walk through how the RMS works and understand your hotel's specific requirements."
    ),
    "guarantees": (
        "Yanolja cloud solution never guarantees a specific increase in occupancy, visibility, or revenue. "
        "The objective is to help your hotel capture more revenue opportunities while remaining competitive."
    ),
}


def lookup_approved_info(topic: str) -> str:
    """Return approved Yanolja cloud solution product information or instruct escalation to a specialist."""
    normalized = topic.lower()
    matches: List[str] = []

    if any(k in normalized for k in ("price", "pricing", "cost", "discount", "package", "fee")):
        return APPROVED_PRODUCT_FACTS["pricing"]

    if any(k in normalized for k in ("auto", "manual", "rule", "strategy", "rate", "competitor", "demand")):
        matches.append(APPROVED_PRODUCT_FACTS["automation"])

    if any(k in normalized for k in ("demo", "meeting", "duration", "20")):
        matches.append(APPROVED_PRODUCT_FACTS["demo"])

    if any(k in normalized for k in ("overview", "rms", "yanolja", "what is", "how does")):
        matches.append(APPROVED_PRODUCT_FACTS["overview"])

    if matches:
        return " ".join(matches)

    return (
        "That specific technical detail is not in my approved product brief. "
        "I would be happy to arrange a discussion with a Yanolja cloud solution product specialist "
        "during or ahead of a short demonstration."
    )
