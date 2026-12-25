"""Read-only contextual recommendations. Uses only coarse city coordinates,
never addresses or dietary information with the weather provider."""
import os,time,threading
from datetime import datetime
from zoneinfo import ZoneInfo
import httpx
from pydantic import BaseModel
from .models import CITIES,Dish,SearchArgs
from . import commerce as c

class Suggestions(BaseModel):
    city:str
    period:str
    weather:str|None=None
    weather_source:str|None=None
    dishes:list[Dish]
    note:str="Suggestions are optional and never change your cart."

cache={}
lock=threading.Lock()
def get_weather(city):
    if os.getenv("TWIGGY_WEATHER_ENABLED","true").lower()!="true":return None
    with lock:
        cached=cache.get(city)
        if cached and cached[0]>time.monotonic():return cached[1]
        try:
            lat,lng=CITIES[city]
            with httpx.Client(timeout=3,follow_redirects=False) as client:
                res=client.get("https://api.open-meteo.com/v1/forecast",params={"latitude":lat,"longitude":lng,"current":"temperature_2m,precipitation,weather_code","timezone":"Asia/Kolkata"})
                res.raise_for_status()
                cur=res.json()["current"]; temp=float(cur["temperature_2m"])
                condition="rainy" if float(cur["precipitation"])>0 or int(cur["weather_code"]) in range(51,100) else "hot" if temp>=32 else "cool" if temp<=20 else "pleasant"
                result=(condition,f"{condition.title()} · {temp:.0f}°C")
        except (httpx.HTTPError,KeyError,ValueError,TypeError,ImportError,OSError):result=None
        cache[city]=(time.monotonic()+(900 if result else 120),result)
        return result

def suggest(uid):
    p=c.get_profile(uid); cart=c.view(uid)
    hour=datetime.now(ZoneInfo("Asia/Kolkata")).hour
    period="breakfast" if 5<=hour<11 else "lunch" if 11<=hour<15 else "evening snack" if 15<=hour<18 else "dinner" if 18<=hour<23 else "late-night meal"
    weather=get_weather(p.city)
    cap=min(p.budget,cart.max_total or p.budget)-cart.total
    dishes=[]
    if cap>0:
        # Search remains constrained by stored cart and profile. Context only changes ranking.
        found=c.search(uid,SearchArgs(max_price=cap,exclude_allergens=cart.excluded_allergens,max_eta_minutes=cart.max_eta_minutes,limit=120))
        choices=[d for r in found.restaurants for d in r.matching_dishes if all(c.diet_ok(d.model_dump(),diet) for diet in cart.required_diets)]
        words={"breakfast":["dosa","idli","poha","upma","paratha"],"lunch":["thali","rice","biryani","dal"],"evening snack":["chaat","samosa","sandwich","roll"],"dinner":["thali","biryani","paneer","noodles"],"late-night meal":["roll","sandwich","rice","noodles"]}[period]
        if weather and weather[0] in ("rainy","cool"):words=["soup","chai","pakora"]+words
        if weather and weather[0]=="hot":words=["lassi","juice","salad"]+words
        choices.sort(key=lambda d:(-sum(1 for w in words if w in d.name.lower()),-d.rating,d.eta_minutes,d.price))
        seen=set()
        for d in choices:
            name=d.name.split(" (")[0]
            if name in seen:continue
            seen.add(name);dishes.append(d)
            if len(dishes)==3:break
    return Suggestions(city=p.city,period=period,weather=weather[1] if weather else None,weather_source="Open-Meteo (city-level)" if weather else None,dishes=dishes)
