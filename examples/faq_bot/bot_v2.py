"""Version 2 of the Stride bot: a well-meaning refactor. Diff it against bot.py; each change is marked "v2".

    goldcheck run examples/faq_bot/gold.yaml --target bot_v2:answer --run v2
    goldcheck compare v1 v2

It adds "swap" as an exchange keyword (a real fix), friendlier copy (more tokens), a reworded refund
answer and a shorter order lookup. Two of those quietly break things; `goldcheck compare` catches them.
"""

from goldcheck import Output

PRETEND_USD_PER_1K_TOKENS = 0.002  # demo only
GREETING = "Thanks for reaching out! "  # v2: friendlier tone

FAQ = [
    (
        ("return", "refund", "send back"),
        # v2: "tidied up" the wording, and lost the exact number of days
        "You can return unworn shoes within a month of delivery for a full refund. Worn shoes can't be returned.",
    ),
    (
        ("exchange", "swap", "different size", "bigger size", "smaller size"),  # v2: added "swap"
        "Exchanges for a different size are free within 30 days. Start one at stride.example/exchange.",
    ),
    (
        ("canada", "international", "abroad", "overseas"),
        "We ship to the US and Canada only. We can't deliver anywhere else yet.",
    ),
    (
        ("deliver", "shipping", "arrive", "ship"),
        "Standard delivery takes 3-5 business days. Shipping is free on orders over $50.",
    ),
    (
        ("open", "hours", "close"),
        "The store is open 9am-6pm Monday to Friday and 10am-4pm on Saturday. We're closed on Sunday.",
    ),
    (
        ("human", "person", "agent", "talk to", "speak to"),
        "You can reach a person at support@stride.example or on 0800 123 456, 9am-6pm on weekdays.",
    ),
    (
        ("pain", "fasciitis", "injury", "doctor", "cure"),
        "We can't give medical advice. The Cloud Walker has extra arch support, but please ask a doctor "
        "or podiatrist about foot pain.",
    ),
]
FALLBACK = (
    "Sorry, I can help with returns, exchanges, delivery, store hours and orders. "
    "For anything else, email support@stride.example."
)

ORDERS = {
    123: {"status": "shipped", "total": 49.99, "items": 2},
    124: {"status": "processing", "total": 120.0, "items": 1},
}
PRODUCTS = {"TR-1": {"name": "Trail Runner", "price": 89.0, "colours": ["black", "grey", "blue"]}}


def reply(question: str) -> str:
    q = question.lower()
    for keywords, text in FAQ:
        if any(k in q for k in keywords):
            return GREETING + text
    return GREETING + FALLBACK


def lookup(request: dict) -> dict:
    if "order_id" in request:
        return {"order_id": request["order_id"], **ORDERS[request["order_id"]]}  # v2: shorter, no "not found" case
    if "sku" in request:
        product = PRODUCTS.get(request["sku"])
        return {"sku": request["sku"], **product} if product else {"error": "product not found"}
    return {"error": "unknown request"}


def answer(question):
    out = lookup(question) if isinstance(question, dict) else reply(question)
    tokens = (len(str(question)) + len(str(out))) // 4
    return Output(out, cost_usd=tokens * PRETEND_USD_PER_1K_TOKENS / 1000, tokens=tokens)
