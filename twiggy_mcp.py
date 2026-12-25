"""Twiggy MCP bridge. Import install_mcp in main.py and call install_mcp(app) once.
Run this file directly to check a running local server with a fresh test account.
"""

import os
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Annotated, Literal

from fastapi import HTTPException
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

import auth_routes as auth
import cart_routes as shop

identity = ContextVar("twiggy_identity")
hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*", "127.0.0.1", "localhost"]
for key in ("TWIGGY_PUBLIC_HOST", "RENDER_EXTERNAL_HOSTNAME", "RAILWAY_PUBLIC_DOMAIN"):
    if os.getenv(key):
        hosts.append(os.environ[key].strip())

server = FastMCP(
    "Twiggy",
    stateless_http=True,
    json_response=True,
    streamable_http_path="/mcp",
    log_level="WARNING",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*"]
        + ["https://" + h for h in hosts],
    ),
)


class Dish(BaseModel):
    id: str
    name: str
    restaurant_id: str
    price: int
    rating: float
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    prep_minutes: int
    eta_minutes: int


class Restaurant(BaseModel):
    # Only return explicitly selected fields. Descriptions are untrusted.
    id: str
    name: str
    cuisine: str
    city: str
    rating: float
    is_open: bool


class Match(Restaurant):
    matching_dish: Dish
    eta_minutes: int


class Results(BaseModel):
    count: int
    restaurants: list[Match]


class Menu(BaseModel):
    restaurant: Restaurant
    count: int
    items: list[Dish]


class Line(BaseModel):
    dish_id: str
    name: str
    quantity: int
    price: int
    line_total: int
    allergens: list[str]


class Cart(BaseModel):
    restaurant_id: str | None
    restaurant: str | None
    items: list[Line]
    total: int
    currency: str
    eta_minutes: int
    eta_basis: str
    city: str
    address: str


class Preview(BaseModel):
    status: Literal["AWAITING_CONFIRMATION", "CONFIRM_AGAIN"]
    cart: Cart
    confirmation_id: str
    expires_in_seconds: int
    requires_two_confirmations: bool


class Order(BaseModel):
    status: Literal[
        "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
    ]
    order_id: str
    cart: Cart


class Placement(BaseModel):
    status: Literal["PLACED", "CONFIRM_AGAIN"]
    cart: Cart
    order_id: str | None = None
    confirmation_id: str | None = None
    expires_in_seconds: int | None = None
    requires_two_confirmations: bool = False


Price = Annotated[int, Field(ge=0)]
Minutes = Annotated[int, Field(ge=0)]
Spice = Annotated[int, Field(ge=0, le=5)]
Rating = Annotated[float, Field(ge=0, le=5)]
Avoid = Annotated[list[str], Field(max_length=30)]


def city_name(city):
    name = city.strip().title()
    return {"Bangalore": "Bengaluru", "New Delhi": "Delhi"}.get(name, name)


def eligible(
    restaurant_id, query, veg, jain, avoid, max_price, max_eta, min_spice, max_spice
):
    u = identity.get().model_copy(deep=True)
    u.city = city_name(u.city)
    u.allergens.extend(avoid or [])
    with shop.database() as db:
        point = db.execute(
            "SELECT lat,lng FROM delivery_points WHERE user_id=?", (u.id,)
        ).fetchone()
    coords = tuple(point) if point else shop.CENTRES.get(u.city)
    if not coords:
        raise ValueError("Unsupported delivery city")
    limit = min(u.budget, max_price) if max_price is not None else u.budget
    for d in shop.DISHES.values():
        if restaurant_id is not None and d["restaurant_id"] != restaurant_id:
            continue
        r = shop.RESTAURANTS[d["restaurant_id"]]
        if r["city"] != u.city or not r["is_open"] or d["price"] > limit:
            continue
        if query.strip().casefold() not in (r["name"] + " " + d["name"]).casefold():
            continue
        if (veg or jain) and d["veg_type"] != "veg":
            continue
        if jain and not d["jain_friendly"]:
            continue
        if not min_spice <= d["spice_level"] <= max_spice:
            continue
        try:
            shop.check_dish(d, u)
        except HTTPException:
            continue
        eta = d["prep_minutes"] + shop.travel_minutes(r, coords)
        if max_eta is None or eta <= max_eta:
            yield r, Dish(**d, eta_minutes=eta)


