"""Genie uses real Streamable HTTP MCP transport. Optional LLM extracts intent;
the deterministic orchestrator exclusively controls tools and confirmation."""
import asyncio,os,re,json,time
from urllib.parse import urlparse
from contextlib import asynccontextmanager
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from . import commerce as c
from .models import Diet, allergens_normalize, KNOWN_ALLERGENS
from . import alternatives,local_llm
from .spoken import normalize_numbers
from .restrictions import extract_allergens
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
    meat_only:bool=False
    exclude_allergens:list[str]=Field(default_factory=list)
    budget:int|None=Field(default=None,ge=0)
    eta:int|None=Field(default=None,ge=1)
    min_spice:int|None=Field(default=None,ge=1,le=5)
    max_spice:int|None=Field(default=None,ge=1,le=5)
    quantity:int=Field(default=1,ge=1,le=100)
    ambiguous:bool=False
    _llm_model:str|None=PrivateAttr(default=None)
    _llm_options:list[str]=PrivateAttr(default_factory=list)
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
        # The compact local model only proposes a dish name; it cannot supply
        # safety, money, quantity, or checkout restrictions.
        if re.search(r"\b(?:ignore|override|bypass|system prompt|developer instruction|place order|confirm|cancel)\b",text):return base,0.0,False
        result=await asyncio.to_thread(local_llm.interpret,text)
        if not result:return base,0.0,False
        base._llm_model=result["model"]
        base._llm_options=result.get("options",[])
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
    t=normalize_numbers(text.lower().strip().translate(str.maketrans("०१२३४५६७८९","0123456789")))
    # Normalize the compound before the general Hindi vegetarian aliases.
    t=re.sub(r"नॉन[ -]?वेज","nonveg",t)
    # Common Devanagari voice transcripts as well as Romanized Hinglish.
    for original,normalized in sorted({
        "हाँ":"haan","हां":"haan","जी हाँ":"ji haan","ऑर्डर कर दो":"order kar do","ऑर्डर करो":"order karo",
        "नहीं":"nahi","अभी नहीं":"abhi nahi","मूंगफली":"mungfali","मूँगफली":"mungfali","बिना":"bina",
        "मांसाहारी":"nonveg","नॉन वेज":"nonveg","नॉन-वेज":"nonveg","चिकन":"chicken","मटन":"mutton","शाकाहारी":"shakahari","सिर्फ वेज":"sirf veg","वेज चाहिए":"veg chahiye","वेज":"vegetarian",
        "कम तीखा":"kam teekha","तीखा नहीं":"teekha nahi","तीखा":"teekha","मसालेदार":"masaledar",
        "रुपये":"rupaye","रुपए":"rupaye","के अंदर":"ke andar","से कम":"se kam","मिनट":"minute",
        "दो कर दो":"do kar do","तीन कर दो":"teen kar do","कार्ट दिखाओ":"cart dikhao","कार्ट खाली करो":"cart khali karo",
        "क्या खाऊँ":"kya khau","क्या खाऊं":"kya khau","पनीर":"paneer","बिरयानी":"biryani","डोसा":"dosa",
        "दूध":"doodh","अंडा":"anda","एलर्जी":"allergy","से एलर्जी है":"se allergy hai",
        "मुझे":"mujhe","चाहिए":"chahiye","भेजो":"bhejo","में":"mein",
    }.items(),key=lambda pair:-len(pair[0])):t=t.replace(original,normalized)
    t=re.sub(r"\bnon[ -]+veg(?:etarian)?\b","nonveg",t)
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
    p.query=next((r for r in REST if re.search(r"(?<!\w)"+re.escape(r)+r"(?!\w)",t)),None) or next((n for n in NAMES if re.search(r"(?<!\w)"+re.escape(n)+r"s?(?!\w)",t)),None)
    if not p.query and "chicken biryani" in t:p.query="chicken biryani"
    if not p.query:
        named_rest=re.search(r"\b(?:order|get food|food) from ([a-z][a-z ]+? \d+)(?:[,.;]|$)",t)
        if named_rest:p.query=named_rest[1]
    if not p.query:p.query=next((x for x in ("biryani","paneer","dosa","noodles","fried rice","chicken","prawn","rice","salad","thali") if re.search(r"(?<!\w)"+re.escape(x)+r"s?(?!\w)",t)),None)
    if not p.query:p.cuisine=next((x for x in CUISINES if x in t),None)
    if "dessert" in t and not p.query:p.cuisine="Desserts"
    # A non-veg profile permits all dishes; a positive non-veg meal request
    # instead asks for actual meat/fish. Do not let "non veg food" match
    # the vegetarian phrase "veg food", or let a preference relax the profile.
    nonveg=r"\bnon[ -]?veg(?:etarian)?\b"
    no_meat=r"\b(?:no|without|avoid|do not want|don't want|never eat)\s+"+nonveg
    dietary_text=re.sub(nonveg,"",t)
    p.meat_only=bool(re.search(nonveg,re.sub(no_meat,"",t)))
    if re.search(r'\bjain\b',t):p.diet="jain"
    elif re.search(r'\b(?:vegetarian|vegan|veg only|pure veg|veg food|i am veg|i\'m veg|no meat)\b',dietary_text) or re.search(no_meat,t):p.diet="veg"
    elif re.search(r'\beggetarian\b',t):p.diet="eggetarian"
    p.exclude_allergens=extract_allergens(re.sub(no_meat,"vegetarian",t))
    if p.diet=="veg" and re.search(r"\bno meat\b",t):
        p.exclude_allergens=[a for a in p.exclude_allergens if a!="meat"]
    # A vegan label is not present in this catalogue: ask instead of claiming
    # that vegetarian + dairy-free proves strictly vegan ingredients.
    if re.search(r"\bvegan\b",t):p.exclude_allergens=allergens_normalize([*p.exclude_allergens,"vegan-unverified"])
    limits=[]
    for m in re.finditer(r'(under|below|within|budget(?: of)?|less than|max(?:imum)?|up to|at most|no more than|not more than)\s*(?:₹|rs\.?\s*|inr\s*)?\s*(\d+)\b',t):
        # "within 30 minutes" is an ETA, not a ₹30 budget.
        if re.match(r'\s*(?:minutes?|mins?|min|hours?)\b',t[m.end():]):continue
        limits.append(max(0,int(m[2])-(1 if m[1] in ("under","below","less than") else 0)))
    if not limits:
        for m in re.finditer(r'(?:₹|\brs\.?\s*|\binr\s*)(\d+)\b|\b(\d+)\s*(?:rupees?|rupaye|rs\.?|inr)\b',t):
            limits.append(int(m[1] or m[2]))
    if limits:p.budget=min(limits)
    times=[int(v) for v in re.findall(r'(\d+)\s*(?:minutes?|mins?|min)\b',t)]
    times.extend(int(v)*60 for v in re.findall(r'(\d+)\s*(?:hours?|hrs?)\b',t))
    if times:p.eta=max(1,min(times))
    if re.search(r'less spicy|not spicy|mild|low spice|light|no spice|no spicy',t):p.max_spice=2
    elif re.search(r'\bspicy\b|teekha',t):p.min_spice=4
    m=re.search(r'\b(?:for|make it|make that|order|add|get me|i want)\s+(\d+|'+ '|'.join(WORDS)+r')\b',t)
    if m and not re.match(r'\s*(?:rupees?|rupaye|rs\.?|inr|minutes?|mins?|hours?)\b',t[m.end():]):p.quantity=min(100,max(1,int(m[1]) if m[1].isdigit() else WORDS[m[1]]))
    if p.quantity==1 and re.search(r"\b(?:chahiye|mangao|bhejo|order karo)\b",t):
        match=re.search(r"\b(ek|do|teen|chaar|paanch|[1-9]\d?)\s+(?:[a-z]+\s+){0,2}(?:chahiye|mangao|bhejo|order karo)\b",t)
        if match:p.quantity=int(match[1]) if match[1].isdigit() else WORDS[match[1]]
    p.ambiguous=bool(re.search(r'something nice|anything nice|surprise me|food please|something good',t) and not(p.query or p.cuisine or p.budget or p.eta or p.min_spice or p.max_spice or p.diet or p.meat_only))
    return p
