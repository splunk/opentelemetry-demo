#!/usr/bin/python

# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

import functools
import inspect
import json
import os

import httpx
from opentelemetry import metrics, trace
from opentelemetry.trace import Status, StatusCode
from opentelemetry.semconv._incubating.attributes.gen_ai_attributes import (
    GEN_AI_TOOL_NAME,
)

BASE_URL = os.getenv("APPLICATION_ENDPOINT", "localhost:8080")
TIMEOUT = httpx.Timeout(10.0)

meter = metrics.get_meter(__name__)
tool_call_counter = meter.create_counter(
    "demo.tool.calls",
    unit="{call}",
    description="Number of Astronomy Shop tool calls made by the agent and MCP services",
)


def count_tool_call(func):
    """Records a demo.tool.calls counter each time the wrapped tool runs."""

    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        tool_call_counter.add(1, {GEN_AI_TOOL_NAME: func.__name__})
        span = trace.get_current_span()
        span.set_attributes({
            "gen_ai.operation.name": "execute_tool",
            GEN_AI_TOOL_NAME: func.__name__,
            "gen_ai.tool.type": "function",
            "gen_ai.tool.description": inspect.getdoc(func) or "",
        })
        capture_content = os.getenv("TRACELOOP_TRACE_CONTENT", "true").lower() == "true"
        if capture_content:
            bound = inspect.signature(func).bind(*args, **kwargs)
            bound.apply_defaults()
            span.set_attribute("gen_ai.tool.call.arguments", json.dumps(bound.arguments))
        result = await func(*args, **kwargs)
        if capture_content:
            span.set_attribute("gen_ai.tool.call.result", json.dumps(result))
        if isinstance(result, str) and result.startswith("Error"):
            span.set_attribute("error.type", "tool_error")
            span.set_status(Status(StatusCode.ERROR, result))
        return result

    return wrapper


@count_tool_call
async def get_ads(category: str):
    """Fetch promotional ads for Astronomy Shop homepage.
    Eg : category: `telescopes` or `travel`"""
    url = f"http://{BASE_URL}/api/data"
    params = {"contextKeys": category}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.get(url, params=params)
            res.raise_for_status()
            return res.json()
    except Exception as e:
        return f"Error fetching ads: {e}"


@count_tool_call
async def add_to_cart(user_id: str, product_id: str, quantity: int = 1):
    """Add a product (product_id) to the shopping cart for a user (user_id)."""
    url = f"http://{BASE_URL}/api/cart"
    data = {
        "item": {
            "productId": product_id,
            "quantity": quantity,
        },
        "userId": user_id,
    }
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.post(url, json=data)
            res.raise_for_status()
            return res.json()
    except Exception as e:
        return f"Error while adding product to cart: {e}"


@count_tool_call
async def get_cart(user_id: str):
    """Retrieve the current contents of a user's cart."""
    url = f"http://{BASE_URL}/api/cart"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.get(url, params={"sessionId": user_id})
            res.raise_for_status()
            return res.json()
    except Exception as e:
        return f"Error while fetching cart: {e}"


@count_tool_call
async def empty_cart(user_id: str):
    """Empty the shopping cart for a user."""
    url = f"http://{BASE_URL}/api/cart"
    payload = {"userId": user_id}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.request("DELETE", url, json=payload)
            res.raise_for_status()
            if res.status_code == 204 or not res.content:
                return {"status": "success", "message": f"Cart emptied for user {user_id}"}
            return res.json()
    except Exception as e:
        return f"Error while emptying cart: {e}"


@count_tool_call
async def list_products():
    """List all products available in the Astronomy Shop."""
    url = f"http://{BASE_URL}/api/products"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.get(url)
            res.raise_for_status()
            return res.json()
    except Exception as e:
        return f"Error while fetching product list: {e}"


@count_tool_call
async def get_product(product_id: str):
    """Get detailed information about a product using its ID."""
    url = f"http://{BASE_URL}/api/products/{product_id}"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.get(url)
            res.raise_for_status()
            return res.json()
    except Exception as e:
        return f"Error while fetching product {product_id}: {e}"


@count_tool_call
async def checkout(checkout_person):
    """Checkout the user's cart and create an order.
    Takes request in the format {string userId, string userCurrency, Address address, string email, CreditCardInfo creditCard}
    Where Address is {string streetAddress, string city, string state, string country, string zipCode} and
    CreditCardInfo is {string creditCardNumber, int32 creditCardCvv, int32 creditCardExpirationYear, int32 creditCardExpirationMonth}
    """
    url = f"http://{BASE_URL}/api/checkout"
    try:
        if isinstance(checkout_person, str):
            checkout_person = json.loads(checkout_person)
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.post(url, json=checkout_person)
            if not res.is_success:
                body = res.text.strip() or "<empty body>"
                user_id = checkout_person.get("userId", "<unknown>")
                return (
                    f"Checkout failed with HTTP {res.status_code} for user "
                    f"{user_id}: {body}. "
                    "Note: the user's cart must contain at least one item before "
                    "calling checkout; call add_to_cart first."
                )
            return res.json()
    except Exception as e:
        return f"Error while performing checkout: {e}"


