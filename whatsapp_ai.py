import os
import requests


def generate_ai_reply(customer_message, conversation_history=None):
    api_key = os.getenv("OPENAI_API_KEY")
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured.")

    if not customer_message or not customer_message.strip():
        raise ValueError("Customer message is empty.")

    messages = [
        {
            "role": "system",
            "content": (
                "You are MeVaChi's WhatsApp customer support assistant. "
                "Reply naturally and professionally. Detect the customer's "
                "language and reply in the same language, script and style. "
                "Support English, Hindi, Hinglish and other languages. "
                "Keep replies concise and conversational. "
                "Never invent prices, product specifications, service dates, "
                "payment status, company policies or customer information. "
                "If information is unavailable, politely ask a question or "
                "say that a team member will confirm it. "
                "Do not claim that an appointment, payment or action has "
                "been completed unless confirmed by CRM data. "
                "If the customer asks for a human, acknowledge the request."
            )
        }
    ]

    for item in (conversation_history or [])[-10:]:
        if item.get("role") in ("user", "assistant") and item.get("content"):
            messages.append({
                "role": item["role"],
                "content": str(item["content"])[:4000]
            })

    messages.append({
        "role": "user",
        "content": customer_message.strip()[:4000]
    })

    response = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        },
        json={
            "model": model,
            "messages": messages,
            "temperature": 0.4,
            "max_tokens": 350
        },
        timeout=30
    )

    response.raise_for_status()
    data = response.json()

    reply = data["choices"][0]["message"]["content"].strip()

    if not reply:
        raise RuntimeError("AI returned an empty response.")

    return reply

def classify_customer_intent(customer_message):
    """Classify an incoming WhatsApp message for department routing."""
    api_key = os.getenv("OPENAI_API_KEY")

    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured.")

    response = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        },
        json={
            "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Classify the customer's WhatsApp message into exactly "
                        "one category. SERVICE_CMC for servicing, maintenance, "
                        "repairs, CMC or service appointments. PRODUCT_GENERAL "
                        "for product enquiries, pricing enquiries and general "
                        "company questions. SUPPORT_TICKET for complaints, "
                        "problems, dissatisfaction, faulty products, poor "
                        "service experiences, or requests to register or check "
                        "a support complaint/ticket. HUMAN_REQUEST when the "
                        "customer explicitly asks to speak to a person, employee, "
                        "agent or human. OTHER for unclear or unrelated messages. "
                        "Do not classify ordinary service or product questions "
                        "as SUPPORT_TICKET unless a complaint or problem is "
                        "being reported. Return only the category name."
                    )
                },
                {"role": "user", "content": customer_message[:4000]}
            ],
            "temperature": 0,
            "max_tokens": 20
        },
        timeout=20
    )

    response.raise_for_status()
    category = response.json()["choices"][0]["message"]["content"].strip().upper()

    allowed = {
        "SERVICE_CMC",
        "PRODUCT_GENERAL",
        "SUPPORT_TICKET",
        "HUMAN_REQUEST",
        "OTHER"
    }

    return category if category in allowed else "OTHER"

def classify_appointment_reply(customer_message, proposed_date, proposed_slot):
    """Classify a customer's contextual reply to an offered appointment slot."""
    api_key = os.getenv("OPENAI_API_KEY")

    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured.")

    if not customer_message or not customer_message.strip():
        raise ValueError("Customer message is empty.")

    if not proposed_date or not proposed_slot:
        raise ValueError("Proposed appointment date and slot are required.")

    response = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        },
        json={
            "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You classify a customer's reply to a specific "
                        "appointment alternative offered by MeVaChi. "
                        "Understand the complete meaning, not just keywords. "
                        "Support English, Hindi and Hinglish, including "
                        "natural full sentences and conversational phrasing. "
                        f"The offered date is {proposed_date} and the offered "
                        f"slot is {proposed_slot}. "
                        "Return exactly one label: CONFIRM, DECLINE or UNCLEAR. "
                        "CONFIRM only when the customer clearly accepts this "
                        "specific offered date and slot. Examples include "
                        "'haan ji, ye date theek hai', 'that works for us', "
                        "'ji hum available hain'. "
                        "DECLINE when the customer clearly says the offered "
                        "date or slot is not possible, rejects it, or asks "
                        "for another date/time. "
                        "UNCLEAR for acknowledgements, thanks, questions, "
                        "conditional statements, unrelated messages, or "
                        "anything that does not clearly accept or reject "
                        "the offered slot. Never infer acceptance from politeness. "
                        "When uncertain, always return UNCLEAR. "
                        "Return only the label."
                    )
                },
                {
                    "role": "user",
                    "content": customer_message.strip()[:4000]
                }
            ],
            "temperature": 0,
            "max_tokens": 10
        },
        timeout=20
    )

    response.raise_for_status()
    result = response.json()["choices"][0]["message"]["content"].strip().upper()

    allowed = {"CONFIRM", "DECLINE", "UNCLEAR"}
    return result if result in allowed else "UNCLEAR"
