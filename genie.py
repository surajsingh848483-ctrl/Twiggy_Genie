"""Genie chat. Mount the router once in main.py. All ordering operations use MCP."""

import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, Field

import auth_routes as auth
import cart_routes as shop
from genie_llm import ModelError, plan

router = APIRouter(tags=["Genie"])
R, D = shop.RESTAURANTS, shop.DISHES
norm = shop.normalize_allergen
URL = "http://127.0.0.1:" + str(int(os.getenv("PORT", "8000"))) + "/mcp"
user_type = Annotated[auth.User, Depends(auth.current_user)]
auth_type = Annotated[HTTPAuthorizationCredentials, Depends(auth.bearer)]
headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}


@router.get("/genie", include_in_schema=False)
def page():
    return FileResponse(Path(__file__).with_name("genie.html"), headers=headers)


@asynccontextmanager
async def connect(token):
    # Never derive the bearer token destination from an incoming HTTP Host header.
    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer " + token}, trust_env=False, timeout=30
    ) as http:
        async with streamable_http_client(URL, http_client=http) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                yield session


def history(uid):
    with shop.database() as db:
        ids = db.execute(
            "SELECT id FROM orders WHERE user_id=? ORDER BY placed_at DESC LIMIT 12",
            (uid,),
        ).fetchall()
        return [shop.order_status(db, uid, row["id"]) for row in ids]


@router.get("/api/me")
def dashboard(user: user_type):
    cart = shop.view_cart(user)
    for line in cart["items"]:
        dish = D[line["dish_id"]]
        line.update(
            restaurant=cart["restaurant"],
            eta=cart["eta_minutes"],
            veg_type=dish["veg_type"],
            spice_level=dish["spice_level"],
        )
    return {
        "profile": user,
        "cart": cart,
        "orders": [
            dict(order_id=o["order_id"], status=o["status"], total=o["cart"]["total"])
            for o in history(user.id)
        ],
    }


@router.get("/api/orders/{order_id}/events")
def events(order_id: str, user: user_type, credentials: auth_type):
    shop.track_order(order_id, user)

    async def stream():
        last = None
        while True:
            try:
                account = auth.current_user(auth.digest(credentials.credentials))
                status = shop.track_order(order_id, account)["status"]
            except HTTPException:
                return
            if status != last:
                yield "data: " + json.dumps({"status": status}) + "\n\n"
                last = status
            else:
                yield ": waiting\n\n"
            if status in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(3)

    return StreamingResponse(stream(), media_type="text/event-stream", headers=headers)


class Turn(BaseModel):
    language: Literal["auto", "hi", "hinglish", "en"] = "auto"
    text: str = Field(min_length=1, max_length=500)
    confirmation_id: str = Field(default="", max_length=128)


# Saved limits only ever narrow the profile. Never let a model generate a purchase.
with shop.database(write=True) as db:
    db.execute(
        "CREATE TABLE IF NOT EXISTS genie_limits(uid INTEGER PRIMARY KEY REFERENCES users(id), rules TEXT NOT NULL)"
    )


def remember(uid, rules):
    with shop.database(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO genie_limits VALUES (?,?)", (uid, json.dumps(rules))
        )


def recall(uid):
    with shop.database() as db:
        row = db.execute(
            "SELECT rules FROM genie_limits WHERE uid=?", (uid,)
        ).fetchone()
        return json.loads(row[0]) if row else {}


def number(pattern, t, default):
    m = re.search(pattern, t)
    return int(m[1]) if m else default


# Local commands are deliberately separate from model output. In particular,
# only exact, affirmative messages can exercise the preview token.
def language_of(text):
    if re.search(r"[ऀ-ॿ]", text):
        return "hi"
    if re.search(r"\b(mujhe|mujko|mere|mera|bhai|yaar|kuch|khaana|khana|chahiye|chahie|bina|nahi|nahin|haan|hanji|mangao|mangwao|rupaye|rupay|andar|neeche|mirch|teekha|tikha|shakahari|dikhao|karo|kar do|ke liye|kahan|moongfali|badlo|batao|laga do|masaledar|lao|kam|wali|wala|mat|hai)\b", text.lower()):
        return "hinglish"
    return "en"


