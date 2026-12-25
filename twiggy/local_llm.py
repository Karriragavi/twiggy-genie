"""No-key CPU language-model inference with a narrow, typed output boundary.

Quantized FLAN-T5-small (Apache-2.0) is an instruction-tuned encoder-decoder
language model. We use actual autoregressive generation, not canned responses.
Only a short food query may be proposed; tool execution remains in agent.py.
"""
import json
import os
import re
import sys
import subprocess
from .inference import slot
from pathlib import Path

MODEL = "flan-t5-small-int8"
FILES = ("tokenizer.json", "encoder_model_quantized.onnx", "decoder_model_quantized.onnx")
# Static vocabulary, not untrusted restaurant descriptions.
# Candidate retrieval is deliberately conservative: a dish must have two
# independent descriptive anchors before we ask the language model to classify.
DESCRIPTIONS = {
    "idli sambar": "steamed soft savoury cake cakes lentil white fluffy stew breakfast",
    "masala dosa": "crispy thin fermented crepe pancake potato filling folded breakfast",
    "medu vada": "fried doughnut donut lentil fritter ring crunchy savoury breakfast",
    "rava upma": "semolina savoury porridge breakfast cooked mustard",
    "veg thali": "platter assortment meal lentils breads vegetables complete",
    "veg dum biryani": "layered fragrant aromatic basmati pot vegetable saffron",
    "paneer biryani": "layered aromatic cottage cheese basmati saffron",
    "hyderabadi chicken biryani": "layered aromatic poultry basmati saffron",
    "mutton biryani": "layered aromatic lamb goat basmati saffron",
    "veg hakka noodles": "stir-fried long strands wheat dough wok vegetables",
    "chilli paneer": "cottage cheese cubes capsicum pepper tangy wok",
    "veg manchurian": "vegetable fried balls gravy indo-chinese",
    "pav bhaji": "buttery buns mashed vegetables bread mash",
    "bhel puri": "puffed grains crunchy tangy chutney chaat",
    "millet khichdi": "millet lentil porridge comforting grain",
    "sprouts chaat": "sprouted beans legumes crunchy tangy",
    "quinoa salad": "quinoa greens leafy grain bowl",
    "paneer tikka salad": "grilled cottage cheese greens leaves",
    "grilled chicken bowl": "grilled poultry protein bowl roasted",
    "fish fry": "crispy battered fish fried fillet",
    "prawn curry": "shrimp seafood coconut gravy crustacean",
    "crab masala": "crab shellfish crustacean gravy claw",
    "gulab jamun": "sweet fried milk dumplings soaked syrup balls",
    "rasmalai": "sweet cheese discs creamy cardamom saffron milk",
    "fruit custard": "chilled creamy fruit custard dessert",
    "chocolate brownie": "chocolate fudge baked cocoa square dessert",
    "lemon rice": "citrus yellow tangy lemon tempered grains",
    "chettinad chicken": "poultry pepper aromatic tamil curry",
    "aloo paratha": "stuffed flatbread wheat potato griddle flaky breakfast",
    "butter chicken": "creamy tomato butter poultry tandoori gravy",
    "chicken kathi roll": "poultry wrap flatbread street filling rolled",
    "chole bhature": "chickpea chickpeas curry puffed fried leavened bread",
    "dabeli": "kutch buns potato pomegranate tangy stuffed sweet",
    "dal makhani": "slow cooked black lentils creamy buttery kidney beans",
    "egg biryani": "aromatic layered basmati boiled eggs spices pot",
    "egg fried rice": "stir-fried scrambled eggs grains wok",
    "jeera rice": "cumin fragrant basmati tempered grains",
    "kadai paneer": "cottage cheese capsicum tomatoes wok dry masala",
    "kung pao chicken": "poultry peanuts chilli sichuan wok spicy",
    "mysore masala dosa": "crispy crepe red chutney potato fermented pancake",
    "paneer butter masala": "cottage cheese creamy buttery tomato gravy",
    "pani puri": "hollow crispy balls tangy tamarind water street snack",
    "peanut chikki": "groundnut jaggery brittle crunchy sweet bar",
    "rogan josh": "kashmiri lamb goat red aromatic meat curry",
    "schezwan fried rice": "stir-fried red chilli garlic wok grains",
    "vada pav": "potato fritter bun garlic chutney mumbai snack",
}
QUERIES=tuple(DESCRIPTIONS)
def anchors(text):
    # Negative/exclusion phrases and generic spice/diet/budget words are
    # constraints, not semantic clues to a dish. In particular "spicy food,
    # no peanuts" must not be interpreted as a peanut-containing dish.
    descriptors=re.sub(r"\b(?:no|without|avoid|allergic to|intolerant to|cannot eat|can't eat|free of)\s+(?:any |all )?[^,.;!?]+"," ",text.lower())
    words=set(re.findall(r"[a-z]+(?:-[a-z]+)?",descriptors))
    words-={"spicy","mild","hot","light","vegetarian","nonveg","vegan","jain","food","meal","lunch","dinner","breakfast","under","budget","rupees","minutes","one","two","three","four","five","hundred","thousand"}
    # Normalize common descriptive plurals; never infer constraint values.
    words.update(w[:-1] for w in list(words) if w.endswith("s") and len(w)>4)
    words.update(w.replace("-","") for w in list(words) if "-" in w)
    scores=[(len(words & set(desc.split())),name) for name,desc in DESCRIPTIONS.items()]
    scores.sort(reverse=True)
    if scores[0][0]<2:return []
    # Only candidates within one point of the strongest lexical retrieval.
    return [name for score,name in scores if score>=max(2,scores[0][0]-1)][:3]
