import json
from pathlib import Path

DATA = Path(__file__).parent / "data" / "twiggy_genie_v1"


def load_json(filename):
    with (DATA / filename).open(encoding="utf-8") as file:
        return json.load(file)


restaurants = load_json("restaurants.json")
dishes = load_json("dishes.json")

print("Total Restaurants:", len(restaurants))
print("Total Dishes:", len(dishes))
print(restaurants[0])
print(dishes[0])