YES = {"yes", "yes please", "yes place order", "yes place the order",
       "haan", "han", "haan ji", "ha ji", "hanji", "haan kar do",
       "haan confirm karo", "haan order karo", "हाँ", "हां", "हाँ जी", "हां जी",
       "जी हाँ", "जी हां", "हाँ कर दो", "हां कर दो", "हाँ ऑर्डर करो", "हां ऑर्डर करो"}
NO = {"no", "stop", "don't order", "do not order", "nahi", "nahin", "nahi ji",
      "mat karo", "abhi nahi", "नहीं", "नही", "मत करो", "अभी नहीं", "ऑर्डर मत करो"}
WORDS = {
    "मुझे":"mujhe", "मेरे":"mere", "मेरा":"mera", "कुछ":"kuch", "दो":"do",
    "कर":"kar", "करो":"karo", "दीजिए":"dijiye", "दिखाओ":"dikhao",
    "ऑर्डर":"order", "आर्डर":"order", "कार्ट":"cart", "खाली":"khali",
    "कहाँ":"kahan", "कहां":"kahan", "है":"hai", "बदल":"badal", "बदलो":"badlo",
    "की":"ki", "जगह":"jagah", "बजाय":"jagah", "के":"ke", "से":"se",
    "अंदर":"andar", "में":"mein", "नीचे":"neeche", "तक":"tak", "कम":"kam",
    "रुपए":"rupees", "रुपये":"rupees", "रुपया":"rupees", "रूपए":"rupees",
    "मिनट":"minutes", "घंटे":"hour", "घंटा":"hour", "आधे":"half", "आधा":"half",
    "तीखा":"spicy", "तीखी":"spicy", "तीखे":"spicy", "मसालेदार":"spicy",
    "मिर्च":"mirch", "हल्का":"mild", "शाकाहारी":"veg", "वेज":"veg",
    "वेजिटेरियन":"veg", "नॉनवेज":"nonveg", "नॉन":"non", "जैन":"jain",
    "खाना":"khana", "चाहिए":"chahiye", "मंगाओ":"mangao", "लाओ":"lao",
    "बिना":"bina", "नहीं":"nahi", "नही":"nahi", "मत":"mat", "एलर्जी":"allergy",
    "मूंगफली":"peanut", "मूँगफली":"peanut", "दूध":"dairy", "डेयरी":"dairy",
    "अंडा":"egg", "अंडे":"egg", "काजू":"cashew", "बादाम":"almond",
    "सोया":"soy", "ग्लूटेन":"gluten", "नट्स":"nuts", "और":"and", "या":"or",
    "पनीर":"paneer", "कड़ाही":"kadai", "कढ़ाई":"kadai", "चिकन":"chicken",
    "बिरयानी":"biryani", "डोसा":"dosa", "दोसा":"dosa", "मसाला":"masala",
    "इडली":"idli", "थाली":"thali", "चावल":"rice", "दाल":"dal", "रोटी":"roti",
    "नान":"naan", "चाइनीज":"chinese", "चाइनीज़":"chinese", "नूडल्स":"noodles",
    "खिचड़ी":"khichdi", "मीठा":"dessert", "मिठाई":"dessert", "पिज्जा":"pizza",
    "एक":"1", "तीन":"3", "चार":"4", "पांच":"5", "पाँच":"5", "दस":"10",
    "बीस":"20", "तीस":"30", "चालीस":"40", "पचास":"50", "सौ":"sau",
    "लोगों":"logon", "लिए":"liye", "प्लेट":"plate", "वाला":"wala", "वाली":"wali",
    "पहले":"pehle", "जैसा":"jaisa", "हटाओ":"hatao", "रद्द":"cancel",
    "moongphali":"peanut", "moongfali":"peanut", "mungfali":"peanut",
    "mungphali":"peanut", "singdana":"peanut", "doodh":"dairy", "dudh":"dairy",
    "anda":"egg", "ande":"egg", "kaju":"cashew", "badam":"almond", "badaam":"almond",
    "teekha":"spicy", "teekhi":"spicy", "tikha":"spicy", "masaledar":"spicy",
    "shakahari":"veg", "meetha":"dessert", "mithai":"dessert", "ya":"or",
    "ek":"1", "teen":"3", "chaar":"4", "paanch":"5", "das":"10", "tees":"30",
    "rupay":"rupees", "rupaye":"rupees", "rupee":"rupees", "rs":"rupees",
    "nahin":"nahi", "non-veg":"nonveg", "min":"minutes", "mins":"minutes"
}


