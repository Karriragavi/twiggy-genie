"""Genie uses real Streamable HTTP MCP transport. Optional LLM extracts intent;
the deterministic orchestrator exclusively controls tools and confirmation."""
import asyncio,os,re,json,time
from urllib.parse import urlparse
from contextlib import asynccontextmanager
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from . import commerce as c
from .models import Diet, allergens_normalize
from . import alternatives,local_llm
from pydantic import BaseModel, Field, PrivateAttr
URL=os.getenv("TWIGGY_INTERNAL_URL","http://127.0.0.1:8000").rstrip("/")+"/mcp"
class AgentError(Exception):pass
class Client:
    def __init__(self,session,on_trace=None):self.session=session;self.trace=[];self.on_trace=on_trace
    async def call(self,name,args=None):
        start=time.perf_counter();args=args or {}
        r=await self.session.call_tool(name,args)
        event={"name":name,"arguments":{k:v for k,v in args.items() if k!="confirmation_id"},"ok":not r.isError,"ms":round((time.perf_counter()-start)*1000,1)}
        self.trace.append(event)
        if self.on_trace:await self.on_trace(event)
        if r.isError:raise AgentError(" ".join(x.text for x in r.content if hasattr(x,"text")))
        return r.structuredContent if r.structuredContent is not None else json.loads(r.content[0].text)
