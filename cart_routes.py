"""Authenticated cart and simulated orders for the existing Twiggy catalogue."""

import json
import math
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from auth_routes import User, current_user, digest
from auth_routes import database as connection

SignedIn = Annotated[
    User, Depends(current_user)
]  # Identity always comes from the bearer token.

router = APIRouter(prefix="/api", tags=["Cart & orders"])
DATA = Path(__file__).resolve().parent / "data"
PREVIEW_SECONDS = 300
STAGE_SECONDS = 60  # One simulated minute per stage.
STAGES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CENTRES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
SUPPORTED = {"peanut", "tree_nut", "dairy", "soy", "gluten", "egg", "shellfish"}


@contextmanager
def database(*, write=False):
    # Start a transaction before reading a preview. Two checkouts cannot use the same ID.
    with connection() as db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def normalize_allergen(value: str) -> str:
    key = "_".join(value.lower().replace("-", " ").split())
    if not key:
        raise HTTPException(409, "Check the allergen names in your profile")
    return {
        "peanuts": "peanut",
        "groundnut": "peanut",
        "groundnuts": "peanut",
        "milk": "dairy",
        "eggs": "egg",
        "soya": "soy",
        "soybean": "soy",
        "tree_nuts": "tree_nut",
        "cashews": "tree_nut",
        "cashew": "tree_nut",
        "almond": "tree_nut",
        "almonds": "tree_nut",
        "nut": "nuts",
        "prawns": "shellfish",
        "prawn": "shellfish",
        "shrimp": "shellfish",
    }.get(key, key)


def load_catalogue(filename):
    path = next(DATA.rglob(filename), None)
    if path is None:
        raise FileNotFoundError(f"Put {filename} inside the project's data folder")
    rows = json.loads(path.read_text(encoding="utf-8-sig"))
    return {row["id"]: row for row in rows}


RESTAURANTS = load_catalogue("restaurants.json")
DISHES = load_catalogue("dishes.json")


class CartItem(BaseModel):
    # The caller can never set the price, total or user_id.
    model_config = ConfigDict(extra="forbid")
    dish_id: str = Field(pattern=r"^D[0-9]{4}$")
    quantity: int = Field(default=1, strict=True, ge=1, le=100)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_id: str = Field(min_length=1, max_length=128)


with database(write=True) as db:
    db.execute("""
        CREATE TABLE IF NOT EXISTS cart_items(
            user_id INTEGER REFERENCES users(id), dish_id TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 100),
            PRIMARY KEY(user_id, dish_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS previews(
            user_id INTEGER PRIMARY KEY REFERENCES users(id), digest BLOB NOT NULL,
            snapshot TEXT NOT NULL,
            expires_at REAL NOT NULL, second_step INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS orders(
            id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
            snapshot TEXT NOT NULL, placed_at REAL NOT NULL,
            cancelled INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS order_owner ON orders(user_id, placed_at)")

    db.execute("""
        CREATE TABLE IF NOT EXISTS delivery_points(
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            lat REAL NOT NULL, lng REAL NOT NULL
        )
    """)
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS invalidate_profile_checkout
        AFTER UPDATE OF profile ON users BEGIN
            DELETE FROM previews WHERE user_id = NEW.id;
            DELETE FROM delivery_points WHERE user_id = NEW.id;
        END
    """)


