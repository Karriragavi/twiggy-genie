"""Deterministic language boundary for allergies, diets and numeric constraints."""
import re
from .models import allergens_normalize

ALLERGEN_PATTERNS={
 "peanut":r"peanuts?|ground[ -]?nuts?|peanut oil|groundnut oil",
 "tree_nut":r"tree[ _-]?nuts?|almonds?|cashews?|walnuts?|pistachios?|hazelnuts?|pecans?",
 "dairy":r"dairy|milk(?: protein| solids)?|lactose|cheese|butter|ghee|curd|yog(?:h)?urt",
 "gluten":r"gluten|wheat(?: flour)?|maida",
 "egg":r"eggs?",
 "soy":r"soy|soya|soybeans?|soya beans?",
 "shellfish":r"shellfish|shrimp[s]?|prawns?|crabs?",
}
TRIGGER=r"(?:no|without|avoid|allergic to|allergy to|intolerant to|intolerance to|free of|cannot eat|can't eat|can not eat|must not contain|don't want|do not want)\s+(?:any |all )?"
def extract_allergens(text):
    found=[]
    for label,pat in ALLERGEN_PATTERNS.items():
        if re.search(rf"\b{TRIGGER}(?:{pat})\b|\b(?:{pat})(?:[ -]free| allergy| intolerance)\b",text):found.append(label)
    if re.search(rf"\b{TRIGGER}nuts?\b|\bnuts?[ -]free\b",text):found.extend(["peanut","tree_nut"])
    # Handle lists in a restrictive phrase, including aliases in later positions.
    for m in re.finditer(rf"\b{TRIGGER}([^.!?;]+)",text):
        prefix=m.group(0)
        clause=m.group(1)
        # Don't misinterpret numeric limits, negated spices, or unrelated negatives as ingredients.
        if re.match(r"(?:more than|less than|spicy|spice|order|thanks|preference|restriction|allergies|problem|rush|delay|need|other|[0-9₹])\b",clause):continue
        # Restriction list ends at a new explicit request/limit. Each standalone
        # unknown allergen must fail closed, not silently become unrestricted.
        segment=re.split(r"\b(?:under|below|within|budget|at most|for|in \d|i am|i'm|please|that|and make|and get|and order|and i|and something|i want|i need|i have)\b",clause,maxsplit=1)[0].strip(" ,")
        pieces=re.split(r"\s*(?:,|\band\b|\bor\b|&|/)\s*",segment)
        for piece in pieces:
            piece=re.sub(r"^(?:no|without|avoid)\s+","",piece.strip())
            if not piece:continue
            matched=False
            for label,pat in ALLERGEN_PATTERNS.items():
                if re.match(rf"(?:{pat})\b",piece):
                    found.append(label);matched=True;break
            if re.match(r"nuts?\b",piece):
                found.extend(["peanut","tree_nut"]);matched=True
            if not matched:
                # Explicit named unknown ingredient; avoid treating general negation as allergy.
                # Phrases like "no chicken" are also unverifiable ingredient exclusions
                # unless the diet is explicitly stated, so fail safely.
                first=re.match(r"[a-z_]+(?:[- ][a-z_]+)?",piece)
                if first and re.match(r"^(?:allergic to|allergy to|intolerant to|intolerance to|cannot eat|can't eat|can not eat|no|without|avoid|free of|must not contain)",prefix):
                    unknown=first[0].split()[0]
                    if unknown not in {"no","more","less","spicy","spice","order","thanks","preference","restriction","allergies","problem","rush","delay","need","other","not","eggetarian","vegetarian","veg","jain","sugar","salt","oil"}:
                        found.append(unknown)
                    # Other untracked ingredients (salt/oil/sugar, meat) are
                    # handled conservatively by the caller as unknown unless
                    # explicit supported dietary requests map to veg.
                    if unknown in {"sugar","salt","oil"}:found.append(unknown)
    return allergens_normalize(found)