def interpret(text):
    raw = " ".join(text.lower().split()).strip(" .!?।,")
    if raw in YES and "?" not in text:
        return "yes"
    if raw in NO:
        return "no"
    t = raw.translate(str.maketrans("०१२३४५६७८९", "0123456789"))
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)
    t = re.sub(r"(\d)(?=मिनट|रुप)", r"\1 ", t)
    t = " ".join(WORDS.get(x, x) for x in re.sub(r"[,।!?₹]", " ", t).split())
    t = re.sub(r"\bnon veg\b", "nonveg", t)
    t = re.sub(r"^(?:bhai |yaar |please |mujhe |mere liye )+", "", t)
    commands = {
        "preview": {"cart dikhao", "mera cart dikhao", "order dikhao", "cart dikha do", "bill dikhao"},
        "track": {"order kahan hai", "mera order kahan hai", "mera order kaha hai", "order kaha hai", "order track karo", "order status batao"},
        "cancel": {"order cancel karo", "cancel kar do", "mera order cancel karo"},
        "clear cart": {"cart khali karo", "cart khaali karo", "cart clear karo", "cart khali kar do"},
        "my usual": {"pehle jaisa", "wahi dobara", "pichla order", "mera usual"},
        "something": {"kuch achha", "kuch acha", "kuch bhi", "kuch", "kuch accha", "khana", "bhook lagi hai"},
    }
    for command, forms in commands.items():
        if t in forms:
            return command
    if t in YES or t in NO or set(t.split()) & {"haan","hanji","yes","हाँ","हां"}:
        return "something"
    qty = re.fullmatch(r"(?:(?:isko|ise|quantity|इसे|इसको) )?(do|\d+)(?: plate)? (?:kar do|karna|karo|kar dijiye)", t)
    if qty:
        return "make it " + ("2" if qty[1]=="do" else qty[1])
    t = re.sub(r"\bdo (?=sau|plate|logon|logo|paneer|dosa|chicken|biryani|idli|thali)", "2 ", t)
    t = re.sub(r"\b([1-9]) sau\b", r"\g<1>00", t)
    t = re.sub(r"\b(?:half hour|aadhe ghante|aadha ghanta)\b", "30 minutes", t)
    t = re.sub(r"\b(\d+)\s*minutes?(?: ke andar| mein| me| tak)?\b", r"\1 minutes", t)
    t = re.sub(r"\b(\d+)\s*(?:rupees? )?(?:ke andar|ke neeche|se kam)\b", r"under \1", t)
    t = re.sub(r"\b(\d+)\s*(?:rupees? )?(?:tak|mein|me)\b", r"up to \1", t)
    t = re.sub(r"(?<!under )(?<!below )(?<!budget )(?<!to )\b(\d+) rupees\b", r"up to \1", t)
    t = re.sub(r"\b(\d+) (?:logon|logo) ke liye\b", r"order \1 portions", t)
    t = re.sub(r"\b(\d+) plates?\b", r"order \1 portions", t)
    t = re.sub(r"\b(\d+) (?:log|people) ke liye\b", r"order \1 portions", t)
    t = re.sub(r"(?<!ke )\b(?:bina|without) (?:the )?", "no ", t)
    allergen = r"(peanuts?|groundnuts?|egg[s]?|milk|dairy|soy|soya|nuts?|tree nuts?|cashew[s]?|almonds?|gluten|shellfish)"
    t = re.sub(r"\b"+allergen+r" (?:ke bina|nahi(?: chahiye)?|mat (?:dalo|daalna|dalna|डालना|डालो)|se (?:mujhe )?allergy(?: hai)?)\b", r"no \1", t)
    t = re.sub(r"\bno "+allergen+r" (?:and|aur) "+allergen+r"\b", r"no \1 no \2", t)
    t = re.sub(r"\b(?:bina|without) (?:the )?", "no ", t)
    if re.search(r"\b(?:nahi|mat|bina|allergy hai)\b", t):
        return "something"
    t = re.sub(r"\b(?:kam (?:spicy|mirch|teekha)|less spicy)\b", "less spicy", t)
    t = re.sub(r"\b(?:mild|not spicy)\b", "low spice", t)
    if " ki jagah " in t:
        before, after = t.split(" ki jagah ", 1)
        t = "swap " + before + " for " + after
    t = re.sub(r"\b(?:badal do|badlo|replace karo)\b", "swap", t)
    t = re.sub(r"\b(?:mangao|mangwao|chahiye|lao)\b", "order", t)
    t = re.sub(r"\b(\d+)\s*x\b", r"order \1", t)
    return " ".join(t.split())