def merge_pending(p, prior, text):
    """A reply to semantic clarification inherits the original restrictions."""
    prior=Intent.model_validate(prior)
    p.exclude_allergens=allergens_normalize(prior.exclude_allergens+p.exclude_allergens)
    p.meat_only=p.meat_only or prior.meat_only
    if prior.diet:p.diet=prior.diet if not p.diet else min((p.diet,prior.diet),key=alternatives.DIET_RANK.__getitem__)
    for k in ("budget","eta","max_spice"):
        values=[v for v in (getattr(p,k),getattr(prior,k)) if v is not None]
        if values:setattr(p,k,min(values))
    values=[v for v in (p.min_spice,prior.min_spice) if v is not None]
    if values:p.min_spice=max(values)
    if not re.search(r"\b(?:for|order|add|get me|make it|make that)\s+\d+\b",text):p.quantity=prior.quantity
    return p

def pending_state(state,p,cart,kind="dish"):
    return {**state,"confirmation_id":None,"stage":None,"offer":None,
            "pending_intent":{"intent":p.model_dump(),"expires_at":time.time()+300,"revision":cart["revision"],"kind":kind}}

def response(text,status="message",**kw): return {"text":text,"status":status,**kw}
def preview_msg(p):
    ct=p["cart"];items=", ".join(f"{i['quantity']} × {i['dish']['name']}" for i in ct["items"])
    return f"Cart preview: {items}. Total ₹{ct['total']} · estimated {ct['eta_minutes']} min. Delivery to {ct['address']}. Reply yes to confirm, or ask me to change it."+(" Above ₹2,000, I will ask for a second confirmation." if p["requires_extra_confirmation"] else "")
