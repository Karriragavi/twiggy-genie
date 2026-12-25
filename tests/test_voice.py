"""Verify bound WAV input and prove offline acoustic input + output when models are installed.
Use --live (or TEST_VOICE_LIVE=true) to require real synthesis/recognition via authenticated HTTPS.
"""
import audioop, io, json, os, sys, unittest, wave
from pathlib import Path
from urllib.parse import urlparse
import httpx
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from twiggy import voice
from twiggy.commerce import DomainError

BASE=os.getenv("TEST_BASE","http://127.0.0.1:8000").rstrip("/")
LIVE=os.getenv("TEST_VOICE_LIVE","false").lower()=="true"
def make_wav(pcm,rate=16000,ch=1,width=2):
    output=io.BytesIO()
    with wave.open(output,"wb") as w:
        w.setnchannels(ch);w.setsampwidth(width);w.setframerate(rate);w.writeframes(pcm)
    return output.getvalue()
def resample_wav(data):
    with wave.open(io.BytesIO(data),"rb") as r:
        assert r.getnchannels()==1 and r.getsampwidth()==2
        pcm=r.readframes(r.getnframes())
        assert len(pcm)>0 and audioop.rms(pcm,2)>0
        assert r.getnframes()/r.getframerate() <=15
        pcm,_=audioop.ratecv(pcm,2,1,r.getframerate(),16000,None)
    return make_wav(pcm)

class InputValidation(unittest.TestCase):
    def test_valid_mono(self):self.assertEqual(voice.read_pcm(make_wav(b"\0\0"*16000)),b"\0\0"*16000)
    def test_reject_malformed_stereo_oversized(self):
        for raw in [b"not a wave",make_wav(b"\0"*64000,ch=2),make_wav(b"\0"*64000,rate=44100),b"x"*(voice.MAX_AUDIO_BYTES+1),make_wav(b"")]:
            with self.assertRaises(DomainError):voice.read_pcm(raw)
    def test_free_only_config(self):
        from unittest.mock import patch
        from twiggy.agent import external_llm_configured
        with patch.dict(os.environ,{"LLM_BASE_URL":"https://openrouter.ai/api/v1","LLM_API_KEY":"test","LLM_MODEL":"paid/model","LLM_FREE_ONLY":"true"}):
            self.assertFalse(external_llm_configured())
            with patch.dict(os.environ,{"LLM_MODEL":"openrouter/free"}):self.assertTrue(external_llm_configured())

