"""Conservative normalization for spoken English/Hinglish money, quantity and time.

Only numeric phrases in an explicit amount/time/quantity context are rewritten.
No inference is allowed to loosen a user's numeric or food-safety constraints.
"""
import re

SMALL = dict(zip("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), range(20)))
SMALL.update(dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(),range(20,100,10))))
SMALL.update({"ek":1,"do":2,"teen":3,"chaar":4,"char":4,"paanch":5,"panch":5,"das":10,"bees":20,"tees":30,"chaalis":40,"pachaas":50,
              "एक":1,"दो":2,"तीन":3,"चार":4,"पाँच":5,"पांच":5,"दस":10,"बीस":20,"तीस":30,"चालीस":40,"पचास":50})
SCALES={"hundred":100,"thousand":1000,"sau":100,"hazaar":1000,"hazar":1000,"सौ":100,"हज़ार":1000,"हजार":1000}
TOKEN="(?:"+"|".join(sorted([*SMALL,*SCALES],key=len,reverse=True))+r")"
# Require word boundaries to avoid English/Hindi substrings inside food names.
NUMBER=rf"{TOKEN}(?:(?:[ -]+(?:and[ -]+)?){TOKEN}){{0,7}}"
MONEY_PREFIX=r"(?:no more than|at most|not more than|less than|under|below|within|budget(?: of)?|max(?:imum)?|up to|₹|rs\.?|inr)"
MONEY_SUFFIX=r"(?:rupees?|rupaye|rupay|rs\.?|inr|रुपये|रुपए)"
TIME_SUFFIX=r"(?:minutes?|mins?|min|minute|minat|mint|मिनट)"
def number_value(phrase):
    total=part=0;previous=None
    for word in phrase.replace("-"," ").split():
        if word=="and":continue
        if word in SMALL:
            n=SMALL[word]
            # Adjacent small numbers other than tens + unit are ambiguous.
            if previous in SMALL and not (SMALL[previous]>=20 and SMALL[previous]%10==0 and n<10):return None
            part+=n
        elif word in SCALES:
            scale=SCALES[word]
            if scale==100:part=max(part,1)*100
            else:total+=max(part,1)*scale;part=0
        else:return None
        previous=word
    return total+part
def normalize_numbers(text):
    # Thousands separators are only removed in actual numeric strings, never in normal prose.
    text=re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))","",text)
    def replace(m):
        value=number_value(m["number"])
        if value is None:return m[0]
        return (m["before"] or "")+str(value)+(m["after"] or "")
    text=re.sub(rf"(?P<before>{MONEY_PREFIX}\s*(?:₹|rs\.?\s*)?\s*)(?P<number>{NUMBER})\b(?P<after>)",replace,text)
    text=re.sub(rf"(?P<before>)(?<!\w)(?P<number>{NUMBER})(?P<after>\s+{MONEY_SUFFIX}|\s+{TIME_SUFFIX})(?!\w)",replace,text)
    text=re.sub(rf"(?P<before>\b(?:order|add|get me|make it|make that|for)\s+)(?P<number>{NUMBER})\b(?P<after>)",replace,text)
    # When a currency prefix is followed by a bare number, the agent treats it
    # as a cap rather than guessing a quantity. Explicit price phrases win.
    text=re.sub(r"\b(?:half an hour|half hour|aadha ghanta|adhe ghante|आधा घंटा|आधे घंटे)\b","30 minutes",text)
    return text