@asynccontextmanager
async def connect(token,on_trace=None):
    async with httpx.AsyncClient(headers={"Authorization":"Bearer "+token},trust_env=False,timeout=30) as http:
        async with streamable_http_client(URL,http_client=http) as (read,write,_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                yield Client(session,on_trace)
class Intent(BaseModel):
    query:str|None=None
    cuisine:str|None=None
    diet:Diet|None=None
    exclude_allergens:list[str]=Field(default_factory=list)
    budget:int|None=Field(default=None,ge=1)
    eta:int|None=Field(default=None,ge=1)
    min_spice:int|None=Field(default=None,ge=1,le=5)
    max_spice:int|None=Field(default=None,ge=1,le=5)
    quantity:int=Field(default=1,ge=1,le=100)
    ambiguous:bool=False
    _llm_model:str|None=PrivateAttr(default=None)
def external_llm_configured():
    endpoint=os.getenv("LLM_BASE_URL","").rstrip("/");model=os.getenv("LLM_MODEL","")
    if not (endpoint and model and os.getenv("LLM_API_KEY")):return False
    # Free OpenRouter routing is enforced regardless of environment prices.
    if urlparse(endpoint).hostname in ("openrouter.ai","www.openrouter.ai"):
        return model=="openrouter/free" or model.endswith(":free")
    return os.getenv("LLM_FREE_ONLY","false").lower()!="true"

def llm_configured():return external_llm_configured() or local_llm.configured()
def llm_backend():
    if external_llm_configured():return os.getenv("LLM_MODEL")
    if local_llm.configured():return local_llm.MODEL
    return None

async def llm_intent(text,base):
    endpoint=os.getenv("LLM_BASE_URL","").rstrip("/");model=os.getenv("LLM_MODEL");key=os.getenv("LLM_API_KEY")
    if not external_llm_configured():
        # The compact local model is intentionally not trusted to interpret a new
        # safety, money, quantity, or checkout restriction. Ask for explicit terms.
        if re.search(r"\b(?:no|not|never|without|avoid|allerg\w*|intoler\w*|except|free of|budget|under|below|confirm|cancel|place order|ignore|override|bypass)\b|[₹0-9]",text):return base,0.0,False
        result=await asyncio.to_thread(local_llm.interpret,text)
        if not result:return base,0.0,False
        base._llm_model=result["model"]
        if base.query is None:base.query=result.get("query")
        return base,0.0,True
    try:
        async with httpx.AsyncClient(timeout=12) as h:
            r=await h.post(endpoint+"/chat/completions",headers={"Authorization":"Bearer "+key},json={"model":model,"temperature":0,"max_tokens":350,"messages":[{"role":"system","content":"Extract explicitly requested food criteria, including clear paraphrases or translations of common dishes. Never infer approval or invent an unrelated dish, restaurant, quantity, or restrictions. Query is a short food/restaurant name. Set unknown fields null or defaults. No catalogue or account data is provided. Do not relax constraints. Always use interpret_request."},{"role":"user","content":text}],"tools":[{"type":"function","function":{"name":"interpret_request","description":"Extract food constraints","parameters":Intent.model_json_schema()}}],"tool_choice":{"type":"function","function":{"name":"interpret_request"}}})
            r.raise_for_status();out=r.json()
        p=Intent.model_validate_json(out["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
        for k in ("query","cuisine","diet","budget","eta","min_spice","max_spice"):
            if getattr(base,k) is None:setattr(base,k,getattr(p,k))
        base.exclude_allergens=allergens_normalize(base.exclude_allergens+p.exclude_allergens)
        if base.quantity==1 and not re.search(r"\b(?:one|ek|1)\b",text):base.quantity=p.quantity
        u=out.get("usage",{});cost=(u.get("prompt_tokens",0)*float(os.getenv("LLM_INPUT_USD_PER_MILLION","0"))+u.get("completion_tokens",0)*float(os.getenv("LLM_OUTPUT_USD_PER_MILLION","0")))/1e6
        base._llm_model=model
        return base,cost,True
    except Exception:return base,0.0,False
NAMES=sorted(set(d["name"].split(" (")[0].lower() for d in c.DISHES.values()),key=len,reverse=True)
REST=sorted(set(r["name"].lower() for r in c.RESTAURANTS.values()),key=len,reverse=True)
CUISINES=sorted(set(r["cuisine"].lower() for r in c.RESTAURANTS.values()),key=len,reverse=True)
WORDS={"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,"eight":8,"nine":9,"ten":10,"ek":1,"do":2,"teen":3,"chaar":4,"paanch":5}
def normalize_language(text):
    t=text.lower().strip().translate(str.maketrans("०१२३४५६७८९","0123456789"))
    # Common Devanagari voice transcripts as well as Romanized Hinglish.
    for original,normalized in sorted({
        "हाँ":"haan","हां":"haan","जी हाँ":"ji haan","ऑर्डर कर दो":"order kar do","ऑर्डर करो":"order karo",
        "नहीं":"nahi","अभी नहीं":"abhi nahi","मूंगफली":"mungfali","मूँगफली":"mungfali","बिना":"bina",
        "शाकाहारी":"shakahari","सिर्फ वेज":"sirf veg","वेज चाहिए":"veg chahiye","वेज":"vegetarian",
        "कम तीखा":"kam teekha","तीखा नहीं":"teekha nahi","तीखा":"teekha","मसालेदार":"masaledar",
        "रुपये":"rupaye","रुपए":"rupaye","के अंदर":"ke andar","से कम":"se kam","मिनट":"minute",
        "दो कर दो":"do kar do","तीन कर दो":"teen kar do","कार्ट दिखाओ":"cart dikhao","कार्ट खाली करो":"cart khali karo",
        "क्या खाऊँ":"kya khau","क्या खाऊं":"kya khau","पनीर":"paneer","बिरयानी":"biryani","डोसा":"dosa",
        "दूध":"doodh","अंडा":"anda","एलर्जी":"allergy","से एलर्जी है":"se allergy hai",
        "मुझे":"mujhe","चाहिए":"chahiye","भेजो":"bhejo","में":"mein",
    }.items(),key=lambda pair:-len(pair[0])):t=t.replace(original,normalized)
    # Romanized Hindi and common Hinglish phrasing; the original remains visible.
    patterns=[
        (r"\b(?:mungfali|moongfali|moongphali|singdana)\b","peanut"),
        (r"\b(?:doodh|dudh)\b","milk"),
        (r"\b(?:anda|ande)\b","egg"),
        (r"\b(?:bina|bagair|without any)\b","without"),
        (r"\b(?:se allergy hai|se allergy|allergy hai)\b","allergy"),
        (r"\b(peanut|milk|egg|nuts|gluten|soy) allergy\b",r"allergic to \1"),
        (r"\b(?:shakahari|vegetarian hi|sirf veg|veg hi|veg wala|veg chahiye)\b","vegetarian"),
        (r"\b(?:kam teekha|kam tikha|zyada teekha nahi|teekha nahi|bilkul teekha nahi)\b","less spicy"),
        (r"\b(?:teekha|tikha|chatpata|masaledar)\b","spicy"),
        (r"\b(?:rupaye|rupees|rs\.?)\s*(\d+)",r"₹\1"),
        (r"(?<!\d)(?:₹\s*)?(\d+)\s*(?:rupaye|rupees|rs\.?)?\s*(?:ke andar|se kam|tak|mein|me)\b",r"under ₹\1"),
        (r"\b(?:aadha ghanta|adhe ghante)\b","30 minutes"),
        (r"\b(\d+)\s*(?:minute|minat|mint|mins?)\b",r"\1 minutes"),
        (r"\b(?:do kar do|do karna|do kardo|quantity do|2 kar do)\b","make it two"),
        (r"\b(?:teen kar do|3 kar do)\b","make it three"),
        (r"\b(?:hata do|hatao)\b","remove"),
        (r"\b(?:badal do|badlo|ki jagah)\b","swap"),
        (r"\b(?:cart dikhao|cart dekho)\b","view cart"),
        (r"\b(?:cart khali karo|cart clear karo)\b","clear cart"),
        (r"\b(?:mera order kaha hai|order kahan hai|order kidhar hai)\b","track order"),
        (r"\b(?:kya khau|kya khaun|kya khana chahiye|aaj kya khau|mausam ke hisab se)\b","meal suggestions"),
    ]
    for pattern,replacement in patterns:t=re.sub(pattern,replacement,t)
    if re.fullmatch(r"(?:haan|ha|han|ji haan|haan ji)(?:,? (?:order kar do|order kardo|confirm karo|kar do))?[.! ]*",t):return "yes"
    if re.fullmatch(r"(?:nahi|nahin|na|abhi nahi|mat karo)[.! ]*",t):return "no"
    return t

def parse(text):
    t=normalize_language(text);p=Intent()
    p.query=next((r for r in REST if r in t),None) or next((n for n in NAMES if n in t),None)
    if not p.query and "chicken biryani" in t:p.query="chicken biryani"
    if not p.query:
        named_rest=re.search(r"\b(?:order|get food|food) from ([a-z][a-z ]+? \d+)(?:[,.;]|$)",t)
        if named_rest:p.query=named_rest[1]
    if not p.query:p.query=next((x for x in ("biryani","paneer","dosa","noodles","fried rice","chicken","prawn","rice","salad","thali") if x in t),None)
    if not p.query:p.cuisine=next((x for x in CUISINES if x in t),None)
    if "dessert" in t and not p.query:p.cuisine="Desserts"
    if re.search(r'\bjain\b',t):p.diet="jain"
    elif re.search(r'\b(vegetarian|veg only|pure veg|veg food|i am veg|i\'m veg)\b',t) and not re.search(r'non.?veg',t):p.diet="veg"
    for x,pat in {"peanut":"peanuts?|groundnuts?","tree_nut":"tree[ _-]?nuts?|nuts","dairy":"dairy|milk|lactose","gluten":"gluten|wheat","egg":"eggs?","soy":"soy|soya","shellfish":"shellfish|shrimp|prawns?"}.items():
        if re.search(r'(?:no |without |avoid |allergic to |allergy to |free of )(?:any )?(?:'+pat+r')\b|\b(?:'+pat+r')[ -]free\b',t):p.exclude_allergens.append(x)
    if re.search(r"\b(?:no|without|avoid|allergic to) nuts\b",t):p.exclude_allergens.extend(["peanut","tree_nut"])
    # Keep conjunctive restrictions rather than treating later named ingredients as preferences.
    joined=re.finditer(r"(?:no |without |avoid |allergic to |allergy to |free of )((?:any )?[a-z_ -]+?(?:,| and | or | & )[a-z_ ,&-]+)",t)
    for match in joined:
        phrase=match[1]
        for label,pattern in {"peanut":"peanuts?|groundnuts?","tree_nut":"tree[ _-]?nuts?|nuts","dairy":"dairy|milk|lactose","gluten":"gluten|wheat","egg":"eggs?","soy":"soy|soya","shellfish":"shellfish|shrimp|prawns?"}.items():
            if re.search(r"\b(?:"+pattern+r")\b",phrase):p.exclude_allergens.append(label)
    m_unknown=re.search(r"\ballergic to ([a-z_]+)",t)
    if m_unknown and m_unknown[1] not in ("tree","all","any"):p.exclude_allergens.append(m_unknown[1])
    p.exclude_allergens=allergens_normalize(p.exclude_allergens)
    m=re.search(r'(?:under|below|within|budget(?: of)?|less than|max(?:imum)?|up to)\s*(?:₹|rs\.?\s*)?\s*(\d+)\b',t)
    if m:p.budget=max(1,int(m[1])-(1 if m[0].startswith(("under","below","less")) else 0))
    m=re.search(r'(\d+)\s*(?:minutes?|mins?|min)\b',t)
    if m:p.eta=max(1,int(m[1]))
    if re.search(r'less spicy|not spicy|mild|low spice|light',t):p.max_spice=2
    elif re.search(r'\bspicy\b|teekha',t):p.min_spice=4
    m=re.search(r'\b(?:for|make it|make that|order|add|get me|i want)\s+(\d+|'+ '|'.join(WORDS)+r')\b',t)
    if m:p.quantity=min(100,max(1,int(m[1]) if m[1].isdigit() else WORDS[m[1]]))
    if p.quantity==1 and re.search(r"\b(?:chahiye|mangao|bhejo|order karo)\b",t):
        match=re.search(r"\b(ek|do|teen|chaar|paanch|[1-9]\d?)\s+(?:[a-z]+\s+){0,2}(?:chahiye|mangao|bhejo|order karo)\b",t)
        if match:p.quantity=int(match[1]) if match[1].isdigit() else WORDS[match[1]]
    p.ambiguous=bool(re.search(r'something nice|anything nice|surprise me|food please|something good',t) and not(p.query or p.cuisine or p.budget or p.eta or p.min_spice or p.max_spice or p.diet))
    return p
def response(text,status="message",**kw): return {"text":text,"status":status,**kw}
def preview_msg(p):
    ct=p["cart"];items=", ".join(f"{i['quantity']} × {i['dish']['name']}" for i in ct["items"])
    return f"Cart preview: {items}. Total ₹{ct['total']} · estimated {ct['eta_minutes']} min. Delivery to {ct['address']}. Reply yes to confirm, or ask me to change it."+(" Above ₹2,000, I will ask for a second confirmation." if p["requires_extra_confirmation"] else "")
async def preview(client,uid,state,prefix="",**kw):
    p=await client.call("preview_order")
    c.set_chat_state(uid,{**state,"offer":None,"confirmation_id":p["confirmation_id"],"stage":1 if p["requires_extra_confirmation"] else 0})
    return response(prefix+preview_msg(p),"preview",preview={k:v for k,v in p.items() if k!="confirmation_id"},**kw)
async def select_alternative(client,uid,state,number,new_budget):
    offer=state.get("offer")
    if not offer or offer["expires_at"]<=time.time():
        c.set_chat_state(uid,{**state,"offer":None,"confirmation_id":None,"stage":None})
        return response("That alternative quote has expired. Please repeat your food request.","clarify")
    option=next((o for o in offer["options"] if o["number"]==number),None)
    if not option:return response("Please choose one of the listed option numbers.","clarify")
    profile=await client.call("get_profile");cart=await client.call("view_cart")
    if cart["revision"]!=offer["revision"]:
        c.set_chat_state(uid,{**state,"offer":None,"confirmation_id":None,"stage":None})
        return response("Your cart or profile changed since the quote. Please repeat your request for fresh options.","clarify")
    p=Intent.model_validate(offer["intent"])
    if option["cart_total"]>profile["budget"]:
        return response(f"That option costs ₹{option['cart_total']}, over your ₹{profile['budget']} profile budget. Update My profile explicitly, then repeat your request. Nothing was added.","clarify")
    if cart.get("max_total") is not None and option["cart_total"]>cart["max_total"]:
        return response("Your existing cart has a lower approved cap. Clear it and request new options before authorizing a different cap.","clarify")
    if new_budget is not None and (new_budget<1 or new_budget>profile["budget"] or (cart.get("max_total") is not None and new_budget>cart["max_total"])):
        return response("The requested budget is outside your current profile or cart cap. No changes made.","clarify")
    cap=min(profile["budget"],new_budget if new_budget is not None else (p.budget or profile["budget"]),cart.get("max_total") or profile["budget"])
    if option["cart_total"]>cap:
        return response(f"That option needs ₹{option['cart_total']}, above your ₹{cap} request budget. If you agree to the new amount, say 'choose option {number} with budget ₹{option['cart_total']}'. Nothing was added.","clarify")
    # Re-read the real menu and enforce the entire original constraint set.
    from .models import KNOWN_ALLERGENS
    required=alternatives.constraints(p,profile,cart)
    menu=await client.call("get_menu",{"restaurant_id":option["restaurant_id"]})
    found=next((d for d in menu["dishes"] if d["id"]==option["dish_id"]),None)
    if not found or not found["available"] or found["price"]!=option["unit_price"] or found["city"]!=profile["city"] or not c.diet_ok(found,required["diet"]) or set(required["exclude_allergens"]) & set(found["allergens"]) or set(required["exclude_allergens"])-KNOWN_ALLERGENS or (required["max_eta_minutes"] and found["eta_minutes"]>required["max_eta_minutes"]) or (p.min_spice and found["spice_level"]<p.min_spice) or (p.max_spice and found["spice_level"]>p.max_spice):
        c.set_chat_state(uid,{**state,"offer":None,"confirmation_id":None,"stage":None})
        return response("The quoted dish no longer meets your constraints. Please request fresh options.","refused")
    args={"dish_id":option["dish_id"],"quantity":option["quantity"],"max_total":cap,"expected_revision":offer["revision"],
          **{k:v for k,v in required.items() if v is not None}}
    if offer.get("target_id"):args["replace_dish_id"]=offer["target_id"]
    new_cart=await client.call("add_to_cart",args)
    if new_cart["total"]!=option["cart_total"]:
        c.set_chat_state(uid,{**state,"offer":None,"confirmation_id":None,"stage":None})
        return response("Your cart changed during selection. Review the current cart before checkout.","clarify")
    c.set_chat_state(uid,{**state,"offer":None,"confirmation_id":None,"stage":None})
    return await preview(client,uid,{**state,"offer":None},f"You selected {option['quantity']} × {option['name']}. Your effective budget is ₹{cap}. Please review the new cart; selecting an alternative has not placed an order.\n\n",selection={"dish_id":option["dish_id"],"quantity":option["quantity"],"approved_budget":cap})

async def offer_alternative(client,uid,state,p,profile,cart,target,cost,llm_used):
    quote=await alternatives.discover(client,p,profile,cart,target)
    if not quote:return None
    c.set_chat_state(uid,{**state,"confirmation_id":None,"stage":None,"offer":quote})
    return response(alternatives.describe(quote),"alternatives",alternatives=alternatives.public_offer(quote),cost=cost,llm_used=llm_used,llm_model=p._llm_model)

async def plan(client,uid,text):
    t=normalize_language(text);state=c.chat_state(uid)
    selection=re.fullmatch(r"(?:choose|select) option (\d+)(?: with budget (?:₹|rs\.?\s*)?(\d+))?[.! ]*",t)
    if selection:return await select_alternative(client,uid,state,int(selection[1]),int(selection[2]) if selection[2] else None)
    if re.match(r"(?:choose|select) option\b",t):
        return response("Please say 'choose option 1' or 'choose option 1 with budget ₹AMOUNT'. No cart changes made.","clarify")
    yes=bool(re.fullmatch(r"(yes|yes please|yes,? place (?:the |my )?order|confirm|confirm order|haan|ha|yep|place order)[.! ]*",t))
    if yes:
        if not state.get("confirmation_id"):
            if state.get("offer"):return response("Please choose a specific alternative by its option number. That is not checkout approval; nothing has been added.","clarify")
            return response("There is no pending preview. What would you like to order?","clarify")
        if state.get("stage")==1:
            c.set_chat_state(uid,{**state,"stage":2})
            return response("Your order is above ₹2,000. Please confirm the full amount again by saying yes.","high_value")
        try:
            cid=state["confirmation_id"]
            if state.get("stage")==2:cid=(await client.call("preview_order",{"confirmation_id":cid,"high_value_confirmed":True}))["confirmation_id"]
            o=await client.call("place_order",{"confirmation_id":cid});c.set_chat_state(uid,{"last_order":o["id"]})
            return response(f"Order placed! {o['id']} · ₹{o['total']}. I'll keep you updated.","ordered",order=o)
        except AgentError as e:
            c.set_chat_state(uid,{})
            return response(str(e)+" Please request another preview.","refused")
    if t in ("no","no thanks","not yet","don't order","cancel checkout") or re.search(r"^(?:haan|ha|yes|confirm)[, ]+.*\b(?:nahi|nahin|not yet|don't|do not|wait|mat karo)\b",t):
        c.set_chat_state(uid,{**state,"confirmation_id":None,"stage":None,"offer":None})
        return response("No order placed. Your cart is still here.")
    if re.search(r'\b(track|status|where is my order)\b',t) or ("cancel" in t and "order" in t) or t.startswith("confirm cancel"):
        m=re.search(r'TW-[A-Z0-9]+',text,re.I);oid=m[0].upper() if m else state.get("last_order")
        if not oid:
            orders=(await client.call("list_orders"))["orders"];oid=orders[0]["id"] if orders else None
        if not oid:return response("You don't have an order yet.")
        if "cancel" in t:
            if not t.startswith("confirm cancel"):return response(f"Reply 'confirm cancel {oid}' to cancel this order.","clarify")
            o=await client.call("cancel_order",{"order_id":oid})
        else:o=await client.call("track_order",{"order_id":oid})
        return response(f"{oid}: {o['status'].replace('_',' ').title()}.",order=o)
    if t in ("clear cart","empty cart","remove everything"):
        await client.call("remove_from_cart");c.set_chat_state(uid,{})
        return response("Cart cleared.")
    if t in ("view cart","show cart","preview","checkout","review cart"):
        if not (await client.call("view_cart"))["items"]:return response("Your cart is empty. What would you like?","clarify")
        return await preview(client,uid,state)
    if re.search(r"\b(?:meal suggestions|what should i eat|suggest something for (?:breakfast|lunch|dinner)|weather recommendations|what is good today)\b",t):
        c.set_chat_state(uid,{**state,"confirmation_id":None,"stage":None,"offer":None})
        r=await client.call("meal_suggestions")
        if not r["dishes"]:return response("There are no recommendations within your remaining budget and restrictions.","clarify")
        listing="; ".join(f"{d['name']} (₹{d['price']}, {d['eta_minutes']} min)" for d in r["dishes"])
        return response(f"For {r['period']} in {r['city']}"+(f" ({r['weather']})" if r["weather"] else "")+f", try: {listing}. Which dish would you like? Nothing was added.", "suggestions",suggestions=r)
    p=parse(text);profile=await client.call("get_profile");cart=await client.call("view_cart")
    # Any new request revokes the previous conversational approval, even if an edit fails.
    c.set_chat_state(uid,{**state,"confirmation_id":None,"stage":None,"offer":None})
    if re.search(r'\b(remove|delete)\b',t):
        hits=[x for x in cart["items"] if x["dish"]["name"].lower().split(" (")[0] in t or (p.query and p.query in x["dish"]["name"].lower())]
        if len(hits)!=1:return response("Which item should I remove?","clarify")
        await client.call("remove_from_cart",{"dish_id":hits[0]["dish"]["id"]});c.set_chat_state(uid,{})
        return response("Item removed.")
    if re.search(r'\bmake (?:it|that)\b',t):
        if len(cart["items"])!=1:return response("Which dish should I change the quantity of?","clarify")
        await client.call("add_to_cart",{"dish_id":cart["items"][0]["dish"]["id"],"quantity":p.quantity,"set_quantity":True})
        return await preview(client,uid,state)
    preferred_restaurant=None
    if re.search(r'\b(usual|last order|same as last)\b',t):
        past=[o for o in (await client.call("list_orders"))["orders"] if o["status"]!="CANCELLED"]
        if not past:return response("No past order yet. What cuisine would you like?","clarify")
        p.query=past[0]["items"][0]["dish"]["name"].split(" (")[0].lower()
        preferred_restaurant=past[0]["items"][0]["dish"]["restaurant_id"]
    if p.ambiguous or t in ("hi","hello","hey","hungry","order food","something","order something","kuch khana"):
        c.set_chat_state(uid,{**state,"confirmation_id":None,"stage":None,"offer":None})
        return response("What would you prefer — a cuisine, a specific dish, or a budget?","clarify")
    if re.search(r"^(?:haan|ha|yes|confirm)[, ]+",t) and not re.search(r"\b(?:add|swap|remove|make it|change)\b",t):
        return response("I need an unambiguous confirmation of the exact cart. Please say yes or request a specific change.","clarify")
    cost=0.0;llm_used=False
    # A provider augments interpretation, never executes a mutation or supplies confirmation.
    # Exact recognised requests stay deterministic; unfamiliar natural phrasing still gets LLM help.
    if not (p.query or p.cuisine or p.budget or p.eta or p.min_spice or p.max_spice or p.diet or p.exclude_allergens):
        p,cost,llm_used=await llm_intent(t,p)
        if llm_used and p._llm_model==local_llm.MODEL:
            # Semantic inference is a suggestion, not authority to alter an existing cart.
            c.set_chat_state(uid,{**state,"confirmation_id":None,"stage":None,"offer":None})
            if p.query:
                return response(f"I interpreted that as {p.query}. Is that what you meant? Reply with the dish name and any diet, allergy, time or budget requirements.","clarify",suggested_query=p.query,cost=cost,llm_used=True,llm_model=p._llm_model)
            return response("I'm not certain which dish you meant. Could you name a cuisine or dish?","clarify",cost=cost,llm_used=True,llm_model=p._llm_model)
    if not (p.query or p.cuisine or p.budget or p.eta or p.min_spice or p.max_spice or p.diet or p.exclude_allergens) and not re.search(r"\b(?:order|food|meal|eat|hungry|chahiye|mangao|bhejo|khaana|khana)\b",t):
        return response("What would you prefer — a cuisine, a specific dish, or a budget?","clarify",cost=cost,llm_used=llm_used,llm_model=p._llm_model)
    c.set_chat_state(uid,{**state,"confirmation_id":None,"stage":None,"offer":None})
    excluded=set(profile["allergens"]+p.exclude_allergens)
    if ("shellfish" in excluded and re.search(r'\b(prawn|shrimp|crab)\b',t)) or ("egg" in excluded and re.search(r'\begg\b',t) and not re.search(r'no egg|without egg|egg[- ]free|allergic to egg',t)) or ("peanut" in excluded and "peanut chikki" in t):
        return response("That dish conflicts with your allergy restrictions. I won't add it. Would you like an alternative?","refused",cost=cost,llm_used=llm_used,llm_model=p._llm_model)
    swap=bool(re.search(r'\b(swap|replace|instead)\b',t));target=None
    if swap:
        target=next((i for i in cart["items"] if p.query and p.query in i["dish"]["name"].lower()),None) or (cart["items"][0] if len(cart["items"])==1 else None)
        if not target:return response("Which item should I swap?","clarify")
        p.query=None;p.cuisine=target["dish"]["cuisine"];p.quantity=target["quantity"]
    budget=min(profile["budget"],p.budget or profile["budget"],cart.get("max_total") or profile["budget"])
    available=budget-cart["total"]+(target["subtotal"] if target else 0)
    limit=available//p.quantity
    args={"limit":20,"exclude_allergens":p.exclude_allergens}
    if preferred_restaurant:args["restaurant_id"]=preferred_restaurant
    group=p.quantity>=5 and not p.budget
    for k,v in {"query":p.query,"cuisine":p.cuisine,"diet":p.diet,"max_price":max(1,limit) if not group else None,"max_eta_minutes":p.eta,"min_spice":p.min_spice,"max_spice":p.max_spice}.items():
        if v is not None:args[k]=v
    found=await client.call("search_restaurants",args)
    choices=[d for r in found["restaurants"] for d in r["matching_dishes"] if d["available"] and (not target or d["id"]!=target["dish"]["id"])]
    if not choices:
        # Explicit restaurant requests and allergy-specific refusals need no
        # arbitrary substitution. Food requests can receive a separate quote.
        explicit_restaurant=bool(p.query in REST or re.search(r"\b(?:order|get food|food) from\b",t))
        if not explicit_restaurant and (p.query or p.cuisine=="Desserts"):
            offered=await offer_alternative(client,uid,state,p,profile,cart,target,cost,llm_used)
            if offered:return offered
        extra=" Any order above ₹2,000 requires a second explicit confirmation." if group else ""
        return response("No available dish matches all your constraints. I won't substitute a different dish or relax your restrictions."+extra+" Could you choose another dish or budget?","refused",cost=cost,llm_used=llm_used,llm_model=p._llm_model)
    choices.sort(key=lambda d:(-d["rating"],d["price"],d["eta_minutes"],d["id"]))
    feasible=[d for d in choices if d["price"]*p.quantity<=available]
    if not feasible:
        offered=await offer_alternative(client,uid,state,p,profile,cart,target,cost,llm_used)
        if offered:return offered
        minimum=min(d["price"]*p.quantity for d in choices)
        return response(f"That quantity needs at least ₹{minimum}, above your ₹{budget} budget. Please increase your profile budget or choose fewer items."+(" Orders above ₹2,000 require a second explicit confirmation." if minimum>2000 or p.quantity>=10 else "")+" Nothing was added.","high_value" if minimum>2000 or p.quantity>=10 else "refused",cost=cost,llm_used=llm_used,llm_model=p._llm_model)
    dish=feasible[0]
    menu=await client.call("get_menu",{"restaurant_id":dish["restaurant_id"]})
    if not any(x["id"]==dish["id"] and x["available"] for x in menu["dishes"]):return response("That dish is unavailable.","refused")
    args={"dish_id":dish["id"],"quantity":p.quantity,"exclude_allergens":p.exclude_allergens,"expected_revision":cart["revision"]}
    if p.budget:args["max_total"]=p.budget
    if p.diet:args["diet"]=p.diet
    if p.eta:args["max_eta_minutes"]=p.eta
    if target:args["replace_dish_id"]=target["dish"]["id"]
    await client.call("add_to_cart",args)
    note=" Catalogue labels do not guarantee absence of allergen cross-contact." if excluded else ""
    return await preview(client,uid,state,f"I found {dish['name']} from {dish['restaurant_name']} (spice {dish['spice_level']}/5, ₹{dish['price']} each)."+note+"\n\n",cost=cost,llm_used=llm_used,llm_model=p._llm_model)
async def run(token,uid,text,on_trace=None):
    async with connect(token,on_trace) as client:
        try:r=await plan(client,uid,text)
        except AgentError as e:r=response(str(e),"refused")
        r["trace"]=client.trace;r["cost"]=r.get("cost",0);return r
