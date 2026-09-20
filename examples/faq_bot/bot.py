"""A tiny support bot for a made-up shoe shop, Stride. No LLM and no API key: it matches keywords.

It stands in for your real app so the example runs anywhere, including CI:

    goldcheck run examples/faq_bot/gold.yaml --run v1

Text questions get a text answer; structured requests ({"order_id": ...} or {"sku": ...}) get a dict,
the way a tool call would. It returns goldcheck.Output with a pretend token count and price so the
report's cost lines have something to show. A real app would pass on the usage its LLM API returns.
"""

from goldcheck import Output

PRETEND_USD_PER_1K_TOKENS = 0.002  # demo only

FAQ = [  # (keywords, answer). The first entry with a matching keyword wins.
    (
        ("return", "refund", "send back"),
        "You can return unworn shoes within 30 days of delivery for a full refund. Worn shoes can't be returned.",
    ),
    (
        ("exchange", "different size", "bigger size", "smaller size"),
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
            return text
    return FALLBACK


def lookup(request: dict) -> dict:
    if "order_id" in request:
        order = ORDERS.get(request["order_id"])
        return {"order_id": request["order_id"], **order} if order else {"error": "order not found"}
    if "sku" in request:
        product = PRODUCTS.get(request["sku"])
        return {"sku": request["sku"], **product} if product else {"error": "product not found"}
    return {"error": "unknown request"}


def answer(question):
    """The target goldcheck calls: one input in, one answer out."""
    out = lookup(question) if isinstance(question, dict) else reply(question)
    tokens = (len(str(question)) + len(str(out))) // 4  # pretend tokenizer: ~4 characters per token
    return Output(out, cost_usd=tokens * PRETEND_USD_PER_1K_TOKENS / 1000, tokens=tokens)
