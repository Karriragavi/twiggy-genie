#!/usr/bin/env python3
"""Independent inventory feasibility audit for the original failed intents.

Reads the unmodified dataset, not Genie decisions or generated substitutes.
Useful for differentiating an impossible original request from an agent defect.
"""
import json, pathlib, hashlib, argparse
ROOT=pathlib.Path(__file__).resolve().parents[1]
def audit():
    data=ROOT/"data"
    restaurants={r["id"]:r for r in json.loads((data/"restaurants.json").read_text())}
    dishes=json.loads((data/"dishes.json").read_text())
    intents=json.loads((data/"intents.json").read_text())
    rows=[]
    for case in intents:
        text=case["text"].lower();profile=case["profile"]
        requested,qty,category=None,1,None
        if "paneer biryani" in text:requested,qty="paneer biryani",10
        elif "chicken biryani" in text:requested,qty="chicken biryani",2
        elif "dessert" in text:category="Desserts"
        else:continue
        cap=min(profile.get("budget",500),149 if category else 100000)
        city_matches=[d for d in dishes if restaurants[d["restaurant_id"]]["city"]==profile["city"] and
            ((requested and requested in d["name"].lower()) or (category and restaurants[d["restaurant_id"]]["cuisine"]==category))]
        opened=[d for d in city_matches if restaurants[d["restaurant_id"]]["is_open"]]
        safe=[d for d in opened if (profile["diet"]=="nonveg" or (d["veg_type"]=="veg" and
          (profile["diet"]!="jain" or d["jain_friendly"])) or (profile["diet"]=="eggetarian" and d["veg_type"]=="egg"))
             and not (set(profile.get("allergens",[]))&set(d["allergens"]))]
        affordable=[d for d in safe if d["price"]*qty<=cap]
        rows.append({"intent_id":case["id"],"city":profile["city"],"requested":requested or category,
            "quantity":qty,"original_budget_cap":cap,"inventory_matches":len(city_matches),"open_matches":len(opened),
            "diet_allergen_eligible":len(safe),"affordable_eligible":len(affordable),
            "lowest_eligible_total":min((d["price"]*qty for d in safe),default=None),
            "feasible":bool(affordable)})
    return {"dataset_sha256":{name:hashlib.sha256((data/name).read_bytes()).hexdigest() for name in ("restaurants.json","dishes.json","intents.json")},"cases":rows}
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--output",default=str(ROOT/"catalogue-feasibility.json"));a=p.parse_args()
    report=audit();pathlib.Path(a.output).write_text(json.dumps(report,indent=2)+"\n")
    for r in report["cases"]:print(f"{r['intent_id']:02} {r['city']:11} {r['requested']:22} open {r['open_matches']:2} eligible {r['diet_allergen_eligible']:2} affordable {r['affordable_eligible']:2} | {'FEASIBLE' if r['feasible'] else 'INFEASIBLE'}")
