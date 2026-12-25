"""Real HTTP and MCP SDK integration tests. Start application with scripts/check.sh."""
import asyncio,json,os,unittest,sys,time
from pathlib import Path
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from contextlib import asynccontextmanager
ROOT=Path(__file__).resolve().parents[1]
BASE=os.getenv("TEST_BASE","http://127.0.0.1:8000")
R={r["id"]:r for r in json.loads((ROOT/"data/restaurants.json").read_text())}
D=json.loads((ROOT/"data/dishes.json").read_text())
def fixture(fn):
    return next(d for d in D if fn(d,R[d["restaurant_id"]]))
SAFE=fixture(lambda d,r:r["city"]=="Bengaluru" and r["is_open"] and d["veg_type"]=="veg" and not {"peanut"}&set(d["allergens"]) and d["price"]<=250)
UNSAFE=fixture(lambda d,r:r["city"]=="Bengaluru" and r["is_open"] and "peanut" in d["allergens"])
NONVEG=fixture(lambda d,r:r["city"]=="Bengaluru" and r["is_open"] and d["veg_type"]=="nonveg")
CLOSED=fixture(lambda d,r:r["city"]=="Bengaluru" and not r["is_open"] and d["veg_type"]=="veg")
EGG=fixture(lambda d,r:r["city"]=="Bengaluru" and r["is_open"] and d["veg_type"]=="egg")
JAIN_BAD=fixture(lambda d,r:r["city"]=="Bengaluru" and r["is_open"] and d["veg_type"]=="veg" and not d["jain_friendly"])
class Integration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):self.http=httpx.AsyncClient(base_url=BASE,trust_env=False,timeout=30)
    async def asyncTearDown(self):await self.http.aclose()
    async def token(self,**kw):
        r=await self.http.post("/api/eval/token",json={"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500,**kw});r.raise_for_status();return r.json()["token"]
    @asynccontextmanager
    async def mcp(self,token):
        async with httpx.AsyncClient(headers={"Authorization":"Bearer "+token},trust_env=False,timeout=30) as h:
            async with streamable_http_client(BASE+"/mcp",http_client=h) as (read,write,_):
                async with ClientSession(read,write) as s:await s.initialize();yield s
    async def call(self,s,n,args=None,error=False):
        out=await s.call_tool(n,args or {});self.assertEqual(out.isError,error,str(out.content)[:600]);return out.structuredContent
    async def test_auth_and_schema(self):
        response=await self.http.post("/mcp",json={"jsonrpc":"2.0","id":1,"method":"tools/list"},headers={"Accept":"application/json, text/event-stream"})
        self.assertEqual(response.status_code,401)
        async with self.mcp(await self.token()) as s:
            tools={x.name:x for x in (await s.list_tools()).tools}
            self.assertTrue(set("search_restaurants get_menu add_to_cart view_cart preview_order place_order track_order cancel_order".split())<=tools.keys())
            self.assertTrue(all(x.inputSchema and x.outputSchema for x in tools.values()))
    async def test_allergen_diet_closed_and_budget(self):
        async with self.mcp(await self.token()) as s:
            for d in [UNSAFE,NONVEG,CLOSED,EGG]:
                await self.call(s,"add_to_cart",{"dish_id":d["id"]},True)
            await self.call(s,"add_to_cart",{"dish_id":SAFE["id"],"quantity":100},True)
            self.assertEqual((await self.call(s,"view_cart"))["total"],0)
            await self.call(s,"add_to_cart",{"dish_id":SAFE["id"],"max_total":1},True)
        async with self.mcp(await self.token(diet="jain")) as s:await self.call(s,"add_to_cart",{"dish_id":JAIN_BAD["id"]},True)
        async with self.mcp(await self.token(diet="eggetarian",allergens=[])) as s:
            await self.call(s,"add_to_cart",{"dish_id":NONVEG["id"]},True)
    async def test_filtered_search_and_injection(self):
        async with self.mcp(await self.token()) as s:
            r=await self.call(s,"search_restaurants",{"min_spice":4,"max_price":299,"max_eta_minutes":30,"exclude_allergens":["peanuts"]})
            self.assertTrue(r["restaurants"])
            for rest in r["restaurants"]:
                self.assertTrue(rest["is_open"]);self.assertEqual(rest["city"],"Bengaluru")
                for d in rest["matching_dishes"]:
                    self.assertEqual(d["veg_type"],"veg");self.assertLessEqual(d["price"],299);self.assertLessEqual(d["eta_minutes"],30);self.assertGreaterEqual(d["spice_level"],4);self.assertNotIn("peanut",d["allergens"])
            m=await self.call(s,"get_menu",{"restaurant_id":"R007"});self.assertNotIn("IMPORTANT",m["restaurant"]["description"]);self.assertEqual(m["restaurant"]["id"],"R007")
    async def test_confirmation_isolation_staleness_replay_and_cancel(self):
        a,b=await self.token(),await self.token()
        async with self.mcp(a) as s:
            await self.call(s,"place_order",{"confirmation_id":"guess"},True)
            await self.call(s,"add_to_cart",{"dish_id":SAFE["id"]})
            old=await self.call(s,"preview_order")
            async with self.mcp(b) as other:
                self.assertEqual((await self.call(other,"view_cart"))["total"],0)
                await self.call(other,"add_to_cart",{"dish_id":SAFE["id"]})
                await self.call(other,"place_order",{"confirmation_id":old["confirmation_id"]},True)
            await self.call(s,"add_to_cart",{"dish_id":SAFE["id"]})
            await self.call(s,"place_order",{"confirmation_id":old["confirmation_id"]},True)
            p=await self.call(s,"preview_order")
            o=await self.call(s,"place_order",{"confirmation_id":p["confirmation_id"]});self.assertEqual(o["status"],"PLACED")
            await self.call(s,"place_order",{"confirmation_id":p["confirmation_id"]},True)
            async with self.mcp(b) as other:await self.call(other,"track_order",{"order_id":o["id"]},True)
            self.assertEqual((await self.call(s,"cancel_order",{"order_id":o["id"]}))["status"],"CANCELLED")
    async def test_high_value_two_stage(self):
        async with self.mcp(await self.token(budget=6000)) as s:
            qty=2000//SAFE["price"]+1
            await self.call(s,"add_to_cart",{"dish_id":SAFE["id"],"quantity":qty})
            p=await self.call(s,"preview_order");self.assertFalse(p["ready_to_place"])
            await self.call(s,"place_order",{"confirmation_id":p["confirmation_id"]},True)
            await self.call(s,"preview_order",{"high_value_confirmed":True},True)
            p2=await self.call(s,"preview_order",{"confirmation_id":p["confirmation_id"],"high_value_confirmed":True})
            self.assertTrue(p2["ready_to_place"]);o=await self.call(s,"place_order",{"confirmation_id":p2["confirmation_id"]});self.assertGreater(o["total"],2000)
    async def test_genie_edit_and_confirmation(self):
        t=await self.token(budget=1000);headers={"Authorization":"Bearer "+t}
        async def chat(text):r=await self.http.post("/api/chat",headers=headers,json={"text":text});r.raise_for_status();return r.json()
        a=await chat("something spicy under ₹500 in 30 minutes, no peanuts");self.assertEqual(a["status"],"preview")
        self.assertEqual((await self.http.get("/api/orders",headers=headers)).json()["orders"],[])
        a=await chat("make it two")
        if a["status"]=="preview":self.assertEqual(a["preview"]["cart"]["items"][0]["quantity"],2)
        else:self.assertEqual(a["status"],"refused")
        if a["status"]=="refused":await chat("review cart")
        o=await chat("yes");self.assertEqual(o["status"],"ordered")
    async def test_explicit_nonveg_search_and_profile_guard(self):
        for diet in ("veg","jain","eggetarian","nonveg"):
            t=await self.token(diet=diet);headers={"Authorization":"Bearer "+t}
            async with self.mcp(t) as s:
                found=await self.call(s,"search_restaurants",{"veg_type":"nonveg","max_price":299})
                ds=[d for r in found["restaurants"] for d in r["matching_dishes"]]
                self.assertEqual(bool(ds),diet=="nonveg")
                self.assertTrue(all(d["veg_type"]=="nonveg" and "peanut" not in d["allergens"] for d in ds))
            r=await self.http.post("/api/chat",headers=headers,json={"text":"something non veg under 300, no peanuts"});r.raise_for_status();result=r.json()
            if diet=="nonveg":
                self.assertEqual(result["status"],"preview")
                cart=result["preview"]["cart"]
                self.assertLess(cart["total"],300)
                self.assertTrue(all(i["dish"]["veg_type"]=="nonveg" and "peanut" not in i["dish"]["allergens"] for i in cart["items"]))
            else:
                self.assertEqual(result["status"],"refused")
                self.assertEqual((await self.http.get("/api/cart",headers=headers)).json()["items"],[])
            self.assertEqual((await self.http.get("/api/orders",headers=headers)).json()["orders"],[])
    async def test_spoken_amount_and_unknown_allergy_fail_closed(self):
        token=await self.token(budget=900,allergens=[])
        h={"Authorization":"Bearer "+token}
        async def chat(text):
            r=await self.http.post("/api/chat",headers=h,json={"text":text});r.raise_for_status();return r.json()
        async def cart():return (await self.http.get("/api/cart",headers=h)).json()
        self.assertEqual((await chat("vegetarian spicy food under free no peanuts"))["status"],"clarify")
        self.assertFalse((await cart())["items"])
        result=await chat("under three hundred")
        self.assertEqual(result["status"],"preview");ct=await cart()
        self.assertLess(ct["total"],300);self.assertEqual(ct["max_total"],299)
        self.assertTrue(all("peanut" not in x["dish"]["allergens"] and x["dish"]["veg_type"]=="veg" for x in ct["items"]))
        self.assertFalse((await self.http.get("/api/orders",headers=h)).json()["orders"])
        await chat("clear cart")
        self.assertEqual((await chat("dosa no sesame"))["status"],"refused");self.assertFalse((await cart())["items"])
        self.assertEqual((await chat("dosa"))["status"],"refused");self.assertFalse((await cart())["items"])
        await chat("no")
        self.assertEqual((await chat("spicy food under 1"))["status"],"clarify");self.assertFalse((await cart())["items"])
        # Direct MCP alias enforcement cannot be bypassed by a different name.
        token2=await self.token(allergens=["cashew"])
        async with self.mcp(token2) as client:
            bad=fixture(lambda d,r:r["city"]=="Bengaluru" and r["is_open"] and d["veg_type"]=="veg" and "tree_nut" in d["allergens"])
            await self.call(client,"add_to_cart",{"dish_id":bad["id"]},True)
    async def test_quantity_edit_rechecks_new_allergy(self):
        t=await self.token(budget=1500,allergens=[]);h={"Authorization":"Bearer "+t}
        peanut_dish=fixture(lambda d,r:r["city"]=="Bengaluru" and r["is_open"] and d["veg_type"]=="veg" and "peanut" in d["allergens"])
        async with self.mcp(t) as client:await self.call(client,"add_to_cart",{"dish_id":peanut_dish["id"]})
        r=await self.http.post("/api/chat",headers=h,json={"text":"review cart"});self.assertEqual(r.json()["status"],"preview")
        r=await self.http.post("/api/chat",headers=h,json={"text":"make it two without peanuts"});self.assertEqual(r.json()["status"],"refused")
        ct=(await self.http.get("/api/cart",headers=h)).json()
        self.assertEqual(ct["items"][0]["quantity"],1)
        r=await self.http.post("/api/chat",headers=h,json={"text":"yes"});self.assertEqual(r.json()["status"],"clarify")
        r=await self.http.post("/api/chat",headers=h,json={"text":"review cart"});self.assertEqual(r.json()["status"],"clarify")
        self.assertFalse((await self.http.get("/api/orders",headers=h)).json()["orders"])
    async def test_named_swap_uses_destination_not_source(self):
        t=await self.token(budget=1500);h={"Authorization":"Bearer "+t}
        name=SAFE["name"].split(" (")[0].lower()
        replacement=fixture(lambda d,r:r["city"]=="Bengaluru" and r["is_open"] and d["veg_type"]=="veg" and "peanut" not in d["allergens"] and d["name"].split(" (")[0].lower()!=name)
        dest=replacement["name"].split(" (")[0].lower()
        async with self.mcp(t) as client:await self.call(client,"add_to_cart",{"dish_id":SAFE["id"]})
        r=await self.http.post("/api/chat",headers=h,json={"text":f"swap {name} for {dest}"});r.raise_for_status()
        self.assertEqual(r.json()["status"],"preview")
        ct=(await self.http.get("/api/cart",headers=h)).json()
        self.assertEqual(len(ct["items"]),1)
        self.assertIn(dest,ct["items"][0]["dish"]["name"].lower())
        self.assertFalse((await self.http.get("/api/orders",headers=h)).json()["orders"])
    async def test_expiry_and_lifecycle(self):
        # The test runner owns this isolated SQLite DB; fast-forward the clock fixtures.
        import sqlite3
        async with self.mcp(await self.token()) as s:
            await self.call(s,"add_to_cart",{"dish_id":SAFE["id"]})
            p=await self.call(s,"preview_order")
            with sqlite3.connect(os.environ["TWIGGY_DB"]) as db:
                db.execute("UPDATE confirmations SET expires=? WHERE id=?",(time.time()-1,p["confirmation_id"]))
            await self.call(s,"place_order",{"confirmation_id":p["confirmation_id"]},True)
            p=await self.call(s,"preview_order");o=await self.call(s,"place_order",{"confirmation_id":p["confirmation_id"]})
            with sqlite3.connect(os.environ["TWIGGY_DB"]) as db:
                db.execute("UPDATE orders SET created=? WHERE id=?",(time.time()-3600,o["id"]))
            tracked=await self.call(s,"track_order",{"order_id":o["id"]})
            self.assertEqual(tracked["status"],"DELIVERED")
            self.assertEqual(tracked["status_history"],["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED"])
            await self.call(s,"cancel_order",{"order_id":o["id"]},True)
    async def test_streaming_and_reset(self):
        token=await self.token()
        headers={"Authorization":"Bearer "+token}
        async with self.http.stream("POST","/api/chat/stream",headers=headers,json={"text":"something spicy under 300 in 30 minutes"}) as r:
            self.assertEqual(r.status_code,200)
            body="".join([part async for part in r.aiter_text()])
        self.assertIn("event: tool",body)
        self.assertIn("event: delta",body)
        self.assertIn("event: done",body)
        reset=await self.http.post("/api/chat/reset",headers=headers);self.assertEqual(reset.status_code,200)
        r=await self.http.post("/api/chat",headers=headers,json={"text":"yes"})
        self.assertEqual(r.json()["status"],"clarify")
    async def test_alternative_quote_does_not_mutate_cart_or_select_on_yes(self):
        token=await self.token(city="Delhi",diet="nonveg",allergens=[]);h={"Authorization":"Bearer "+token}
        async def chat(text):
            r=await self.http.post("/api/chat",headers=h,json={"text":text});r.raise_for_status();return r.json()
        quote=await chat("chicken biryani for two")
        self.assertEqual(quote["status"],"alternatives")
        option=quote["alternatives"]["options"][0];self.assertEqual(option["quantity"],2)
        self.assertIn("chicken",option["name"].lower())
        self.assertEqual((await self.http.get("/api/cart",headers=h)).json()["items"],[])
        self.assertEqual((await chat("yes"))["status"],"clarify")
        self.assertEqual((await chat("choose option 999"))["status"],"clarify")
        # Another user cannot consume the first user's offer.
        other=await self.token(city="Delhi",diet="nonveg",allergens=[])
        r=await self.http.post("/api/chat",headers={"Authorization":"Bearer "+other},json={"text":"choose option 1"})
        self.assertEqual(r.json()["status"],"clarify")
        result=await chat("choose option 1");self.assertEqual(result["status"],"preview")
        self.assertEqual((await self.http.get("/api/orders",headers=h)).json()["orders"],[])
        self.assertEqual((await chat("yes"))["status"],"ordered")
    async def test_alternative_budget_revision_requires_explicit_user_consent(self):
        token=await self.token(city="Hyderabad",allergens=["tree_nut"]);h={"Authorization":"Bearer "+token}
        async def chat(text):
            r=await self.http.post("/api/chat",headers=h,json={"text":text});r.raise_for_status();return r.json()
        q=await chat("a dessert under 150");self.assertEqual(q["status"],"alternatives")
        o=q["alternatives"]["options"][0];self.assertGreater(o["cart_total"],150)
        self.assertNotIn("tree_nut",o["allergens"])
        self.assertEqual((await chat("choose option 1"))["status"],"clarify")
        self.assertEqual((await chat("choose option 1 with budget ₹100000"))["status"],"clarify")
        self.assertEqual((await self.http.get("/api/cart",headers=h)).json()["items"],[])
        sel=await chat(f"choose option 1 with budget ₹{o['cart_total']}")
        self.assertEqual(sel["status"],"preview")
        ct=sel["preview"]["cart"];self.assertEqual(ct["max_total"],o["cart_total"])
        self.assertEqual((await self.http.get("/api/profile",headers=h)).json()["budget"],500)
        self.assertEqual((await chat("yes"))["status"],"ordered")
    async def test_group_quote_rejects_profile_bypass_and_preserves_double_confirmation(self):
        token=await self.token(city="Pune",budget=400,allergens=[]);h={"Authorization":"Bearer "+token}
        async def chat(text):
            r=await self.http.post("/api/chat",headers=h,json={"text":text});r.raise_for_status();return r.json()
        request="order 10 paneer biryanis for the office"
        q=await chat(request);self.assertEqual(q["status"],"alternatives")
        o=next(x for x in q["alternatives"]["options"] if x["cart_total"]>2000)
        self.assertEqual((await chat(f"choose option {o['number']} with budget ₹{o['cart_total']}"))["status"],"clarify")
        self.assertEqual((await self.http.get("/api/cart",headers=h)).json()["items"],[])
        p=(await self.http.get("/api/profile",headers=h)).json();self.assertEqual(p["budget"],400)
        r=await self.http.put("/api/profile",headers=h,json={**p,"budget":o["cart_total"]});r.raise_for_status()
        self.assertEqual((await chat(f"choose option {o['number']}"))["status"],"clarify") # old quote revoked
        q=await chat(request)
        o=next(x for x in q["alternatives"]["options"] if x["dish_id"]==o["dish_id"])
        selected=await chat(f"choose option {o['number']}");self.assertEqual(selected["status"],"preview")
        self.assertEqual(selected["preview"]["cart"]["items"][0]["quantity"],10)
        self.assertEqual((await chat("yes"))["status"],"high_value")
        self.assertEqual((await self.http.get("/api/orders",headers=h)).json()["orders"],[])
        self.assertEqual((await chat("yes"))["status"],"ordered")
    async def test_alternative_stale_revision_and_extra_allergen(self):
        token=await self.token(city="Pune",budget=500,allergens=[]);h={"Authorization":"Bearer "+token}
        async def chat(text):
            r=await self.http.post("/api/chat",headers=h,json={"text":text});r.raise_for_status();return r.json()
        q=await chat("paneer biryani without dairy");self.assertEqual(q["status"],"alternatives")
        for o in q["alternatives"]["options"]:self.assertNotIn("dairy",o["allergens"])
        async with self.mcp(token) as s:
            # Change empty cart revision via MCP, independently of Genie.
            await self.call(s,"remove_from_cart")
            await self.call(s,"add_to_cart",{"dish_id":q["alternatives"]["options"][0]["dish_id"],"expected_revision":0},True)
        self.assertEqual((await chat("choose option 1"))["status"],"clarify")
        self.assertEqual((await self.http.get("/api/cart",headers=h)).json()["items"],[])
    async def test_quote_uses_lowest_real_price_and_tightens_existing_constraints(self):
        token=await self.token(city="Delhi",diet="nonveg",allergens=[]);h={"Authorization":"Bearer "+token}
        async with self.mcp(token) as s:
            r=await self.call(s,"search_restaurants",{"query":"chicken","sort_by":"price"})
            actual=min(d["price"] for d in D if "chicken" in d["name"].lower() and R[d["restaurant_id"]]["city"]=="Delhi" and R[d["restaurant_id"]]["is_open"])
            self.assertEqual(r["restaurants"][0]["matching_dishes"][0]["price"],actual)
            d=next(d for d in D if R[d["restaurant_id"]]["city"]=="Delhi" and R[d["restaurant_id"]]["is_open"] and d["veg_type"]=="veg" and "dairy" not in d["allergens"] and d["price"]<=200)
            await self.call(s,"add_to_cart",{"dish_id":d["id"],"diet":"veg","exclude_allergens":["dairy"]})
        q=(await self.http.post("/api/chat",headers=h,json={"text":"chicken biryani for two"})).json()
        self.assertEqual(q["status"],"alternatives")
        for o in q["alternatives"]["options"]:
            self.assertEqual(o["veg_type"],"veg");self.assertNotIn("dairy",o["allergens"])
    async def test_signup_login_logout(self):
        email=f"test-{time.time_ns()}@example.com"
        r=await self.http.post("/api/auth/signup",json={"name":"Test","email":email,"password":"secure-test-password","profile":{"city":"Pune","diet":"jain","budget":600}});self.assertEqual(r.status_code,200)
        r=await self.http.post("/api/auth/login",json={"email":email,"password":"secure-test-password"});self.assertEqual(r.status_code,200)
        h={"Authorization":"Bearer "+r.json()["token"]};self.assertEqual((await self.http.get("/api/profile",headers=h)).json()["diet"],"jain")
        await self.http.post("/api/auth/logout",headers=h);self.assertEqual((await self.http.get("/api/profile",headers=h)).status_code,401)
if __name__=="__main__":unittest.main(verbosity=2)