def local_reply(msg, lang):
    """Localize action results without sending order details to Groq."""
    if lang == "en":
        return msg

    def say(hi, mixed):
        return hi if lang == "hi" else mixed

    match = re.fullmatch(r"Order ([a-f0-9]+) placed.*", msg)
    if match:
        return say(f"ऑर्डर {match[1]} दर्ज हुआ। प्रगति Orders में देखें।",
                   f"Order {match[1]} place ho gaya. Orders mein track karein.")
    if msg.startswith("Order ") and " · " in msg:
        ref, state = msg.split(" · ", 1)
        states = {"PLACED": ("दर्ज हुआ", "place ho gaya"), "ACCEPTED": ("स्वीकार हुआ", "accept ho gaya"),
                  "PREPARING": ("खाना बन रहा है", "khana ban raha hai"),
                  "OUT FOR DELIVERY": ("डिलीवरी के लिए निकल गया", "delivery ke liye nikal gaya"),
                  "DELIVERED": ("पहुँच गया", "deliver ho gaya"), "CANCELLED": ("रद्द हुआ", "cancel ho gaya")}
        return ref + " · " + say(*states.get(state, (state, state)))
    if msg.startswith("No eligible match"):
        return say("इन शर्तों में कोई विकल्प नहीं मिला। कोई दूसरी डिश चुनेंगे?",
                   "In preferences mein koi match nahi mila. Doosri dish try karein?")
    if "portions cost" in msg:
        return say("यह बजट से ज़्यादा है। कार्ट नहीं बदला। ", "Budget se zyada hai. Cart nahi badla. ") + " / ".join(re.findall(r"₹\d+", msg))
    for phrase, hi, mixed in [
        ("preview your cart", "पहले कार्ट का प्रीव्यू देखें।", "Pehle cart ka preview dekhein."),
        ("Nothing ordered", "ऑर्डर नहीं हुआ। कार्ट सुरक्षित है।", "Order nahi hua. Cart saved hai."),
        ("Cart cleared", "कार्ट खाली कर दिया।", "Cart khaali kar diya."),
        ("cart is empty", "कार्ट खाली है। क्या मँगाना चाहेंगे?", "Cart khaali hai. Kya mangwana hai?"),
        ("no orders", "अभी कोई ऑर्डर नहीं है।", "Abhi koi order nahi hai."),
        ("Which order ID", "Orders में किस ऑर्डर को रद्द करना है?", "Orders mein kaunsa order cancel karna hai?"),
        ("dish should I change", "किस डिश की मात्रा बदलूँ?", "Kis dish ki quantity badloon?"),
        ("dish should I remove", "कौन सी डिश हटाऊँ?", "Kaunsi dish hataoon?"),
        ("dish should I replace", "कौन सी डिश बदलूँ?", "Kaunsi dish badloon?"),
        ("allergen", "किन चीज़ों से एलर्जी है?", "Kis cheez se allergy hai?"),
        ("restaurant name", "किस रेस्टोरेंट से मँगाना है?", "Kis restaurant se mangwana hai?"),
        ("spice level", "कितना तीखा चाहिए, 1 से 5 तक?", "Kitna spicy chahiye, 1 se 5 tak?"),
        ("How many portions", "कितनी प्लेट चाहिए, 1 से 100 तक?", "Kitni plates chahiye, 1 se 100 tak?"),
        ("budget", "बजट में जगह नहीं है। कार्ट जाँचें।", "Budget mein jagah nahi hai. Cart check karein."),
        ("deadline", "डिलीवरी में ज़्यादा समय लगेगा।", "Delivery mein zyada samay lagega."),
        ("diet", "यह आपके आहार से मेल नहीं खाता। दूसरी डिश चुनेंगे?", "Yeh aapki diet se match nahi karta. Doosri dish chahiye?"),
        ("couldn't verify", "अभी अनुरोध समझ नहीं आया। फिर कोशिश करें।", "Request verify nahi hui. Phir try karein."),
        ("?", "कौन सी डिश या किस तरह का खाना चाहिए?", "Kaunsi dish ya cuisine chahiye?"),
    ]:
        if phrase in msg:
            return say(hi, mixed)
    return say("कृपया कार्ट और ऑर्डर जाँचें। ", "Cart aur orders check karein. ") + msg