def model_dir():return Path(os.getenv("TWIGGY_LOCAL_LLM_DIR","/app/local-llm"))
def configured():
    return os.getenv("TWIGGY_LOCAL_LLM_ENABLED","true").lower()=="true" and all((model_dir()/f).is_file() for f in FILES)

def generate(text):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer
    if not configured():raise RuntimeError("model unavailable")
    options_list=anchors(text)
    if not options_list:return {"query":None,"model":MODEL,"inferred":False}
    path=model_dir()
    tokenizer=Tokenizer.from_file(str(path/"tokenizer.json"))
    options=ort.SessionOptions()
    options.intra_op_num_threads=2
    options.inter_op_num_threads=1
    options.enable_cpu_mem_arena=False
    options.log_severity_level=3
    encoder=ort.InferenceSession(str(path/"encoder_model_quantized.onnx"),sess_options=options,providers=["CPUExecutionProvider"])
    decoder=ort.InferenceSession(str(path/"decoder_model_quantized.onnx"),sess_options=options,providers=["CPUExecutionProvider"])
    prompt=("Match a diner's description to the best food name. Answer with exactly one of these foods, or unknown if unclear.\nOptions: "
            +", ".join(options_list+["unknown"])+".\nDiner: "+text[:500]+"\nFood:")
    ids=tokenizer.encode(prompt).ids[:512]
    mask=np.ones((1,len(ids)),dtype=np.int64)
    hidden=encoder.run(["last_hidden_state"],{"input_ids":np.array([ids],dtype=np.int64),"attention_mask":mask})[0]
    sequence=[0]  # T5 decoder start token (pad)
    for _ in range(18):
        logits=decoder.run(["logits"],{"encoder_attention_mask":mask,"input_ids":np.array([sequence],dtype=np.int64),"encoder_hidden_states":hidden})[0]
        token=int(np.argmax(logits[0,-1]))
        if token==1:break # EOS
        sequence.append(token)
    prediction=tokenizer.decode(sequence,skip_special_tokens=True).lower().strip().rstrip(".")
    prediction=re.sub(r"\s+"," ",prediction)
    return {"query":prediction if prediction in options_list else None,
            "model":MODEL,"inferred":True}

def interpret(text):
    """Run a short isolated CPU task, returning only an allowlisted typed query."""
    if not configured() or not anchors(text) or not slot.acquire(blocking=False):return None
    try:
        result=subprocess.run([sys.executable,"-m","twiggy.local_llm"],input=text[:1500],
                              text=True,capture_output=True,timeout=15,check=True)
        model_result=json.loads(result.stdout)
        if model_result.get("inferred") and model_result.get("model")==MODEL:
            q=model_result.get("query")
            return {"query":q if q in anchors(text) else None,"model":MODEL,"options":anchors(text)}
    except (subprocess.SubprocessError,ValueError,OSError):
        return None
    finally:slot.release()

if __name__=="__main__":
    raw=sys.stdin.read(2000)
    print(json.dumps(generate(raw)))
