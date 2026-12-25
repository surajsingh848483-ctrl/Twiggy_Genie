from fastapi import FastAPI,Query
from restaurant_routes import router
from auth_routes import router as auth_router
from cart_routes import router as cart_router
from twiggy_mcp import install_mcp
from genie import router as genie_router

app = FastAPI ( title="Twiggy Genie",
    description="AI-powered restaurant ordering assistant with MCP integration",
    version="1.0.0")
app.include_router(router)
app.include_router(auth_router)
app.include_router(cart_router)
app.include_router(genie_router)

install_mcp(app)

@app.get("/")
def home():
    return{"Message" : "Welcome To Twiggy Genie"}


@app.get("/practice/eta")
def calculate_eta(
    prep_minutes: int = Query(ge=0),
    travel_minutes: int = Query(ge=0)
):
    eta_minutes = prep_minutes + travel_minutes

    return {
        "eta_minutes": eta_minutes,
        "within_30_minutes": eta_minutes <= 30
    }