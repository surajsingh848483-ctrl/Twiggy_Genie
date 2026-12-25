import json
import math
from pathlib import Path
from fastapi import APIRouter, HTTPException, Query


router = APIRouter(prefix="/api", tags=["Restaurants"])


data = Path(__file__).parent / "data"


def load(filename):

    path = next(data.rglob(filename), None)

    if path is None:
        raise FileNotFoundError(f"Missing {filename} inside {data}")

    return json.loads(path.read_text(encoding="utf-8"))


restaurants = {}
menus = {}


for r in load("restaurants.json"):

    r.pop("description", None)

    restaurants[r["id"]] = r

    menus[r["id"]] = []


for dish in load("dishes.json"):

    menus[dish["restaurant_id"]].append(dish)


@router.get("/restaurants")
def search_restaurants(

    city: str = "",
    cuisine: str = "",
    min_rating: float = Query(0, ge=0, le=5),
    veg_only: bool = False,
    max_price: int | None = Query(None, ge=0),
    min_spice: int = Query(0, ge=0, le=5),
    lat: float | None = Query(None, ge=-90, le=90),
    lng: float | None = Query(None, ge=-180, le=180),
    max_eta: int | None = Query(None, gt=0),

):

    if (lat is None) != (lng is None) or (
        max_eta is not None and lat is None
    ):
        raise HTTPException(
            422,
            "Provide both lat and lng for delivery estimates"
        )

    results = []

    for rid, r in restaurants.items():

        if not r["is_open"] or r["rating"] < min_rating:
            continue

        if city and city.strip().lower() != r["city"].lower():
            continue

        if cuisine.strip().lower() not in r["cuisine"].lower():
            continue

        travel = None

        if lat is not None:

            dx = (r["lng"] - lng) * math.cos(math.radians(lat))

            km = 111.2 * math.hypot(r["lat"] - lat, dx)

            travel = math.ceil(km * 3)

        for dish in menus[rid]:

            if veg_only and dish["veg_type"] != "veg":
                continue

            if max_price is not None and dish["price"] > max_price:
                continue

            if dish["spice_level"] < min_spice:
                continue

            eta = None if travel is None else dish["prep_minutes"] + travel

            if max_eta is not None and eta > max_eta:
                continue

            results.append({
                **r,
                "matching_dish": dish,
                "eta_minutes": eta
            })

            break

    return {
        "count": len(results),
        "restaurants": results
    }


@router.get("/restaurants/{restaurant_id}/menu")
def get_menu(restaurant_id: str):

    rid = restaurant_id.strip().upper()

    if rid not in restaurants:

        raise HTTPException(
            status_code=404,
            detail="Restaurant not found"
        )

    return {
        "restaurant": restaurants[rid],
        "count": len(menus[rid]),
        "items": menus[rid]
    }