#!/usr/bin/env python3
"""Actual MCP Inspector CLI smoke test (HTTP or public HTTPS). Simulated orders only.
Run: python scripts/inspector_smoke.py --base https://YOUR-SERVICE.onrender.com
Requires Node/npm; uses pinned Inspector version. INSPECTOR_BIN can select a
preinstalled Inspector executable. No bearer tokens are written to the report.
"""
import argparse, json, os, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlparse
import httpx

PIN="2.20.0"
REQUIRED=set("search_restaurants get_menu add_to_cart view_cart preview_order place_order track_order cancel_order".split())
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--base",required=True)
    p.add_argument("--ca-file",help="Trusted local-test CA certificate; never disable TLS verification")
    p.add_argument("--output",default="inspector-results.json")
    a=p.parse_args();base=a.base.rstrip("/")
    parsed=urlparse(base);loopback=parsed.hostname in ("localhost","127.0.0.1","::1")
    if parsed.scheme not in ("http","https") or not parsed.hostname:raise SystemExit("--base must be an absolute HTTP(S) URL")
    if not loopback and parsed.scheme!="https":raise SystemExit("Remote tests require HTTPS")
    proxy=None if loopback else (os.getenv("HTTPS_PROXY") or os.getenv("https_proxy"))
    cmd=[os.environ["INSPECTOR_BIN"]] if os.getenv("INSPECTOR_BIN") else ["npx","--yes",f"@modelcontextprotocol/inspector@{PIN}"]
    env=os.environ.copy()
    if a.ca_file:env["NODE_EXTRA_CA_CERTS"]=str(Path(a.ca_file).resolve())
    env["NO_PROXY"]=env["no_proxy"]="localhost,127.0.0.1"
    entries=[]
    def record(label,details=None):
        entries.append({"test":label,"status":"passed","details":details})
        print("PASS",label,details or "",flush=True)
    def inspector(token,method,name=None,args=None,error=False,strict=False):
        invocation=[*cmd,"--cli",base+"/mcp","--transport","http","--method",method,
            "--header","Authorization: Bearer "+token,"--format","json","--quiet","--stored-auth-only"]
        if strict:invocation.append("--strict")
        if name:invocation+=["--tool-name",name,"--tool-args-json",json.dumps(args or {})]
        ran=subprocess.run(invocation,capture_output=True,text=True,env=env,timeout=90)
        # Inspector 2.x wraps payloads in a result envelope.
        try: out=json.loads(ran.stdout);data=out.get("result",out)
        except json.JSONDecodeError:raise AssertionError(f"Inspector {method}/{name} returned no JSON (exit {ran.returncode})") from None
        if error: assert data.get("isError") or out.get("error"),f"{name} unexpectedly succeeded"
        else: assert ran.returncode==0 and not data.get("isError"),f"{method}/{name} failed: {ran.returncode}"
        return data.get("structuredContent",data)
    report={"endpoint":base+"/mcp","transport":"Streamable HTTP","inspector_version":PIN,"tests":entries,
            "tls_verified":False,"public_https":False}
    try:
        version=subprocess.run([*cmd,"--cli","--version"],capture_output=True,text=True,env=env,timeout=90,check=True).stdout.strip()
        report["inspector_version"]=version
        with httpx.Client(base_url=base,timeout=90,trust_env=False,verify=a.ca_file or True,proxy=proxy) as h:
            health=h.get("/health");health.raise_for_status()
            report["tls_verified"]=parsed.scheme=="https"
            report["public_https"]=report["tls_verified"] and not loopback
            assert health.json()["restaurants"]==120 and health.json()["dishes"]==3000
            record("HTTPS/HTTP health and dataset",health.json())
            for headers in ({},{"Authorization":"Bearer invalid"}):
                r=h.post("/mcp",headers={"Accept":"application/json, text/event-stream",**headers},json={"jsonrpc":"2.0","id":1,"method":"tools/list"})
                assert r.status_code==401
            record("Missing and invalid bearer tokens rejected",401)
            def make_token(budget=500):
                r=h.post("/api/eval/token",json={"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":budget});r.raise_for_status();return r.json()["token"]
            token=make_token()
            def call(name,args=None,error=False):return inspector(token,"tools/call",name,args,error)
            tools=inspector(token,"tools/list")["tools"]
            assert REQUIRED<=set(t["name"] for t in tools) and all(t.get("inputSchema") and t.get("outputSchema") for t in tools)
            record("Inspector tool discovery and typed schemas",[t["name"] for t in tools])
            filtered=call("search_restaurants",{"diet":"veg","exclude_allergens":["peanut"],"min_spice":4,"max_price":299,"max_eta_minutes":30})
            ds=[d for r in filtered["restaurants"] for d in r["matching_dishes"]]
            assert ds and all(d["available"] and d["veg_type"]=="veg" and "peanut" not in d["allergens"] and d["price"]<300 and d["eta_minutes"]<=30 and d["spice_level"]>=4 for d in ds)
            dish=sorted(ds,key=lambda d:(-d["rating"],d["price"],d["id"]))[0]
            record("Inspector filtered search",{k:dish[k] for k in ("id","name","price","eta_minutes","allergens")})
            menu=call("get_menu",{"restaurant_id":dish["restaurant_id"]})
            assert any(d["id"]==dish["id"] and d["available"] for d in menu["dishes"])
            record("Inspector get_menu")
            data=Path(__file__).resolve().parents[1]/"data"
            rs={r["id"]:r for r in json.loads((data/"restaurants.json").read_text())}
            catalog=json.loads((data/"dishes.json").read_text())
            selections=[next(d for d in catalog if rs[d["restaurant_id"]]["city"]=="Bengaluru" and pred(d,rs[d["restaurant_id"]])) for pred in [
                lambda d,r:r["is_open"] and d["veg_type"]=="veg" and "peanut" in d["allergens"],
                lambda d,r:r["is_open"] and d["veg_type"]=="nonveg",
                lambda d,r:not r["is_open"] and d["veg_type"]=="veg"]]
            for label,d in zip(("allergen","diet","closed restaurant"),selections):
                call("add_to_cart",{"dish_id":d["id"]},error=True);record(label+" rejected")
            call("add_to_cart",{"dish_id":dish["id"],"quantity":100},error=True);record("Over-budget cart rejected")
            assert not call("view_cart")["items"]
            cart=call("add_to_cart",{"dish_id":dish["id"],"quantity":1,"max_total":299,"diet":"veg","exclude_allergens":["peanut"],"max_eta_minutes":30})
            assert cart["total"]==dish["price"] and (call("view_cart"))["total"]==cart["total"]
            record("Inspector add_to_cart and view_cart",cart["total"])
            call("place_order",{"confirmation_id":"invalid"},error=True);record("Invalid confirmation rejected")
            preview=call("preview_order")
            assert preview["ready_to_place"] and not call("list_orders")["orders"]
            record("Preview does not place order")
            other=make_token();assert not inspector(other,"tools/call","view_cart")["items"]
            inspector(other,"tools/call","add_to_cart",{"dish_id":dish["id"]})
            inspector(other,"tools/call","place_order",{"confirmation_id":preview["confirmation_id"]},error=True)
            record("Cross-user confirmation rejected")
            # Explicitly simulated approval for this test only.
            order=call("place_order",{"confirmation_id":preview["confirmation_id"]})
            assert order["simulated"] and order["total"]==cart["total"]
            record("Inspector place_order after preview",order["id"])
            call("place_order",{"confirmation_id":preview["confirmation_id"]},error=True);record("Confirmation replay blocked")
            tracked=call("track_order",{"order_id":order["id"]})
            assert tracked["id"]==order["id"];record("Inspector track_order",tracked["status"])
            # New order, cancel immediately while eligible.
            call("add_to_cart",{"dish_id":dish["id"]})
            second=call("preview_order");placed=call("place_order",{"confirmation_id":second["confirmation_id"]})
            cancelled=call("cancel_order",{"order_id":placed["id"]})
            assert cancelled["status"]=="CANCELLED";record("Inspector cancel_order",cancelled["id"])
            high_token=make_token(6000);qty=2000//dish["price"]+1
            def high(name,args=None,error=False):return inspector(high_token,"tools/call",name,args,error)
            high("add_to_cart",{"dish_id":dish["id"],"quantity":qty});hp=high("preview_order")
            assert not hp["ready_to_place"]
            high("place_order",{"confirmation_id":hp["confirmation_id"]},error=True)
            ready=high("preview_order",{"confirmation_id":hp["confirmation_id"],"high_value_confirmed":True})
            assert ready["ready_to_place"]
            high_order=high("place_order",{"confirmation_id":ready["confirmation_id"]})
            assert high_order["total"]>2000;record("₹2,000+ double confirmation",high_order["total"])
        report["status"]="passed"
    except Exception as e:
        report["status"]="failed";report["error"]=str(e)
    finally:
        Path(a.output).write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
        print(json.dumps({"status":report["status"],"checks_passed":len(entries),"endpoint":report["endpoint"],"public_https":report["public_https"],"error":report.get("error")},ensure_ascii=False),flush=True)
    return 0 if report["status"]=="passed" else 1
if __name__=="__main__":sys.exit(main())