@unittest.skipUnless(LIVE,"require live voice explicitly")
class LiveAudio(unittest.TestCase):
    def setUp(self):
        local=urlparse(BASE).hostname in ("localhost","127.0.0.1","::1")
        options={"timeout":60,"verify":os.getenv("TEST_CA_FILE") or True,"trust_env":False,
                 "proxy":None if local else os.getenv("HTTPS_PROXY")}
        self.client=httpx.Client(base_url=BASE,**options)
        r=self.client.post("/api/eval/token",json={"city":"Bengaluru","diet":"veg","allergens":["peanut"],"budget":299})
        r.raise_for_status();self.headers={"Authorization":"Bearer "+r.json()["token"]}
    def tearDown(self):self.client.close()
    def post(self,url,**kw):
        headers={**self.headers,**kw.pop("headers",{})}
        return self.client.post(url,headers=headers,**kw)
    def test_real_voice_and_review(self):
        cap=self.client.get("/api/voice/capabilities",headers=self.headers).json()
        self.assertIn("en-IN",cap["recognition"]);self.assertIn("hi-IN",cap["recognition"]);self.assertIn("en-US",cap["recognition"]);self.assertTrue(cap["synthesis"])
        # This is synthetic speech audio, not a real human microphone. The acoustic
        # recognizer runs against real PCM; there is no mocked transcript.
        r=self.post("/api/voice/synthesize",json={"text":"vegetarian spicy food","language":"en-IN"});r.raise_for_status()
        self.assertTrue(r.headers["content-type"].startswith("audio/wav"))
        wav=resample_wav(r.content)
        r=self.post("/api/voice/transcribe?language=en-IN",headers={"Content-Type":"audio/wav"},content=wav);r.raise_for_status()
        result=r.json();print("ACTUAL ENGLISH AUDIO TRANSCRIPT:",json.dumps(result,ensure_ascii=False))
        self.assertTrue(result["transcript"].strip());self.assertTrue(result["review_required"]);self.assertEqual(result["engine"],"vosk")
        self.assertIn("vegetarian spicy food", [c["text"] for c in result["candidates"]])
        self.assertTrue(result["requires_candidate_choice"])
        # Same Indian-English synthesized waveform that previously failed. The
        # alternate acoustic decoder must include the complete spoken request.
        r=self.post("/api/voice/synthesize",json={"text":"vegetarian spicy food under three hundred no peanuts","language":"en-IN"});r.raise_for_status()
        r=self.post("/api/voice/transcribe?language=en-IN",headers={"Content-Type":"audio/wav"},content=resample_wav(r.content));r.raise_for_status()
        guided=r.json(); print("ACTUAL GUIDED CANDIDATES:",json.dumps(guided,ensure_ascii=False))
        candidate=next(c["text"] for c in guided["candidates"] if c["text"]=="vegetarian spicy food under three hundred no peanuts")
        self.assertTrue(guided["requires_candidate_choice"])
        self.assertEqual(self.client.get("/api/cart",headers=self.headers).json()["items"],[])
        # Simulated explicit candidate review; no auto-submission by ASR.
        r=self.post("/api/chat",json={"text":candidate});r.raise_for_status();selected=r.json()
        self.assertEqual(selected["status"],"preview")
        safe_cart=selected["preview"]["cart"]
        self.assertLess(safe_cart["total"],300)
        for line in safe_cart["items"]:
            self.assertEqual(line["dish"]["veg_type"],"veg");self.assertNotIn("peanut",line["dish"]["allergens"])
            self.assertGreaterEqual(line["dish"]["spice_level"],4)
        self.assertEqual(self.client.get("/api/orders",headers=self.headers).json()["orders"],[])
        self.post("/api/chat",json={"text":"no"}).raise_for_status()
        self.post("/api/chat",json={"text":"clear cart"}).raise_for_status()

        self.assertEqual(self.client.get("/api/cart",headers=self.headers).json()["items"],[])
        self.assertEqual(self.client.get("/api/orders",headers=self.headers).json()["orders"],[])
        # The India-English synthetic voice may be inaccurate; the US English
        # recognizer is a second explicitly selectable option, not a silent
        # change of language. Test a real voice-produced ordering request.
        r=self.post("/api/voice/synthesize",json={"text":"order spicy food","language":"en-US"});r.raise_for_status()
        r=self.post("/api/voice/transcribe?language=en-US",headers={"Content-Type":"audio/wav"},content=resample_wav(r.content));r.raise_for_status()
        american=r.json();print("ACTUAL US ENGLISH AUDIO TRANSCRIPT:",json.dumps(american,ensure_ascii=False))
        self.assertIn("spicy food",american["transcript"]);self.assertTrue(american["review_required"])
        self.assertEqual(self.client.get("/api/cart",headers=self.headers).json()["items"],[])
        reviewed=american["transcript"] # explicit simulated user review, send only after review
        r=self.post("/api/chat",json={"text":reviewed});r.raise_for_status()
        p=r.json();self.assertEqual(p["status"],"preview")
        cart=p["preview"]["cart"];self.assertLess(cart["total"],300)
        for line in cart["items"]:
            self.assertEqual(line["dish"]["veg_type"],"veg");self.assertNotIn("peanut",line["dish"]["allergens"]);self.assertGreaterEqual(line["dish"]["spice_level"],4)
        self.assertEqual(self.client.get("/api/orders",headers=self.headers).json()["orders"],[])
        r=self.post("/api/chat",json={"text":"yes"});r.raise_for_status();self.assertEqual(r.json()["status"],"ordered")
        r=self.post("/api/voice/synthesize",json={"text":"पनीर","language":"hi-IN"});r.raise_for_status()
        r=self.post("/api/voice/transcribe?language=hi-IN",headers={"Content-Type":"audio/wav"},content=resample_wav(r.content));r.raise_for_status()
        print("ACTUAL HINDI AUDIO TRANSCRIPT:",json.dumps(r.json(),ensure_ascii=False))
        self.assertEqual(r.json()["transcript"],"पनीर");self.assertTrue(r.json()["review_required"])
        r=self.post("/api/chat",json={"text":r.json()["transcript"]});r.raise_for_status()
        self.assertEqual(r.json()["status"],"preview")
        # No second order was automatically placed by the audio or reviewed dish.
        self.assertEqual(len(self.client.get("/api/orders",headers=self.headers).json()["orders"]),1)
        r=self.post("/api/chat",json={"text":"no"});self.assertEqual(r.json()["status"],"message")
    def test_live_local_llm_and_confirmation(self):
        health=self.client.get("/health").json()
        self.assertEqual(health["llm_backend"],"flan-t5-small-int8")
        phrase="I want to eat the steamed white savory cakes served with lentil stew"
        r=self.post("/api/chat",json={"text":phrase});r.raise_for_status()
        p=r.json();print("ACTUAL LOCAL LLM:",json.dumps({k:p.get(k) for k in ("llm_used","llm_model","suggested_query","status","cost")},ensure_ascii=False))
        self.assertTrue(p["llm_used"]);self.assertEqual(p["llm_model"],"flan-t5-small-int8")
        self.assertEqual(p["suggested_query"],"idli sambar");self.assertEqual(p["status"],"clarify")
        self.assertEqual(p["cost"],0)
        self.assertEqual(self.client.get("/api/cart",headers=self.headers).json()["items"],[])
        r=self.post("/api/chat",json={"text":"yes"});self.assertEqual(r.json()["status"],"clarify")
        r=self.post("/api/chat",json={"text":"idli sambar"});r.raise_for_status();p=r.json()
        self.assertEqual(p["status"],"preview")
        for line in p["preview"]["cart"]["items"]:
            self.assertEqual(line["dish"]["veg_type"],"veg");self.assertNotIn("peanut",line["dish"]["allergens"])
        self.assertEqual(self.client.get("/api/orders",headers=self.headers).json()["orders"],[])
        r=self.post("/api/chat",json={"text":"yes"});self.assertEqual(r.json()["status"],"ordered")
    def test_semantic_constraints_survive_clarification(self):
        phrase="I want the steamed white savory cakes served with lentil stew under three hundred no peanuts, vegetarian"
        r=self.post("/api/chat",json={"text":phrase});r.raise_for_status();p=r.json()
        print("SEMANTIC WITH CONSTRAINTS:",json.dumps({k:p.get(k) for k in ("llm_used","llm_model","status","suggested_query")}))
        self.assertEqual(p["status"],"clarify");self.assertTrue(p["llm_used"]);self.assertEqual(p["suggested_query"],"idli sambar")
        self.assertEqual(self.client.get("/api/cart",headers=self.headers).json()["items"],[])
        r=self.post("/api/chat",json={"text":"yes"});self.assertEqual(r.json()["status"],"clarify")
        r=self.post("/api/chat",json={"text":"idli sambar"});r.raise_for_status();cart=r.json()["preview"]["cart"]
        self.assertLess(cart["total"],300)
        self.assertEqual(cart["max_total"],299)
        self.assertIn("peanut",cart["excluded_allergens"])
        self.assertEqual(self.client.get("/api/orders",headers=self.headers).json()["orders"],[])
        self.post("/api/chat",json={"text":"no"}).raise_for_status()
    def test_expanded_real_semantic_interpretation(self):
        examples=[("soft sweet fried milk dumplings soaked in syrup","gulab jamun"),("stuffed flatbread with potato cooked on griddle","aloo paratha"),("slow cooked black lentils creamy kidney beans","dal makhani")]
        for phrase,expected in examples:
            self.post("/api/chat/reset").raise_for_status()
            r=self.post("/api/chat",json={"text":phrase});r.raise_for_status();p=r.json()
            print("EXPANDED REAL INFERENCE",expected,p.get("suggested_query"),p.get("suggested_options"),p.get("llm_used"))
            self.assertEqual(p["status"],"clarify");self.assertTrue(p["llm_used"]);self.assertEqual(p["suggested_query"],expected)
            self.assertEqual(self.client.get("/api/cart",headers=self.headers).json()["items"],[])
    def test_auth_and_invalid_audio(self):
        r=self.client.post("/api/voice/transcribe",headers={"Content-Type":"audio/wav"},content=b"bad");self.assertEqual(r.status_code,401)
        r=self.post("/api/voice/transcribe",headers={"Content-Type":"audio/wav"},content=b"bad");self.assertEqual(r.status_code,422)
        r=self.post("/api/voice/transcribe",headers={"Content-Type":"audio/wav"},content=b"x"*(voice.MAX_AUDIO_BYTES+1));self.assertEqual(r.status_code,413)
        r=self.post("/api/voice/synthesize",json={"text":"a"*1001});self.assertEqual(r.status_code,422)

if __name__=="__main__":unittest.main(verbosity=2)