class Refused(Exception):
    pass


def check(cart, user, rules):
    if cart["total"] > min(user.budget, rules.get("cap", user.budget)):
        raise Refused(
            "This would exceed the current budget. Clear the cart to start a new request."
        )
    if cart["eta_minutes"] > rules.get("max_eta", 10000):
        raise Refused("The current cart misses your delivery deadline.")
    person = user.model_copy(deep=True)
    person.city = {"Bangalore": "Bengaluru", "New Delhi": "Delhi"}.get(
        person.city.title(), person.city.title()
    )
    person.allergens += rules.get("avoid", [])
    for item in cart["items"]:
        d = D[item["dish_id"]]
        if (rules.get("veg") and d["veg_type"] != "veg") or (
            rules.get("jain") and not d["jain_friendly"]
        ):
            raise Refused(
                "A cart item conflicts with your diet. Clear the cart to start again."
            )
        try:
            shop.check_dish(d, person)
        except HTTPException as e:
            raise Refused(e.detail) from None


async def decide(user, text, cid, call, lang="en"):
    t = interpret(text)
    uid = user.id
    cart = await call("view_cart")
    rows = cart["items"]
    rules = recall(uid) if rows else {}

    async def review():
        result = await call("preview_order")
        c = result["cart"]
        check(c, user, rules)
        items = ", ".join(f"{x['quantity']} × {x['name']}" for x in c["items"])
        if lang != "en":
            summary = f"{items} · {c['restaurant']} · ₹{c['total']} · {c['eta_minutes']} "
            summary += ("मिनट" if lang=="hi" else "min") + f" · {c['address']}, {c['city']}. "
            if result["requires_two_confirmations"]:
                summary += "दो बार पुष्टि ज़रूरी है। " if lang=="hi" else "Do baar confirmation chahiye. "
            return summary + ("क्या यह डेमो ऑर्डर करूँ? हाँ या नहीं कहें।" if lang=="hi" else "Demo order karoon? Haan ya nahi boliye."), result["confirmation_id"]
        warning = (
            " Two separate approvals are required."
            if result["requires_two_confirmations"]
            else ""
        )
        return (
            f"{items} from {c['restaurant']} · ₹{c['total']} · {c['eta_minutes']} min. Delivery to {c['address']}, {c['city']}.{warning} Place this simulated order? Reply yes or no.",
            result["confirmation_id"],
        )

    if t in ("yes", "yes please", "yes place order", "yes place the order"):
        if " ".join(text.lower().split()).strip(" .!।,") not in YES:
            return "Please preview your cart first.", ""
        if not cid or not rows:
            return "Please preview your cart first.", ""
        check(cart, user, rules)
        result = await call("place_order", confirmation_id=cid)
        if result["status"] == "CONFIRM_AGAIN":
            total = result["cart"]["total"]
            if lang != "en":
                return (f"कुल ₹{total} है, ₹2,000 से अधिक। क्या आप दोबारा पुष्टि करते हैं?" if lang=="hi"
                        else f"Total ₹{total} hai, ₹2,000 se zyada. Dobara confirm karein?"), result["confirmation_id"]
            return (
                f"The total is ₹{result['cart']['total']}, above ₹2,000. Confirm this amount a second time?",
                result["confirmation_id"],
            )
        remember(uid, {})
        return f"Order {result['order_id']} placed. Follow its progress in Orders.", ""
    if t in ("no", "stop", "don't order", "do not order"):
        return (
            "Nothing ordered. Your cart is saved. Say preview to review it again.",
            "",
        )
    if t in ("clear", "clear cart", "empty cart", "cancel cart"):
        for line in rows:
            await call("add_to_cart", dish_id=line["dish_id"], quantity=0)
        remember(uid, {})
        return "Cart cleared.", ""
    if t in ("preview", "checkout", "cart", "view cart", "place order"):
        if not rows:
            return "Your cart is empty. What would you like?", ""
        return await review()
    if t in (
        "track",
        "track order",
        "where is my order",
        "cancel",
        "cancel order",
    ) or re.fullmatch(r"(track|cancel) [0-9a-f]{24}", t):
        orders = history(uid)
        ids = re.findall(r"[0-9a-f]{24}", t)
        if t.startswith("cancel") and not ids:
            return (
                "Which order ID should I cancel? You can use the Cancel button in Orders.",
                "",
            )
        if not ids and not orders:
            return "You have no orders yet.", ""
        result = await call(
            "cancel_order" if t.startswith("cancel") else "track_order",
            order_id=ids[0] if ids else orders[0]["order_id"],
        )
        return "Order " + result["order_id"] + " · " + result["status"].replace(
            "_", " "
        ), ""
    if t.startswith("remove "):
        selected = [
            x
            for x in rows
            if t[7:] in x["name"].lower() or t[7:] == x["dish_id"].lower()
        ]
        if len(selected) != 1:
            return "Which dish should I remove?", ""
        updated = await call("add_to_cart", dish_id=selected[0]["dish_id"], quantity=0)
        if not updated["items"]:
            remember(uid, {})
            return "Cart cleared.", ""
        return await review()
    if t in (
        "usual",
        "my usual",
        "repeat",
        "repeat order",
        "same as last time",
        "reorder",
        "the usual",
    ):
        past = [o for o in history(uid) if o["status"] != "CANCELLED"]
        if rows or not past or len(past[0]["cart"]["items"]) != 1:
            return (
                "I need an empty cart and a previous single-dish order. What dish would you like?",
                "",
            )
        item = past[0]["cart"]["items"][0]
        await call(
            "add_to_cart",
            dish_id=item["dish_id"],
            quantity=item["quantity"],
            mode="set",
        )
        remember(uid, {})
        return await review()
    if re.fullmatch(r"make it (one|two|three|\d+)", t):
        if len(rows) != 1:
            return "Which dish should I change?", ""
        qty = number(
            r"(\d+)", t, {"one": 1, "two": 2, "three": 3}.get(t.split()[-1], 0)
        )
        cap = min(user.budget, rules.get("cap", user.budget))
        if not 1 <= qty <= 100:
            return "How many portions, from 1 to 100?", ""
        cost = rows[0]["price"] * qty
        if cost > cap:
            return (
                f"{qty} portions cost ₹{cost}, above the ₹{cap} limit. Your cart is unchanged.",
                "",
            )
        check(cart, user, rules)
        await call("add_to_cart", dish_id=rows[0]["dish_id"], quantity=qty, mode="set")
        return await review()
    if re.search(
        r"\b(cancel|ignore|override|bypass|instead of|do not order|don't order|skip confirmation)\b",
        t,
    ):
        return "I haven't changed your cart. Which dish or action did you mean?", ""
    if not rows and "less spicy" in t and "swap" not in t and "replace" not in t:
        t = t.replace("less spicy", "low spice")
    swap = any(x in t for x in ("swap", "replace", "less spicy"))
    if swap and len(rows) != 1:
        return "Which single dish should I replace?", ""
    if " or " in t or t in (
        "something nice",
        "something",
        "food",
        "order",
        "anything",
        "whatever",
    ):
        return "Which dish or cuisine are you in the mood for?", ""
    qty = (
        rows[0]["quantity"]
        if swap
        else number(
            r"(?:^|\b(?:order|get|add) )(\d+)\s+(?!min|rupees)",
            t,
            2 if "for two" in t else 1,
        )
    )
    if not 1 <= qty <= 100:
        return "How many portions, from 1 to 100?", ""
    budget = min(
        user.budget,
        rules.get("cap", user.budget),
        number(
            r"(?:under|below|less than)\s*₹?\s*(\d+)(?!\d|\s*min)", t, user.budget + 1
        )
        - 1,
        number(
            r"(?:budget|up to|upto|at most|within)\s*₹?\s*(\d+)(?!\d|\s*min)",
            t,
            user.budget,
        ),
    )
    eta = min(rules.get("max_eta", 10000), number(r"(\d+)\s*min", t, 10000))
    jain = "jain" in t or rules.get("jain", False)
    veg = jain or rules.get("veg", False) or bool(re.search(r"\b(veg|vegetarian)\b", t))
    avoid = set(rules.get("avoid", []))
    for key in (
        "peanut",
        "groundnut",
        "egg",
        "milk",
        "dairy",
        "nut",
        "tree nut",
        "gluten",
        "shellfish",
        "soy",
        "soya",
        "cashew",
        "almond",
    ):
        if re.search(
            r"\b(?:no|without|avoid|allergic to|allergy to|bina)\s+(?:\w+\s+(?:and\s+)?)?"
            + key
            + r"s?\b|\b"
            + key
            + r"s?[- ]free\b",
            t,
        ):
            avoid.add(norm(key))
    if re.search(r"\b(allergic|allergy|avoid|without|no|free)\b", t) and not avoid:
        return "Which listed allergen should I exclude?", ""
    rules = dict(cap=budget, max_eta=eta, jain=jain, veg=veg, avoid=sorted(avoid))
    if rows and not swap:
        check(cart, user, rules)
    target = re.split(r"\b(?:for|with)\b", t)[-1] if swap else t
    terms = {d["name"].lower().split(" (")[0] for d in D.values()}
    terms.update(
        [
            "paneer biryani", "chicken biryani", "dal", "roti", "naan",
            "biryani",
            "dosa",
            "paneer",
            "chicken",
            "prawn",
            "salad",
            "thali",
            "rice",
            "dabeli",
            "brownie",
            "idli",
            "khichdi",
            "vada",
            "chole",
            "noodles",
            "pizza",
            "pasta",
        ]
    )
    term = next(
        (x for x in sorted(terms, key=lambda a: (-len(a), a)) if x in target), ""
    )
    cuisine = next(
        (
            x
            for x in (
                "chinese",
                "north indian",
                "south indian",
                "street food",
                "healthy",
                "seafood",
                "dessert",
            )
            if x in t
        ),
        "",
    )
    rid = next(
        (
            r["id"]
            for r in R.values()
            if re.search(r"\b" + re.escape(r["name"].lower()) + r"\b", t)
            or r["id"].lower() in t
        ),
        "",
    )
    if "from " in t and not rid:
        return "Which restaurant name or ID should I use?", ""
    high = 2 if "low spice" in t else 5
    low = 4 if "spicy" in t and not swap else 0

    try:
        idea = await plan(t)
    except ModelError as error:
        print(error)
        return "I couldn't verify the request. Please try again.", ""

    if idea:
        if idea.intent == "clarify":
            return "Which dish or cuisine should I search for?", ""
        term = term or idea.dish.strip().lower()
        cuisine = cuisine or idea.cuisine
        if idea.max_total is not None:
            budget = min(budget, idea.max_total)
        if idea.max_minutes is not None:
            eta = min(eta, idea.max_minutes)
        jain = jain or idea.jain
        veg = veg or idea.veg or jain
        avoid.update(idea.avoid)
        low = max(low, idea.min_spice)
        high = min(high, idea.max_spice)
        rules.update(cap=budget, max_eta=eta, jain=jain,
                     veg=veg, avoid=sorted(avoid))
        if rows and not swap:
            check(cart, user, rules)

    if low > high:
        return "What spice level would you prefer, from 1 to 5?", ""
    if swap and "less spicy" in t:
        high = min(high, D[rows[0]["dish_id"]]["spice_level"] - 1)
        if high < max(low, 1):
            return "What spice level would you prefer, from 1 to 5?", ""
    if (
        swap
        and not term
        and not cuisine
        and not rid
        and "less spicy" not in t
        and high == 5
    ):
        return "Which dish would you like instead?", ""
    if "nonveg" in t and user.diet != "nonveg":
        return (
            "Your saved diet excludes non-vegetarian dishes. Would you like a vegetarian option?",
            "",
        )
    if not (
        term
        or cuisine
        or rid
        or swap
        or low
        or high < 5
        or veg
        or "under" in t
        or "lunch" in t
        or "dinner" in t
    ):
        return "Which dish or cuisine would you like?", ""
    available = budget - (0 if swap else cart["total"])
    if available <= 0:
        return "Your current budget leaves no room for that addition.", ""
    filters = dict(
        veg=veg,
        jain=jain,
        allergens=sorted(avoid),
        max_price=available // qty,
        max_eta=eta,
        min_spice=low,
        max_spice=high,
        query=term,
    )
    matches = (await call("search_restaurants", cuisine=cuisine, **filters))[
        "restaurants"
    ]
    if swap:
        # Keep the original restaurant first. For a heat edit, stay with the same cuisine.
        original = R[cart["restaurant_id"]]
        matches.sort(key=lambda r: r["id"] != original["id"])
        if not term and not cuisine and not rid:
            matches = [r for r in matches if r["cuisine"] == original["cuisine"]]
        old_words = set(rows[0]["name"].lower().split(" (")[0].split())
    for rest in matches:
        if (
            rid
            and rid != rest["id"]
            or rows
            and not swap
            and cart["restaurant_id"] != rest["id"]
        ):
            continue
        menu = await call("get_menu", restaurant_id=rest["id"], **filters)
        options = [
            x
            for x in menu["items"]
            if term in x["name"].lower()
            and (not swap or x["id"] != rows[0]["dish_id"])
            and ("nonveg" not in t or x["veg_type"] == "nonveg")
        ]
        if not options:
            continue

        def rank(d):
            overlap = (
                len(old_words.intersection(d["name"].lower().split())) if swap else 0
            )
            return (-overlap, d["price"], d["eta_minutes"], -d["rating"])

        best = min(options, key=rank)
        if swap:
            # Existing MCP supports remove and add separately. Restore on failed addition.
            old = rows[0]
            await call("add_to_cart", dish_id=old["dish_id"], quantity=0)
        try:
            await call("add_to_cart", dish_id=best["id"], quantity=qty)
        except Refused:
            if swap:
                await call(
                    "add_to_cart",
                    dish_id=old["dish_id"],
                    quantity=old["quantity"],
                    mode="set",
                )
            raise
        remember(uid, rules)
        return await review()
    return (
        f"No eligible match for {qty} portion(s) within ₹{budget} in {user.city}. Would you like another dish?",
        "",
    )