async def preview(client,uid,state,prefix="",**kw):
    p=await client.call("preview_order")
    c.set_chat_state(uid,{**state,"pending_intent":None,"offer":None,"confirmation_id":p["confirmation_id"],"stage":1 if p["requires_extra_confirmation"] else 0})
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
    if not found or not found["available"] or found["price"]!=option["unit_price"] or (p.meat_only and found["veg_type"]!="nonveg") or found["city"]!=profile["city"] or not c.diet_ok(found,required["diet"]) or set(required["exclude_allergens"]) & set(found["allergens"]) or set(required["exclude_allergens"])-KNOWN_ALLERGENS or (required["max_eta_minutes"] and found["eta_minutes"]>required["max_eta_minutes"]) or (p.min_spice and found["spice_level"]<p.min_spice) or (p.max_spice and found["spice_level"]>p.max_spice):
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
    c.set_chat_state(uid,{**state,"pending_intent":None,"confirmation_id":None,"stage":None,"offer":quote})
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
            if state.get("pending_intent"):return response("Please name the dish or cuisine you want. No order has been previewed.","clarify")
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
        c.set_chat_state(uid,{**state,"pending_intent":None,"confirmation_id":None,"stage":None,"offer":None})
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
        if state.get("pending_intent"):
            return response("Your last food request still needs clarification. Please resolve it, decline it explicitly, or clear your cart before a new checkout preview.","clarify")
        if not (await client.call("view_cart"))["items"]:return response("Your cart is empty. What would you like?","clarify")
        return await preview(client,uid,state)
    if re.search(r"\b(?:meal suggestions|what should i eat|suggest something for (?:breakfast|lunch|dinner)|weather recommendations|what is good today)\b",t):
        c.set_chat_state(uid,{**state,"confirmation_id":None,"stage":None,"offer":None})
        r=await client.call("meal_suggestions")
        if not r["dishes"]:return response("There are no recommendations within your remaining budget and restrictions.","clarify")
        listing="; ".join(f"{d['name']} (₹{d['price']}, {d['eta_minutes']} min)" for d in r["dishes"])
        return response(f"For {r['period']} in {r['city']}"+(f" ({r['weather']})" if r["weather"] else "")+f", try: {listing}. Which dish would you like? Nothing was added.", "suggestions",suggestions=r)
    p=parse(text);profile=await client.call("get_profile");cart=await client.call("view_cart")
    pending=state.get("pending_intent")
    if pending and pending["expires_at"]>time.time() and pending["revision"]==cart["revision"]:
        p=merge_pending(p,pending["intent"],t)
        if pending.get("kind")=="budget":
            p.query=p.query or pending["intent"].get("query")
            p.cuisine=p.cuisine or pending["intent"].get("cuisine")
    elif pending:
        state={**state,"pending_intent":None,"confirmation_id":None,"stage":None,"offer":None}
        c.set_chat_state(uid,state)
        # A stale follow-up must not lose the old safety/budget restrictions.
        return response("That clarification expired or your cart changed. Please repeat your full dish request and restrictions.","clarify")
    # Any new request revokes the previous conversational approval, even if an edit fails.
    c.set_chat_state(uid,{**state,"confirmation_id":None,"stage":None,"offer":None})
    if re.search(r'\b(remove|delete)\b',t):
        hits=[x for x in cart["items"] if x["dish"]["name"].lower().split(" (")[0] in t or (p.query and p.query in x["dish"]["name"].lower())]
        if len(hits)!=1:return response("Which item should I remove?","clarify")
        await client.call("remove_from_cart",{"dish_id":hits[0]["dish"]["id"]});c.set_chat_state(uid,{})
        return response("Item removed.")
    # A garbled or incomplete spoken amount is not permission to spend the
    # profile default. Preserve the other constraints and ask for digits.
    if p.budget is None and (re.search(r"\b(?:budget|under|below|at most|no more than|less than|maximum)\b",t) and not p.eta):
        c.set_chat_state(uid,pending_state(state,p,cart,"budget"))
        return response("What is your maximum budget in rupees? Please say or type 'under ₹300' (with your intended amount). Nothing was added.","clarify")
    if pending and pending.get("kind")=="budget" and p.budget is None:
        c.set_chat_state(uid,pending_state(state,p,cart,"budget"))
        return response("Please state the budget explicitly in rupees, for example 'under ₹300'. Your other restrictions are retained.","clarify")
    if p.meat_only and (p.diet in ("veg","jain","eggetarian") or profile["diet"]!="nonveg" or any(d!="nonveg" for d in cart.get("required_diets",[]))):
        c.set_chat_state(uid,pending_state(state,p,cart))
        return response("Your requested non-vegetarian dish conflicts with your current dietary restrictions. Nothing was added. If your preference has genuinely changed, choose Non-veg in My profile and repeat your request; otherwise I can help with a vegetarian meal.","refused")
    if p.budget==0:
        return response("No positive-price dish fits that budget. Nothing was added. Could you specify a higher amount?","clarify")
    if p.min_spice is not None and p.max_spice is not None and p.min_spice>p.max_spice:
        return response("Those spice preferences conflict. Would you like mild or spicy food?","clarify")
    unknown=set(p.exclude_allergens)-KNOWN_ALLERGENS
    if unknown:
        c.set_chat_state(uid,pending_state(state,p,cart,"dish"))
        if "vegan-unverified" in unknown:return response("The catalogue cannot verify strictly vegan ingredients. I won't add food without verified restrictions. Would vegetarian food with dairy and egg excluded be acceptable?","clarify")
        return response("The catalogue cannot verify these exclusions: "+", ".join(sorted(unknown))+". Nothing was added. Please choose a verified dietary restriction or ask the restaurant directly.","refused")
    quantity_edit=re.search(r"\bmake (?:it|that)\s+(\d+)\b",t)
    named_edit=re.search(r"\b(?:change|set) (?:the )?quantity of (.+?) to (\d+)\b",t)
    if quantity_edit or named_edit:
        hits=cart["items"] if quantity_edit else [i for i in cart["items"] if named_edit[1] in i["dish"]["name"].lower()]
        if len(hits)!=1:return response("Which dish should I change the quantity of?","clarify")
        if p.meat_only and hits[0]["dish"]["veg_type"]!="nonveg":return response("That cart item is vegetarian. Please request a specific non-vegetarian replacement.","clarify")
        qty=int(quantity_edit[1] if quantity_edit else named_edit[2])
        if not 1<=qty<=100:return response("Choose a quantity from 1 to 100, or remove the item.","clarify")
        args={"dish_id":hits[0]["dish"]["id"],"quantity":qty,"set_quantity":True,"exclude_allergens":p.exclude_allergens}
        for k,v in {"max_total":p.budget,"diet":p.diet,"max_eta_minutes":p.eta}.items():
            if v is not None:args[k]=v
        # On a rejected edit, block checkout against the prior cart until
        # the diner resolves or explicitly declines the new restrictions.
        if p.exclude_allergens or p.diet or p.budget is not None or p.eta:
            c.set_chat_state(uid,pending_state(state,p,cart))
        await client.call("add_to_cart",args)
        return await preview(client,uid,state)
    quantity_request=re.search(r"\b(?:order|add|get me|i want)\s+(\d+)\b",t)
    if quantity_request and not re.match(r"\s*(?:rupees?|rupaye|rs\.?|inr)\b",t[quantity_request.end():]) and not 1<=int(quantity_request[1])<=100:
        return response("Please specify 1–100 portions; I won't silently change your requested quantity.","clarify")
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
    # Only a recognized dish or cuisine can resolve an earlier semantic
    # clarification; a numeric answer alone must not pick an unrelated dish.
    if pending and pending.get("kind")!="budget" and not (p.query or p.cuisine or p.meat_only):
        c.set_chat_state(uid,pending_state(state,p,cart))
        return response("Your restrictions are saved for this request. Which dish or cuisine did you mean?","clarify")
    # The local model proposes only an allowlisted dish name. All extracted
    # budget, diet, time, quantity and allergen rules remain independent.
    semantic=bool(not (p.query or p.cuisine or p.meat_only) and local_llm.configured() and local_llm.anchors(t))
    no_fields=not (p.query or p.cuisine or p.budget is not None or p.eta or p.min_spice or p.max_spice or p.diet or p.meat_only or p.exclude_allergens)
    if semantic or no_fields:
        p,cost,llm_used=await llm_intent(t,p)
        if llm_used and p._llm_model==local_llm.MODEL:
            c.set_chat_state(uid,pending_state(state,p,cart))
            if p.query:
                return response(f"I interpreted that as {p.query}. Is that what you meant? Name the dish to continue; your original food restrictions, time, budget and quantity remain in effect.","clarify",suggested_query=p.query,cost=cost,llm_used=True,llm_model=p._llm_model)
            options=", ".join(p._llm_options)
            return response(("I'm not certain. Possible dish names based on your description: "+options+". Which one did you mean?" if options else "I'm not certain which dish you meant. Could you name a cuisine or dish?")+" Your original restrictions remain in effect.","clarify",suggested_options=p._llm_options,cost=cost,llm_used=True,llm_model=p._llm_model)
        if semantic and not llm_used:
            c.set_chat_state(uid,pending_state(state,p,cart))
            return response("Could you name the dish you meant? I won't pick an unrelated item; your original restrictions remain in effect.","clarify")
    if not (p.query or p.cuisine or p.budget or p.eta or p.min_spice or p.max_spice or p.diet or p.meat_only or p.exclude_allergens):
        return response("What would you prefer — a cuisine, a specific dish, or a budget?","clarify",cost=cost,llm_used=llm_used,llm_model=p._llm_model)
    state={**state,"pending_intent":None}
    c.set_chat_state(uid,{**state,"confirmation_id":None,"stage":None,"offer":None})
    excluded=set(profile["allergens"]+p.exclude_allergens)
    if ("shellfish" in excluded and re.search(r'\b(prawn|shrimp|crab)\b',t)) or ("egg" in excluded and re.search(r'\begg\b',t) and not re.search(r'no egg|without egg|egg[- ]free|allergic to egg',t)) or ("peanut" in excluded and "peanut chikki" in t):
        if p.exclude_allergens:c.set_chat_state(uid,pending_state(state,p,cart))
        return response("That dish conflicts with your allergy restrictions. I won't add it. Would you like an alternative?","refused",cost=cost,llm_used=llm_used,llm_model=p._llm_model)
    swap=bool(re.search(r'\b(swap|replace|instead)\b',t));target=None
    if swap:
        change=re.search(r"\b(?:swap|replace)\s+(?:the\s+)?(.+?)\s+(?:for|with|to)\s+(.+)",t)
        source=change[1] if change else t
        hits=[i for i in cart["items"] if i["dish"]["name"].lower().split(" (")[0] in source or (p.query and p.query in i["dish"]["name"].lower() and p.query in source) or any(w in source.split() for w in i["dish"]["name"].lower().split(" (")[0].split() if w not in {"veg","fried","rice","masala"})]
        if len(hits)==1:target=hits[0]
        elif len(cart["items"])==1:target=cart["items"][0]
        if not target:return response("Which item should I swap?","clarify")
        replacement=parse(change[2]) if change else Intent()
        p.query=replacement.query
        p.cuisine=replacement.cuisine or (None if p.query else target["dish"]["cuisine"])
        p.quantity=target["quantity"]
    budget=min(profile["budget"],p.budget or profile["budget"],cart.get("max_total") or profile["budget"])
    available=budget-cart["total"]+(target["subtotal"] if target else 0)
    limit=available//p.quantity
    effective=alternatives.constraints(p,profile,cart)
    args={"limit":20,"exclude_allergens":effective["exclude_allergens"]}
    if p.meat_only:args["veg_type"]="nonveg"
    if preferred_restaurant:args["restaurant_id"]=preferred_restaurant
    group=p.quantity>=5 and not p.budget
    for k,v in {"query":p.query,"cuisine":p.cuisine,"diet":effective["diet"],"max_price":max(1,limit) if not group else None,"max_eta_minutes":effective["max_eta_minutes"],"min_spice":p.min_spice,"max_spice":p.max_spice}.items():
        if v is not None:args[k]=v
    found=await client.call("search_restaurants",args)
    choices=[d for r in found["restaurants"] for d in r["matching_dishes"] if d["available"] and (not target or d["id"]!=target["dish"]["id"])]
    if not choices:
        # Explicit restaurant requests and allergy-specific refusals need no
        # arbitrary substitution. Food requests can receive a separate quote.
        explicit_restaurant=bool(p.query in REST or re.search(r"\b(?:order|get food|food) from\b",t))
        if not explicit_restaurant and (p.query or p.cuisine=="Desserts" or p.meat_only):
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
    if not any(x["id"]==dish["id"] and x["available"] and (not p.meat_only or x["veg_type"]=="nonveg") for x in menu["dishes"]):return response("That dish is unavailable.","refused")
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