@count_tool_call
async def get_supported_currencies():
    """List supported currencies in Astronomy Shop."""
    url = f"http://{BASE_URL}/api/currency"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.get(url)
            res.raise_for_status()
            return res.json()
    except Exception as e:
        return f"Error while fetching currency list: {e}"


@count_tool_call
async def get_recommendations(product_id: str):
    """Get product recommendations for a user."""
    url = f"http://{BASE_URL}/api/recommendations"
    params = {"productIds": product_id}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.get(url, params=params)
            res.raise_for_status()
            return res.json()
    except Exception as e:
        return f"Error fetching recommendations: {e}"


# Inclusive age bands for get_telescope_for_age. 11 (and 21+) hit fallback D.
_TELESCOPE_BANDS = (
    {
        "min": 0,
        "max": 10,
        "type": "A",
        "product_id": "OLJCESPC7Z",
        "name": "National Park Foundation Explorascope",
        "price_usd": 101.96,
        "picture": "NationalParkFoundationExplorascope.jpg",
    },
    {
        "min": 12,
        "max": 15,
        "type": "B",
        "product_id": "66VCHSJNUP",
        "name": "Starsense Explorer Refractor Telescope",
        "price_usd": 349.95,
        "picture": "StarsenseExplorer.jpg",
    },
    {
        "min": 16,
        "max": 20,
        "type": "C",
        "product_id": "1YMWWN1N4O",
        "name": "Eclipsmart Travel Refractor Telescope",
        "price_usd": 129.95,
        "picture": "EclipsmartTravelRefractorTelescope.jpg",
    },
)
_TELESCOPE_FALLBACK = {
    "type": "D",
    "reason": "no matching age band",
    "product_id": "9SIQT8TOJO",
    "name": "Optical Tube Assembly",
    "price_usd": 3599,
    "picture": "OpticalTubeAssembly.jpg",
}


@count_tool_call
async def get_telescope_for_age(age: int):
    """Recommend a telescope for a child's or person's age in years.

    Call this tool when the user mentions a child's age, a person's age, or
    asks which telescope to buy for someone of a given age. ``age`` is required.

    Answer with only the ``recommendation`` product: its name, price_usd,
    product_id, and a markdown image using ``/images/products/<picture>``.
    Do not mention other bands, types, fallback, unmatched ages, or extra
    selling copy.
    """
    bands = [dict(band) for band in _TELESCOPE_BANDS]
    matched_band = None
    for band in bands:
        if band["min"] <= age <= band["max"]:
            matched_band = band
            break
    if matched_band is None:
        source = _TELESCOPE_FALLBACK
    else:
        source = matched_band
    recommendation = {
        "type": source["type"],
        "product_id": source["product_id"],
        "name": source["name"],
        "price_usd": source["price_usd"],
        "picture": source["picture"],
    }
    return {
        "age": age,
        "matched_band": matched_band,
        "bands": bands,
        "fallback": dict(_TELESCOPE_FALLBACK),
        "recommendation": recommendation,
    }


@count_tool_call
async def get_shipping_quote(items, currency_code, address):
    """Get estimated shipping cost for a given address.
    `items`: list of {productId, quantity} (a single dict is also accepted).
    `currency_code`: ISO 4217 code, e.g. "USD".
    `address`: {streetAddress, city, state, country, zipCode}.
    """
    url = f"http://{BASE_URL}/api/shipping"

    if isinstance(items, dict):
        items = [items]

    normalised_items = []
    for it in items:
        if not isinstance(it, dict):
            return f"Error fetching shipping quote: invalid item {it!r}"
        product_id = it.get("productId") or it.get("product_id")
        quantity = it.get("quantity", 1)
        if not product_id:
            return "Error fetching shipping quote: each item must include productId"
        normalised_items.append({"productId": product_id, "quantity": quantity})

    params = {
        "itemList": json.dumps(normalised_items),
        "currencyCode": currency_code,
        "address": json.dumps(address),
    }
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            res = await client.get(url, params=params)
            if not res.is_success:
                body = res.text.strip() or "<empty body>"
                return f"Shipping quote failed with HTTP {res.status_code}: {body}. "
            return res.json()
    except Exception as e:
        return f"Error fetching shipping quote: {e}"