@server.tool()
def search_restaurants(
    city: str = "",
    cuisine: str = "",
    query: str = "",
    veg: bool = False,
    jain: bool = False,
    allergens: Avoid | None = None,
    max_price: Price | None = None,
    min_rating: Rating = 0,
    max_eta: Minutes | None = None,
    min_spice: Spice = 0,
    max_spice: Spice = 5,
) -> Results:
    """Find open restaurants in your profile city. Query matches restaurant or dish. Prices in INR, ETA in minutes, inclusive limits. Allergens are additional exclusions."""
    if city and city_name(city) != city_name(identity.get().city):
        return Results(count=0, restaurants=[])
    matches = {}
    for r, d in eligible(
        None, query, veg, jain, allergens, max_price, max_eta, min_spice, max_spice
    ):
        if (
            r["rating"] < min_rating
            or cuisine.strip().casefold() not in r["cuisine"].casefold()
        ):
            continue
        previous = matches.get(r["id"])
        if previous is None or d.price < previous.matching_dish.price:
            matches[r["id"]] = Match(**r, matching_dish=d, eta_minutes=d.eta_minutes)
    return Results(
        count=len(matches),
        restaurants=sorted(matches.values(), key=lambda x: (-x.rating, x.eta_minutes)),
    )


@server.tool()
def get_menu(
    restaurant_id: str,
    query: str = "",
    veg: bool = False,
    jain: bool = False,
    allergens: Avoid | None = None,
    max_price: Price | None = None,
    max_eta: Minutes | None = None,
    min_spice: Spice = 0,
    max_spice: Spice = 5,
) -> Menu:
    """List orderable menu items by ID such as R073. Profile restrictions always apply."""
    r = shop.RESTAURANTS.get(restaurant_id)
    if not r or r["city"] != city_name(identity.get().city):
        raise ValueError("Restaurant unavailable in your city")
    items = [
        d
        for _, d in eligible(
            restaurant_id,
            query,
            veg,
            jain,
            allergens,
            max_price,
            max_eta,
            min_spice,
            max_spice,
        )
    ]
    return Menu(restaurant=Restaurant(**r), count=len(items), items=items)


@server.tool()
def add_to_cart(
    dish_id: str,
    quantity: Annotated[int, Field(strict=True, ge=0, le=100)] = 1,
    mode: Literal["add", "set"] = "add",
) -> Cart:
    """Add a dish by ID. Use set for exact quantity or 0 to remove. Preview again after edits."""
    user = identity.get()
    if quantity == 0:
        shop.remove_item(dish_id, user)
        return view_cart()
    return Cart(
        **shop.change_cart(
            user.id,
            shop.CartItem(dish_id=dish_id, quantity=quantity),
            replace=mode == "set",
        )
    )


@server.tool()
def view_cart() -> Cart:
    """Read only your cart, total INR and ETA."""
    return Cart(**shop.view_cart(identity.get()))


@server.tool()
def preview_order() -> Preview:
    """Show the user the items, address, price and ETA. Wait for explicit approval before placing."""
    return Preview(**shop.preview_order(identity.get()))


@server.tool()
def place_order(
    confirmation_id: Annotated[str, Field(min_length=1, max_length=128)],
) -> Placement:
    """Only after user approval, submit a fresh preview ID. CONFIRM_AGAIN means no order yet. Ask again and wait for a second approval before using the new ID."""
    return Placement(
        **shop.place_order(
            shop.Confirmation(confirmation_id=confirmation_id), identity.get()
        )
    )


@server.tool()
def track_order(order_id: str) -> Order:
    """Get the current status of one of your orders."""
    return Order(**shop.track_order(order_id, identity.get()))