class DeliveryPoint(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


@router.put("/delivery-point")
def save_point(point: DeliveryPoint, user: SignedIn):
    """Optional delivery coordinates. A profile change resets this to the city centre."""
    with database(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO delivery_points VALUES (?, ?, ?)",
            (user.id, point.lat, point.lng),
        )
        invalidate(db, user.id)
    return point


def travel_minutes(restaurant, coords):
    # Estimate straight-line travel at 20 km/h, using coordinates when available.
    a, b, c, d = map(math.radians, (*coords, restaurant["lat"], restaurant["lng"]))
    h = (
        math.sin((c - a) / 2) ** 2
        + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
    )
    km = 12742 * math.asin(math.sqrt(min(1, h)))
    return math.ceil(km * 3)


def check_dish(dish, profile):
    restaurant = RESTAURANTS[dish["restaurant_id"]]
    if restaurant["city"] != profile.city:
        raise HTTPException(409, "Restaurant is outside the delivery city")
    if restaurant["is_open"] is not True:
        raise HTTPException(409, "Restaurant is closed")

    allowed = {
        "veg": {"veg"},
        "jain": {"veg"},
        "eggetarian": {"veg", "egg"},
        "nonveg": {"veg", "egg", "nonveg"},
    }
    if dish["veg_type"] not in allowed[profile.diet]:
        raise HTTPException(409, "Dish conflicts with your diet")
    if profile.diet == "jain" and dish.get("jain_friendly") is not True:
        raise HTTPException(409, "Dish is not marked Jain-friendly")

    avoid = {normalize_allergen(value) for value in profile.allergens}
    if "nuts" in avoid:
        avoid.remove("nuts")
        avoid.update({"peanut", "tree_nut"})
    if avoid - SUPPORTED or not isinstance(dish.get("allergens"), list):
        raise HTTPException(
            409, "The catalogue cannot verify your allergen requirements"
        )
    listed = {normalize_allergen(name) for name in dish["allergens"]}
    if listed - SUPPORTED or listed & avoid:
        raise HTTPException(409, "Dish conflicts with your allergen requirements")
    return restaurant


def read_cart(db, uid):
    # Re-read profile and prices inside the same transaction as the checkout.
    row = db.execute(
        """
        SELECT u.profile,u.username,p.lat,p.lng FROM users u LEFT JOIN delivery_points p
        ON p.user_id = u.id WHERE u.id = ?""",
        (uid,),
    ).fetchone()
    values = json.loads(row["profile"])
    values.setdefault("address", None)
    profile = User(id=uid, username=row["username"], **values)
    city = profile.city.title()
    profile.city = {"Bangalore": "Bengaluru", "New Delhi": "Delhi"}.get(city, city)
    if profile.city not in CENTRES:
        raise HTTPException(
            409, "Select one of Twiggy's six delivery cities in your profile"
        )
    coords = CENTRES[profile.city] if row["lat"] is None else (row["lat"], row["lng"])
    rows = db.execute(
        "SELECT dish_id, quantity FROM cart_items WHERE user_id = ? ORDER BY dish_id",
        (uid,),
    )
    items, restaurant = [], None
    total, prep = 0, 0
    for line in rows:
        dish = DISHES.get(line["dish_id"])
        if not dish:
            raise HTTPException(409, "Dish unavailable. Clear the cart and try again")
        shop = check_dish(dish, profile)
        if restaurant and restaurant["id"] != shop["id"]:
            raise HTTPException(409, "Order from one restaurant at a time")
        restaurant = shop
        qty = line["quantity"]
        total += qty * dish["price"]
        prep = max(prep, dish["prep_minutes"])  # The kitchen cooks items together.
        items.append(
            {
                "dish_id": dish["id"],
                "name": dish["name"],
                "quantity": qty,
                "price": dish["price"],
                "allergens": dish["allergens"],
                "line_total": qty * dish["price"],
            }
        )
    if total > profile.budget:
        raise HTTPException(
            409, f"Total Rs {total} exceeds your Rs {profile.budget} budget"
        )
    # Only return selected fields. Never send restaurant descriptions to an agent.
    cart = {
        "restaurant_id": restaurant["id"] if restaurant else None,
        "restaurant": restaurant["name"] if restaurant else None,
        "items": items,
        "total": total,
        "currency": "INR",
        "eta_minutes": prep + travel_minutes(restaurant, coords) if restaurant else 0,
        "city": profile.city,
        "address": profile.address or "City centre",
        "eta_basis": "city centre" if row["lat"] is None else "delivery point",
    }
    return cart


def invalidate(db, uid):
    db.execute("DELETE FROM previews WHERE user_id = ?", (uid,))


def change_cart(uid, item, *, replace=False):
    if item.dish_id not in DISHES:
        raise HTTPException(404, "Unknown dish")
    with database(write=True) as db:
        row = db.execute(
            "SELECT quantity FROM cart_items WHERE user_id = ? AND dish_id = ?",
            (uid, item.dish_id),
        ).fetchone()
        qty = item.quantity + (row["quantity"] if row and not replace else 0)
        if qty > 100:
            raise HTTPException(409, "Maximum quantity is 100 per dish")
        db.execute(
            """INSERT INTO cart_items VALUES (?, ?, ?)
                      ON CONFLICT(user_id, dish_id) DO UPDATE SET quantity = excluded.quantity""",
            (uid, item.dish_id, qty),
        )
        cart = read_cart(db, uid)  # Any rejection rolls the transaction back.
        invalidate(db, uid)
        return cart


@router.post("/cart/items")
def add_to_cart(item: CartItem, user: SignedIn):
    """Add the given quantity to any quantity already in the cart."""
    return change_cart(user.id, item)


@router.put("/cart/items")
def set_quantity(item: CartItem, user: SignedIn):
    """Set the exact quantity, for requests such as 'make it two'."""
    return change_cart(user.id, item, replace=True)


@router.get("/cart")
def view_cart(user: SignedIn):
    with database() as db:
        return read_cart(db, user.id)


@router.delete("/cart/items/{dish_id}")
def remove_item(dish_id: str, user: SignedIn):
    with database(write=True) as db:
        db.execute(
            "DELETE FROM cart_items WHERE user_id = ? AND dish_id = ?",
            (user.id, dish_id),
        )
        invalidate(db, user.id)
    return {"removed": dish_id}


@router.delete("/cart")
def clear_cart(user: SignedIn):
    with database(write=True) as db:
        db.execute("DELETE FROM cart_items WHERE user_id = ?", (user.id,))
        invalidate(db, user.id)
        return read_cart(db, user.id)


def save_preview(db, uid, cart, *, second=False):
    key = secrets.token_urlsafe(32)
    expires = time.time() + PREVIEW_SECONDS
    db.execute(
        "INSERT OR REPLACE INTO previews VALUES (?, ?, ?, ?, ?)",
        (uid, digest(key), json.dumps(cart), expires, int(second)),
    )
    return {
        "status": "CONFIRM_AGAIN" if second else "AWAITING_CONFIRMATION",
        "cart": cart,
        "confirmation_id": key,
        "expires_in_seconds": PREVIEW_SECONDS,
        "requires_two_confirmations": cart["total"] > 2000,
    }


@router.post("/orders/preview")
def preview_order(user: SignedIn):
    with database(write=True) as db:
        cart = read_cart(db, user.id)
        if not cart["items"]:
            raise HTTPException(409, "Your cart is empty")
        return save_preview(db, user.id, cart)


@router.post("/orders/place")
def place_order(body: Confirmation, user: SignedIn):
    """Submit only after approval. CONFIRM_AGAIN requires a second, separate approval."""
    uid = user.id
    with database(write=True) as db:
        row = db.execute(
            "SELECT * FROM previews WHERE user_id = ? AND digest = ? AND expires_at > ?",
            (uid, digest(body.confirmation_id), time.time()),
        ).fetchone()
        if row is None:
            raise HTTPException(
                409, "Missing, expired or invalid preview. Preview again"
            )
        cart = read_cart(db, uid)
        if not cart["items"] or cart != json.loads(row["snapshot"]):
            raise HTTPException(409, "Your cart or profile changed. Preview again")
        if cart["total"] > 2000 and not row["second_step"]:
            return save_preview(db, uid, cart, second=True)

        order_id = secrets.token_hex(12)
        db.execute(
            "INSERT INTO orders(id, user_id, snapshot, placed_at) VALUES (?, ?, ?, ?)",
            (order_id, uid, row["snapshot"], time.time()),
        )
        invalidate(db, uid)  # Single use, even if two requests arrive together.
        db.execute("DELETE FROM cart_items WHERE user_id = ?", (uid,))
        return {"order_id": order_id, "status": "PLACED", "cart": cart}


def order_status(db, uid, order_id):
    row = db.execute(
        "SELECT * FROM orders WHERE user_id = ? AND id = ?", (uid, order_id)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Order not found")
    # Elapsed time drives the simulator, even after a server restart.
    index = max(0, int((time.time() - row["placed_at"]) / STAGE_SECONDS))
    status = "CANCELLED" if row["cancelled"] else STAGES[min(index, len(STAGES) - 1)]
    return {"order_id": order_id, "status": status, "cart": json.loads(row["snapshot"])}


@router.get("/orders/{order_id}")
def track_order(order_id: str, user: SignedIn):
    with database() as db:
        return order_status(db, user.id, order_id)


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: str, user: SignedIn):
    with database(write=True) as db:
        order = order_status(db, user.id, order_id)
        if order["status"] not in ("PLACED", "ACCEPTED"):
            raise HTTPException(
                409, "Cancellation is available only before preparation"
            )
        db.execute(
            "UPDATE orders SET cancelled = 1 WHERE user_id = ? AND id = ?",
            (user.id, order_id),
        )
        return order_status(db, user.id, order_id)