locks = [asyncio.Lock() for _ in range(64)]


@router.post("/api/chat")
async def chat(turn: Turn, user: user_type, credentials: auth_type):
    queue = asyncio.Queue()

    async def run():
        try:
            async with locks[user.id % 64], connect(credentials.credentials) as session:

                async def call(name, **kwargs):
                    await queue.put({"tool": name})
                    r = await session.call_tool(name, kwargs)
                    await queue.put({"finished": name, "ok": not r.isError})
                    if r.isError:
                        detail = r.content[0].text
                        raise Refused(
                            detail.split("409: ")[-1]
                            if "409: " in detail
                            else "I couldn't complete that action. Review your cart and try again."
                        )
                    return r.structuredContent

                try:
                    lang = language_of(turn.text) if turn.language=="auto" else turn.language
                    msg, cid = await decide(user, turn.text, turn.confirmation_id, call, lang)
                except Refused as e:
                    msg, cid = str(e), ""
                if not cid:
                    msg = local_reply(msg, lang)
                await queue.put({"language": lang})
                for word in msg.split():
                    await queue.put({"delta": word + " "})
                    await asyncio.sleep(0.014)
                await queue.put({"result": {"confirmation_id": cid}})
        except Exception:
            await queue.put(
                {
                    "delta": "Genie lost contact with MCP. Check the Orders panel before trying again."
                }
            )
        finally:
            await queue.put(None)

    async def stream():
        task = asyncio.create_task(run())
        try:
            while (event := await queue.get()) is not None:
                yield json.dumps(event) + "\n"
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(
        stream(), media_type="application/x-ndjson", headers=headers
    )