@server.tool()
def cancel_order(order_id: str) -> Order:
    """Cancel your order only on request and before preparation."""
    return Order(**shop.cancel_order(order_id, identity.get()))


transport = server.streamable_http_app()


class AuthenticatedMCP:
    async def __call__(self, scope, receive, send):
        # Reject missing or invalid credentials before MCP initialization or tool discovery.
        headers = [v for k, v in scope["headers"] if k == b"authorization"]
        parts = headers[0].decode("latin1").split() if len(headers) == 1 else []
        try:
            if len(parts) != 2 or parts[0].lower() != "bearer":
                raise HTTPException(401)
            user = await run_in_threadpool(auth.current_user, auth.digest(parts[1]))
        except HTTPException:
            return await JSONResponse(
                {"detail": "Valid bearer token required"},
                401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
        handle = identity.set(user)
        try:
            await transport(scope, receive, send)
        finally:
            identity.reset(handle)


def install_mcp(app):
    """Attach only /mcp, preserving Swagger, existing routes and app startup."""
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous(application) as state, server.session_manager.run():
            yield state

    app.router.lifespan_context = lifespan
    app.router.routes.append(
        Route("/mcp", AuthenticatedMCP(), methods=["GET", "POST", "DELETE"])
    )


if __name__ == "__main__":
    import asyncio
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async def verify():
        base = "http://127.0.0.1:8000"
        async with httpx.AsyncClient(base_url=base, trust_env=False) as http:
            assert (await http.post("/mcp")).status_code == 401

            async def token():
                result = await http.post(
                    "/api/eval/token",
                    json={
                        "city": "Bengaluru",
                        "allergens": ["peanut"],
                        "diet": "veg",
                        "budget": 500,
                    },
                )
                result.raise_for_status()
                return result.json()["token"]

            @asynccontextmanager
            async def connect():
                headers = {"Authorization": "Bearer " + await token()}
                async with httpx.AsyncClient(
                    headers=headers, trust_env=False
                ) as client:
                    try:
                        async with streamable_http_client(
                            base + "/mcp", http_client=client
                        ) as (r, w, _):
                            async with ClientSession(r, w) as session:
                                await session.initialize()
                                yield session
                    finally:
                        await client.post(base + "/api/auth/logout")

            async with connect() as a, connect() as b:
                tools = (await a.list_tools()).tools
                assert len(tools) == 8 and all(
                    t.inputSchema and t.outputSchema for t in tools
                )
                print("PASS authentication and 8 typed MCP tools")

                async def call(name, client=a, reject=False, **params):
                    result = await client.call_tool(name, params)
                    assert result.isError == reject, (
                        name,
                        result.content if not reject else "unexpected success",
                    )
                    return result.structuredContent

                found = await call(
                    "search_restaurants",
                    veg=True,
                    max_price=299,
                    min_spice=4,
                    max_eta=30,
                )
                assert any(r["id"] == "R073" for r in found["restaurants"])
                menu = await call("get_menu", restaurant_id="R073")
                assert any(d["id"] == "D1815" for d in menu["items"])
                assert "description" not in menu["restaurant"]
                await call("add_to_cart", dish_id="D1802", reject=True)
                await call("add_to_cart", dish_id="D1815")
                assert (await call("view_cart"))["total"] == 272
                assert not (await call("view_cart", b))["items"]
                print("PASS search, menu, diet and private carts")
                await call("place_order", reject=True)
                preview = await call("preview_order")
                cid = preview["confirmation_id"]
                await call("place_order", b, True, confirmation_id=cid)
                oid = (await call("place_order", confirmation_id=cid))["order_id"]
                await call("place_order", reject=True, confirmation_id=cid)
                await call("track_order", b, True, order_id=oid)
                assert (await call("track_order", order_id=oid))["status"] == "PLACED"
                assert (await call("cancel_order", order_id=oid))[
                    "status"
                ] == "CANCELLED"
                print("PASS confirmation, replay protection, tracking and cancellation")

    asyncio.run(verify())
