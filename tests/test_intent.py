"""Unit coverage for language normalization and tool-calling adapter trust boundary."""
import os,sys,unittest,json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from twiggy.agent import parse,normalize_language,llm_intent,merge_pending
from twiggy.local_llm import DESCRIPTIONS
from twiggy import contextual
import httpx
class Intent(unittest.IsolatedAsyncioTestCase):
    async def test_constrained_llm_merge(self):
        base=parse("vegetarian spicy under 300, no peanuts")
        result={"query":"dosa","diet":"nonveg","budget":99999,"min_spice":1,"exclude_allergens":["dairy"],"quantity":1}
        def fake(req):
            data=json.loads(req.content);self.assertEqual(data["tool_choice"]["function"]["name"],"interpret_request")
            self.assertNotIn("profile",data);self.assertEqual(data["messages"][-1]["role"],"user")
            return httpx.Response(200,json={"choices":[{"message":{"tool_calls":[{"function":{"arguments":json.dumps(result)}}]}}],"usage":{"prompt_tokens":10,"completion_tokens":5}})
        real=httpx.AsyncClient
        with patch.dict(os.environ,{"LLM_API_KEY":"test-only","LLM_BASE_URL":"https://example.invalid/v1","LLM_MODEL":"mock"}),patch("twiggy.agent.httpx.AsyncClient",side_effect=lambda **kw:real(transport=httpx.MockTransport(fake),**kw)):
            p,cost,used=await llm_intent("vegetarian spicy under 300 no peanuts",base)
            self.assertTrue(used);self.assertEqual((p.diet,p.budget,p.min_spice),("veg",299,4));self.assertEqual(p.exclude_allergens,["dairy","peanut"])
    async def test_provider_failure_does_not_erase_rules(self):
        base=parse("vegetarian under 300 no peanuts");real=httpx.AsyncClient
        with patch.dict(os.environ,{"LLM_API_KEY":"test-only","LLM_BASE_URL":"https://example.invalid/v1","LLM_MODEL":"mock"}),patch("twiggy.agent.httpx.AsyncClient",side_effect=lambda **kw:real(transport=httpx.MockTransport(lambda req:httpx.Response(429)),**kw)):
            p,cost,used=await llm_intent("vegetarian under 300 no peanuts",base)
            self.assertFalse(used);self.assertEqual((p.diet,p.budget,p.exclude_allergens),("veg",299,["peanut"]))
    async def test_hinglish_and_hindi_transcripts(self):
        p=parse("मुझे ३०० रुपये के अंदर तीखा वेज चाहिए, बिना मूंगफली, 30 मिनट")
        self.assertEqual((p.diet,p.budget,p.eta,p.min_spice,p.exclude_allergens),("veg",299,30,4,["peanut"]))
        self.assertEqual(normalize_language("हाँ ऑर्डर कर दो"),"yes")
        self.assertNotEqual(normalize_language("haan, abhi nahi"),"yes")
    async def test_spoken_money_time_quantities(self):
        p=parse("vegetarian spicy food under three hundred and fifty no peanuts within thirty minutes")
        self.assertEqual((p.budget,p.diet,p.eta,p.min_spice,p.exclude_allergens),(349,"veg",30,4,["peanut"]))
        self.assertEqual(parse("within thirty minutes").budget,None)
        self.assertEqual(parse("no more than two thousand five hundred rupees").budget,2500)
        self.assertEqual(parse("under 1").budget,0)
        self.assertEqual(parse("for three hundred rupees").quantity,1)
        self.assertEqual(parse("order ten paneer biryanis").quantity,10)
        self.assertEqual(parse("तीन सौ रुपये के अंदर तीखा वेज चाहिए").budget,299)
        self.assertIsNone(parse("price under three hundred").query)
    async def test_explicit_nonveg_is_not_vegetarian_or_unrestricted(self):
        for text in ("non veg food", "non-vegetarian food", "non veg chahiye", "नॉन वेज चाहिए"):
            p=parse(text);self.assertTrue(p.meat_only,text);self.assertIsNone(p.diet,text)
        p=parse("no non veg");self.assertFalse(p.meat_only);self.assertEqual(p.diet,"veg");self.assertEqual(p.exclude_allergens,[])
        p=parse("I am vegetarian, give me non veg");self.assertTrue(p.meat_only);self.assertEqual(p.diet,"veg")
        p=merge_pending(parse("under 300"),parse("non veg without peanuts").model_dump(),"under 300")
        self.assertTrue(p.meat_only);self.assertEqual(p.exclude_allergens,["peanut"])
    async def test_allergy_aliases_and_unknown_exclusions(self):
        self.assertEqual(parse("allergic to almonds and sesame").exclude_allergens,["sesame","tree_nut"])
        self.assertEqual(parse("without peanuts and no dairy").exclude_allergens,["dairy","peanut"])
        self.assertEqual(parse("no chicken").exclude_allergens,["chicken"])
        self.assertEqual(parse("no meat").diet,"veg")
        self.assertIn("vegan-unverified",parse("vegan food").exclude_allergens)
        self.assertEqual(parse("no more than 300").exclude_allergens,[])
    async def test_pending_constraints_can_only_tighten(self):
        original=parse("vegetarian under three hundred without peanut within thirty minutes")
        revised=merge_pending(parse("idli sambar under 500 no dairy"),original.model_dump(),"idli sambar under 500 no dairy")
        self.assertEqual((revised.query,revised.budget,revised.eta,revised.diet,revised.exclude_allergens),("idli sambar",299,30,"veg",["dairy","peanut"]))
    async def test_semantic_catalogue_coverage(self):
        path=Path(__file__).resolve().parents[1]/"data/dishes.json"
        families={d["name"].split(" (")[0].lower() for d in json.loads(path.read_text())}
        self.assertEqual(families,set(DESCRIPTIONS))
    async def test_weather_unavailable_proxy_falls_back(self):
        with patch.dict(os.environ,{"TWIGGY_WEATHER_ENABLED":"true"}),patch("twiggy.contextual.httpx.Client",side_effect=ImportError("proxy unavailable")):
            contextual.cache.clear()
            self.assertIsNone(contextual.get_weather("Pune"))
    async def test_weather_mock_and_attribution(self):
        real=httpx.Client
        def fake(req):
            self.assertEqual(req.url.host,"api.open-meteo.com")
            self.assertEqual(set(req.url.params.keys()),{"latitude","longitude","current","timezone"})
            return httpx.Response(200,json={"current":{"temperature_2m":18,"precipitation":2,"weather_code":61}})
        with patch.dict(os.environ,{"TWIGGY_WEATHER_ENABLED":"true"}),patch("twiggy.contextual.httpx.Client",side_effect=lambda **kw:real(transport=httpx.MockTransport(fake),**kw)):
            contextual.cache.clear()
            self.assertEqual(contextual.get_weather("Pune"),("rainy","Rainy · 18°C"))
if __name__=="__main__":unittest.main(verbosity=2)
