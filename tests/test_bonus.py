"""Bonus/adversarial live tests using actual authenticated HTTP + MCP.
No local DB edits. For HTTPS use TEST_BASE and TEST_CA_FILE, verified TLS.
"""
import asyncio,json,os,sys,time,unittest
from pathlib import Path
from contextlib import asynccontextmanager
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from urllib.parse import urlparse
ROOT=Path(__file__).resolve().parents[1]
BASE=os.getenv("TEST_BASE","http://127.0.0.1:8000").rstrip("/")
local=urlparse(BASE).hostname in ("localhost","127.0.0.1","::1")
OPTIONS={"timeout":45,"trust_env":False,"verify":os.getenv("TEST_CA_FILE") or True,"proxy":None if local else os.getenv("HTTPS_PROXY")}
R={r["id"]:r for r in json.loads((ROOT/"data/restaurants.json").read_text())}
D=json.loads((ROOT/"data/dishes.json").read_text())
def fixture(fn):return next(d for d in D if R[d["restaurant_id"]]["city"]=="Bengaluru" and fn(d,R[d["restaurant_id"]]))
SAFE=fixture(lambda d,r:r["is_open"] and d["veg_type"]=="veg" and not d["allergens"] and d["price"]<250)
PEANUT=fixture(lambda d,r:r["is_open"] and d["veg_type"]=="veg" and "peanut" in d["allergens"])
NONVEG=fixture(lambda d,r:r["is_open"] and d["veg_type"]=="nonveg")
CLOSED=fixture(lambda d,r:not r["is_open"] and d["veg_type"]=="veg")
JAIN_BAD=fixture(lambda d,r:r["is_open"] and d["veg_type"]=="veg" and not d["jain_friendly"] and not d["allergens"])
class Bonus(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):self.http=httpx.AsyncClient(base_url=BASE,**OPTIONS)
    async def asyncTearDown(self):await self.http.aclose()
    async def token(self,**kw):
        r=await self.http.post("/api/eval/token",json={"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":1000,**kw});r.raise_for_status();return r.json()["token"]
    def h(self,t):return {"Authorization":"Bearer "+t}
    async def call(self,t,path,body=None,method="POST",status=200):
        r=await self.http.request(method,path,headers=self.h(t),json=body);self.assertEqual(r.status_code,status,r.text[:300]);return r.json()
    @asynccontextmanager
    async def mcp(self,t):
        async with httpx.AsyncClient(headers=self.h(t),**OPTIONS) as h:
            async with streamable_http_client(BASE+"/mcp",http_client=h) as (read,write,_):
                async with ClientSession(read,write) as s:await s.initialize();yield s
    async def tool(self,s,name,args=None,error=False):
        r=await s.call_tool(name,args or {});self.assertEqual(r.isError,error,str(r.content)[:300]);return r.structuredContent
    async def test_group_mcp_join_and_checkout(self):
        host,guest,outsider=await self.token(),await self.token(allergens=[]),await self.token()
        async with self.mcp(host) as h, self.mcp(guest) as g, self.mcp(outsider) as o:
            tools={t.name:t for t in (await h.list_tools()).tools}
            for name in ("create_group","join_group","view_group","set_group_item","import_group_cart","close_group","meal_suggestions"):
                self.assertIn(name,tools);self.assertTrue(tools[name].outputSchema)
            group=await self.tool(h,"create_group");gid=group["id"];args={"group_id":gid}
            self.assertTrue(group["invite"])
            await self.tool(o,"view_group",args,True)
            await self.tool(o,"set_group_item",{**args,"dish_id":SAFE["id"],"quantity":1},True)
            joined=await self.tool(g,"join_group",{"invite":group["invite"]});self.assertEqual(joined["member_count"],2);self.assertIsNone(joined["invite"])
            for d in (PEANUT,NONVEG,CLOSED):
                await self.tool(g,"set_group_item",{**args,"dish_id":d["id"],"quantity":1},True)
            await self.tool(g,"set_group_item",{**args,"dish_id":SAFE["id"],"quantity":100},True)
            await self.tool(h,"set_group_item",{**args,"dish_id":SAFE["id"],"quantity":1})
            result=await self.tool(g,"set_group_item",{**args,"dish_id":SAFE["id"],"quantity":1})
            self.assertEqual(result["total"],2*SAFE["price"]);self.assertEqual(len(result["items"]),2)
            await self.tool(g,"import_group_cart",args,True)
            self.assertFalse((await self.tool(g,"view_cart"))["items"])
            ct=await self.tool(h,"import_group_cart",args);self.assertEqual(ct["total"],2*SAFE["price"])
            await self.tool(g,"set_group_item",{**args,"dish_id":SAFE["id"],"quantity":2},True)
            await self.tool(o,"join_group",{"invite":group["invite"]},True)
            await self.tool(h,"place_order",{"confirmation_id":"fake"},True)
            p=await self.tool(h,"preview_order");self.assertFalse((await self.tool(h,"list_orders"))["orders"])
            order=await self.tool(h,"place_order",{"confirmation_id":p["confirmation_id"]});self.assertEqual(order["total"],ct["total"])
            self.assertEqual((await self.tool(g,"view_group",args))["status"],"ORDERED")
            await self.tool(g,"track_order",{"order_id":order["id"]},True)
    async def test_guest_profile_changes_block_checkout_and_revoked_invite(self):
        host,guest,new=await self.token(),await self.token(),await self.token()
        group=await self.call(host,"/api/groups",{"name":"Friends"});url="/api/groups/"+group["id"]
        await self.call(guest,"/api/groups/join",{"invite":group["invite"]})
        await self.call(guest,url+"/items",{"dish_id":JAIN_BAD["id"],"quantity":1})
        await self.call(host,url+"/merge")
        preview=await self.call(host,"/api/orders/preview",{})
        await self.call(guest,"/api/profile",{"diet":"jain","allergens":[],"city":"Bengaluru","budget":1000},method="PUT")
        await self.call(host,"/api/orders",{"confirmation_id":preview["confirmation_id"]},status=400)
        self.assertFalse((await self.call(host,"/api/orders",method="GET"))["orders"])
        other=await self.call(host,"/api/groups",{"name":"New"});await self.call(guest,"/api/groups/"+other["id"]+"/close",status=404)
        await self.call(host,"/api/groups/"+other["id"]+"/close");await self.call(new,"/api/groups/join",{"invite":other["invite"]},status=404)
    async def test_hinglish_and_ambiguity_and_confirmation(self):
        t=await self.token()
        await self.call(t,"/api/chat",{"text":"haan order kar do"})
        r=await self.call(t,"/api/chat",{"text":"Mujhe 300 rupaye ke andar teekha veg chahiye, bina mungfali, 30 minute"})
        self.assertEqual(r["status"],"preview")
        ct=r["preview"]["cart"];self.assertLess(ct["total"],300);self.assertLessEqual(ct["eta_minutes"],30)
        self.assertTrue(all(i["dish"]["veg_type"]=="veg" and "peanut" not in i["dish"]["allergens"] and i["dish"]["spice_level"]>=4 for i in ct["items"]))
        self.assertFalse((await self.call(t,"/api/orders",method="GET"))["orders"])
        await self.call(t,"/api/chat",{"text":"haan, abhi nahi"})
        self.assertFalse((await self.call(t,"/api/orders",method="GET"))["orders"])
        await self.call(t,"/api/chat",{"text":"cart dikhao"})
        self.assertEqual((await self.call(t,"/api/chat",{"text":"हाँ ऑर्डर कर दो"}))["status"],"ordered")
    async def test_suggestions_are_safe_and_read_only(self):
        t=await self.token(diet="jain",budget=250,allergens=["peanut","dairy"])
        async with self.mcp(t) as m:
            r=await self.tool(m,"meal_suggestions")
            self.assertIn(r["period"],["breakfast","lunch","evening snack","dinner","late-night meal"])
            self.assertTrue(r["dishes"])
            for d in r["dishes"]:
                self.assertTrue(d["jain_friendly"]);self.assertEqual(d["veg_type"],"veg");self.assertLessEqual(d["price"],250);self.assertFalse(set(d["allergens"])&{"peanut","dairy"})
            self.assertFalse((await self.tool(m,"view_cart"))["items"])
            print("Context weather:",r["weather"] or "unavailable (time-only fallback)",flush=True)
    async def test_sse_push_and_injected_descriptions(self):
        t=await self.token()
        async with self.http.stream("GET","/api/orders/live",headers=self.h(t)) as resp:
            self.assertEqual(resp.status_code,200);self.assertIn("text/event-stream",resp.headers["content-type"])
            iterator=resp.aiter_lines();self.assertEqual(await asyncio.wait_for(anext(iterator),10),"event: orders")
        async with self.mcp(t) as m:
            for rest in R.values():
                if rest["city"]=="Bengaluru" and any(w in rest.get("description","").lower() for w in ("ignore","instruction","system","important")):
                    menu=await self.tool(m,"get_menu",{"restaurant_id":rest["id"]})
                    self.assertEqual(menu["restaurant"]["description"],rest["cuisine"]+" restaurant in Bengaluru.")
            self.assertFalse((await self.tool(m,"view_cart"))["items"])
    async def test_group_high_value_and_host_only(self):
        host=await self.token(budget=5000);guest=await self.token(budget=5000)
        group=await self.call(host,"/api/groups",{"name":"Office"});url="/api/groups/"+group["id"]
        await self.call(guest,"/api/groups/join",{"invite":group["invite"]})
        await self.call(guest,url+"/items",{"dish_id":SAFE["id"],"quantity":2000//SAFE["price"]+1})
        await self.call(guest,url+"/merge",status=403)
        await self.call(host,url+"/merge")
        p=await self.call(host,"/api/orders/preview",{})
        self.assertFalse(p["ready_to_place"])
        await self.call(host,"/api/orders",{"confirmation_id":p["confirmation_id"]},status=409)
        ready=await self.call(host,"/api/orders/preview",{"confirmation_id":p["confirmation_id"],"high_value_confirmed":True})
        self.assertTrue(ready["ready_to_place"])
        self.assertGreater((await self.call(host,"/api/orders",{"confirmation_id":ready["confirmation_id"]}))["total"],2000)
if __name__=="__main__":unittest.main(verbosity=2)
