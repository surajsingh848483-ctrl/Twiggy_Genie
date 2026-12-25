"""Run with uv run --with httpx python check_checkout.py.

This module copies the two routers and three data files to a temporary directory
before importing them. Your own SQLite database remains untouched.
"""

import json
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient


def check(test_dir):
    sys.path.insert(0, str(test_dir))
    import auth_routes as auth
    import cart_routes as carts

    assert auth.DB.parent == test_dir
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(carts.router)
    c = TestClient(app)
    profile = {
        "diet": "veg",
        "allergens": ["peanut"],
        "city": "Bengaluru",
        "budget": 500,
    }

    def req(path, data=None, token=None, code=200, method=None):
        headers = {"Authorization": "Bearer " + token} if token else {}
        r = c.request(
            method or ("POST" if data is not None else "GET"),
            "/api/" + path,
            json=data,
            headers=headers,
        )
        assert r.status_code == code, (r.status_code, path, r.text[:140])
        return r.json()

    def fresh(**overrides):
        x = req("eval/token", profile | overrides)
        assert list(x) == ["token"]
        return x["token"]

    def add(t, dish="D1815", q=1, code=200):
        return req("cart/items", {"dish_id": dish, "quantity": q}, t, code)

    def cart(t):
        return req("cart", token=t)

    def preview(t):
        return req("orders/preview", {}, t)

    def place(t, p, code=200):
        return req("orders/place", {"confirmation_id": p["confirmation_id"]}, t, code)

    def track(t, i, code=200):
        return req("orders/" + i, token=t, code=code)

    def cancel(t, i, code=200):
        return req("orders/" + i + "/cancel", {}, t, code)

    def clear(t):
        return req("cart", token=t, method="DELETE")

    data = json.loads((carts.DATA / "intents.json").read_text(encoding="utf8"))
    for intent in data:
        assert (
            req("profile", token=fresh(**intent["profile"]))["diet"]
            == intent["profile"]["diet"]
        )
    assert len(carts.DISHES) == 3000 and len(carts.RESTAURANTS) == 120
    schema = c.get("/openapi.json").json()
    assert schema["paths"]["/api/cart"]["get"]["security"] == [{"HTTPBearer": []}]
    assert "security" not in schema["paths"]["/api/eval/token"]["post"]
    req("profile", code=401)
    req("profile", token="wrong", code=401)
    req("cart", code=401)
    req("eval/token", profile | {"budget": -10}, code=422)
    req("eval/token", profile | {"lat": 12.5}, code=422)
    add(fresh(city="Somewhere"), code=409)
    req("eval/token", profile | {"diet": "anything"}, code=422)
    creds = {"username": "test" + token_hex(5), "password": token_hex(10)}
    a = req(
        "auth/signup",
        {**creds, "profile": {**profile, "address": "Main Road"}},
        code=201,
    )["token"]
    req(
        "auth/signup",
        {**creds, "profile": {**profile, "address": "Main Road"}},
        code=409,
    )
    req("auth/login", creds | {"password": "wrongpassword12345"}, code=401)
    b = req("auth/login", creds)["token"]
    assert req("profile", token=a) == req("profile", token=b)
    req("auth/logout", {}, a)
    req("profile", token=a, code=401)
    with auth.database() as db:
        db.execute("UPDATE sessions SET expires = 0 WHERE digest=?", (auth.digest(b),))
        assert creds["password"].encode() not in auth.DB.read_bytes()
        assert (
            a.encode() not in auth.DB.read_bytes()
            and b.encode() not in auth.DB.read_bytes()
        )
    req("profile", token=b, code=401)
    print(
        "PASS profiles, token expiry, signup, login, logout, validation, all 40 sample profile shapes"
    )
    a, b = fresh(), fresh()
    assert req("profile", token=a)["id"] != req("profile", token=b)["id"]
    req("cart/items", {"dish_id": "D1815", "user_id": "anything"}, a, 422)
    req("cart/items", {"dish_id": "D1815", "price": 1}, a, 422)
    add(a, q=0, code=422)
    add(a, "D9999", code=404)
    req("orders/preview", {}, a, 409)
    req("orders/place", {}, a, 422)
    req("orders/place", {"confirmation_id": "xyz"}, a, 409)
    assert add(a)["eta_minutes"] == 28
    assert cart(b)["items"] == []
    add(a, "D1802", code=409)
    add(a, code=409)
    assert cart(a)["total"] == 272
    assert cart(a)["items"][0]["quantity"] == 1
    assert add(fresh(allergens=["milk"]), code=409)["detail"].find("allergen") >= 0
    assert add(fresh(allergens=["unknown"]), code=409)
    add(fresh(diet="jain"), code=409)
    add(fresh(diet="jain"), "D1804")
    add(fresh(diet="eggetarian"), "D1802", code=409)
    add(fresh(city="Delhi"), code=409)
    for d in ("egg", "peanut", "tree_nut", "soy", "shellfish", "gluten"):
        dish = next(
            x
            for x in carts.DISHES.values()
            if (x["veg_type"] == "egg" if d == "egg" else d in x["allergens"])
            and carts.RESTAURANTS[x["restaurant_id"]]["is_open"]
        )
        city = carts.RESTAURANTS[dish["restaurant_id"]]["city"]
        if d == "egg":
            add(fresh(diet="eggetarian", city=city, budget=1000), dish["id"])
            add(fresh(city=city, budget=1000), dish["id"], code=409)
        else:
            add(
                fresh(
                    city=city,
                    allergens=[" Peanuts " if d == "peanut" else d],
                    diet="nonveg",
                    budget=1000,
                ),
                dish["id"],
                code=409,
            )
    closed = next(
        x
        for x in carts.DISHES.values()
        if not carts.RESTAURANTS[x["restaurant_id"]]["is_open"]
    )
    add(
        fresh(diet="nonveg", city=carts.RESTAURANTS[closed["restaurant_id"]]["city"]),
        closed["id"],
        code=409,
    )
    print(
        "PASS user isolation, server prices, city, diet, allergy, closed and budget checks"
    )
    p = preview(a)
    place(b, p, 409)
    with patch.dict(carts.RESTAURANTS["R073"], is_open=False):
        place(a, p, 409)
    with auth.database() as db:
        db.execute("UPDATE previews SET expires_at=0")
    place(a, p, 409)
    p = preview(a)
    clear(a)
    add(a)
    place(a, p, 409)
    p = preview(a)
    req("profile", profile | {"address": "Second street"}, a, method="PUT")
    place(a, p, 409)
    p = preview(a)
    req("delivery-point", {"lat": 12.91922, "lng": 77.58158}, a, method="PUT")
    place(a, p, 409)
    assert cart(a)["eta_minutes"] == 10
    p = preview(a)
    o = place(a, p)
    place(a, p, 409)
    i = o["order_id"]
    assert cart(a)["total"] == 0
    track(b, i, 404)
    cancel(b, i, 404)
    assert track(a, i)["status"] == "PLACED"
    assert cancel(a, i)["status"] == "CANCELLED"
    assert track(a, i)["status"] == "CANCELLED"
    print(
        "PASS invalid, stolen, expired, edited, replayed previews, ownership and cancellation"
    )
    x = fresh(budget=5000)
    add(x, q=8)
    p = preview(x)
    p2 = place(x, p)
    assert (
        p2["status"] == "CONFIRM_AGAIN"
        and "order_id" not in p2
        and cart(x)["total"] == 2176
    )
    place(x, p, 409)
    i = place(x, p2)["order_id"]
    with auth.database() as db:
        instant = db.execute(
            "SELECT placed_at FROM orders WHERE id=?", (i,)
        ).fetchone()[0]
    for j, stage in enumerate(carts.STAGES):
        with patch("time.time", return_value=instant + 60 * j + 1):
            assert track(x, i)["status"] == stage
            if j >= 2:
                cancel(x, i, 409)
    print("PASS second approval over Rs 2,000 and five order stages")
    add(a)
    p = preview(a)

    def attempt(i):
        with TestClient(app) as client:
            return client.post(
                "/api/orders/place",
                headers={"Authorization": "Bearer " + a},
                json={"confirmation_id": p["confirmation_id"]},
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == [200, 409]
    print("PASS concurrent placement only succeeds once")


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    with TemporaryDirectory() as temp:
        test_dir = Path(temp).resolve()
        for name in ("auth_routes.py", "cart_routes.py"):
            shutil.copyfile(root / name, test_dir / name)
        (test_dir / "data").mkdir()
        for name in ("restaurants.json", "dishes.json", "intents.json"):
            source = next((root / "data").rglob(name), None)
            if source is None:
                raise FileNotFoundError(f"Missing {name} under data/")
            shutil.copyfile(source, test_dir / "data" / name)
        check(test_dir)
        print("All checks passed. No changes were made to your own database.")
