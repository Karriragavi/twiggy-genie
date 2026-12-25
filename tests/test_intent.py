"""Unit coverage for language normalization and tool-calling adapter trust boundary."""
import os,sys,unittest,json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from twiggy.agent import parse,normalize_language,llm_intent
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
