"""Read-only alternative discovery; no changes to user constraints or cart.

An offer is a quote, not a cart or confirmation. Only a structured user selection
can proceed to a new preview. The commerce API remains the authority for safety.
"""
import re,time
from .models import allergens_normalize

OFFER_TTL=300
DIET_RANK={"jain":0,"veg":1,"eggetarian":2,"nonveg":3}

def constraints(p,profile,cart):
    diets=[profile["diet"],*cart.get("required_diets",[])]
    if p.diet:diets.append(p.diet)
    etas=[x for x in (p.eta,cart.get("max_eta_minutes")) if x is not None]
    return {"diet":min(diets,key=DIET_RANK.__getitem__),
            "exclude_allergens":allergens_normalize(profile["allergens"]+p.exclude_allergens+cart.get("excluded_allergens",[])),
            "max_eta_minutes":min(etas) if etas else None}

def flatten(result,target=None):
    return [d for r in result["restaurants"] for d in r["matching_dishes"]
            if d["available"] and (not target or d["id"]!=target["dish"]["id"])]

async def discover(client,p,profile,cart,target=None):
    """Look for exact candidates without price cap, then similar ingredients,
    then broader alternatives. Never relax diet, allergens, city, ETA or spice.
    All prices come from actual MCP results sorted cheapest-first.
    """
    required=constraints(p,profile,cart)
    args={"limit":120,"sort_by":"price",**{k:v for k,v in required.items() if v is not None}}
    if p.meat_only:args["veg_type"]="nonveg"
    if p.min_spice is not None:args["min_spice"]=p.min_spice
    if p.max_spice is not None:args["max_spice"]=p.max_spice
    base_total=cart["total"]-(target["subtotal"] if target else 0)
    budget=min(profile["budget"],p.budget or profile["budget"],cart.get("max_total") or profile["budget"])
    exact_args={**args,**{k:v for k,v in {"query":p.query,"cuisine":p.cuisine}.items() if v is not None}}
    matches=flatten(await client.call("search_restaurants",exact_args),target)
    kind="same_item";reason="budget"
    if not matches:
        kind="substitute";reason="unavailable"
        # Prefer the primary ingredient/protein before general alternatives.
        words=(p.query or "").lower().split()
        ingredient=next((x for x in ("paneer","chicken","mutton","fish","prawn","egg","tofu","rice","noodles","dosa") if x in words),None)
        if ingredient and ingredient!=(p.query or "").lower():
            matches=flatten(await client.call("search_restaurants",{**args,"query":ingredient}),target)
        if not matches:
            matches=flatten(await client.call("search_restaurants",args),target)
    if not matches:return None
    matches.sort(key=lambda d:(d["price"],-d["rating"],d["eta_minutes"],d["id"]))
    # If any match fits, show affordable choices first. Distinct dish families
    # are more useful than three size variations of the same dish.
    fits=[d for d in matches if base_total+d["price"]*p.quantity<=budget]
    over=[d for d in matches if base_total+d["price"]*p.quantity>budget]
    pool=fits or over
    # Group quotes show several different meal choices, including their full total.
    chosen=[];seen=set()
    for d in pool:
        key=d["name"].lower().split(" (")[0]
        if key not in seen:
            chosen.append(d);seen.add(key)
        if len(chosen)==3:break
    if not chosen:return None
    options=[]
    for n,d in enumerate(chosen,1):
        subtotal=d["price"]*p.quantity;total=base_total+subtotal
        options.append({"number":n,"dish_id":d["id"],"restaurant_id":d["restaurant_id"],"name":d["name"],"restaurant":d["restaurant_name"],
                        "city":d["city"],"cuisine":d["cuisine"],"veg_type":d["veg_type"],"jain_friendly":d["jain_friendly"],
                        "allergens":d["allergens"],"unit_price":d["price"],"quantity":p.quantity,"subtotal":subtotal,
                        "cart_total":total,"eta_minutes":max(cart["eta_minutes"] if not target else max((i["dish"]["eta_minutes"] for i in cart["items"] if i["dish"]["id"]!=target["dish"]["id"]),default=0),d["eta_minutes"]),
                        "kind":kind,"requires_budget_change":total>budget,
                        "requires_profile_budget_change":total>profile["budget"],
                        "blocked_by_cart_cap":cart.get("max_total") is not None and total>cart["max_total"],
                        "requires_extra_confirmation":total>2000})
    return {"reason":reason,"requested":p.query or p.cuisine or ("non-vegetarian meal" if p.meat_only else "requested meal"),"quantity":p.quantity,
            "budget":budget,"profile_budget":profile["budget"],"options":options,
            "expires_at":time.time()+OFFER_TTL,"revision":cart["revision"],"intent":p.model_dump(),
            "target_id":target["dish"]["id"] if target else None}

def public_offer(offer):
    return {k:v for k,v in offer.items() if k not in ("intent","target_id","revision")}

def describe(offer):
    req=offer["requested"];quantity=offer["quantity"]
    intro=(f"I found no available {req} for {quantity} within your ₹{offer['budget']} budget." if offer["reason"]=="budget"
           else f"I couldn't find {req} in your delivery city that meets your food restrictions.")
    lines=[intro,"These are quoted alternatives, not cart additions:"]
    for o in offer["options"]:
        line=f"{o['number']}. {o['quantity']} × {o['name']} from {o['restaurant']} — ₹{o['subtotal']} (cart total ₹{o['cart_total']}, ETA {o['eta_minutes']} min)."
        if o["kind"]=="substitute":line+=" Different dish."
        if o["requires_profile_budget_change"]:line+=" Above your profile budget."
        elif o["requires_budget_change"]:line+=" Above your requested budget."
        if o["blocked_by_cart_cap"]:line+=" Existing cart cap also blocks this option."
        if o["requires_extra_confirmation"]:line+=" Above ₹2,000: two separate checkout confirmations required."
        if o["allergens"]:line+=" Listed allergens: "+", ".join(o["allergens"])+"."
        lines.append(line)
    if any(o["requires_profile_budget_change"] for o in offer["options"]):
        lines.append("If you want an option above your profile budget, explicitly update your budget in My profile, then repeat the original request.")
    if any(o["requires_budget_change"] and not o["requires_profile_budget_change"] and not o["blocked_by_cart_cap"] for o in offer["options"]):
        lines.append("To authorize a higher request budget without changing your profile, say 'choose option 1 with budget ₹AMOUNT' (using the option number and your approved amount).")
    if any(o["blocked_by_cart_cap"] for o in offer["options"]):
        lines.append("An existing cart cap cannot be raised by a chat choice. Clear the cart and start again if you want a new cap.")
    lines.append("Which option would you like? Say 'choose option 1' (or another number). Nothing has been added or ordered. An option selection is not checkout approval.")
    lines.append("Catalogue labels cannot guarantee absence of allergen cross-contact.")
    return "\n\n".join(lines)
