from typing import Literal, Annotated
from pydantic import BaseModel, Field, field_validator, model_validator

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
VegType = Literal["veg", "egg", "nonveg"]
CITIES = {"Bengaluru": (12.968,77.5871), "Mumbai": (19.059,72.8782), "Delhi": (28.6225,77.2146), "Hyderabad": (17.3892,78.4804), "Chennai": (13.0689,80.2747), "Pune": (18.5116,73.8745)}
ALIASES = {"peanuts":"peanut","groundnut":"peanut","groundnuts":"peanut","tree nuts":"tree_nut","tree nut":"tree_nut","nuts":"tree_nut","tree_nuts":"tree_nut","milk":"dairy","lactose":"dairy","eggs":"egg","wheat":"gluten","soya":"soy","prawns":"shellfish","shrimp":"shellfish","crab":"shellfish","prawn":"shellfish","crabs":"shellfish","shrimps":"shellfish","almond":"tree_nut","almonds":"tree_nut","cashew":"tree_nut","cashews":"tree_nut","walnut":"tree_nut","walnuts":"tree_nut","pistachio":"tree_nut","pistachios":"tree_nut","hazelnut":"tree_nut","hazelnuts":"tree_nut","pecan":"tree_nut","pecans":"tree_nut","ground nut":"peanut","ground nuts":"peanut","ground-nut":"peanut","ground-nuts":"peanut","peanut oil":"peanut","groundnut oil":"peanut","soybean":"soy","soybeans":"soy","soya bean":"soy","soya beans":"soy","milk protein":"dairy","milk solids":"dairy","cheese":"dairy","butter":"dairy","ghee":"dairy","curd":"dairy","yogurt":"dairy","yoghurt":"dairy","wheat flour":"gluten","maida":"gluten"}
KNOWN_ALLERGENS = {"peanut","tree_nut","dairy","egg","gluten","soy","shellfish"}

def allergens_normalize(items):
    normalized=set()
    for item in items:
        value=str(item).strip().lower()
        if not value: continue
        if value in ("nuts","nut","all nuts"): normalized.update(("peanut","tree_nut"))
        else: normalized.add(ALIASES.get(value,value))
    return sorted(normalized)

class Profile(BaseModel):
    diet: Diet = "nonveg"
    allergens: list[str] = Field(default_factory=list, max_length=30)
    city: str = "Bengaluru"
    budget: int = Field(default=500, ge=1, le=100000)
    address: str = Field(default="", max_length=300)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)

    @field_validator("city")
    @classmethod
    def city_known(cls, v):
        aliases = {"bangalore":"Bengaluru","bombay":"Mumbai","new delhi":"Delhi","madras":"Chennai"}
        v = aliases.get(v.strip().lower(), v.strip().title())
        if v not in CITIES: raise ValueError("Choose one of: " + ", ".join(CITIES))
        return v

    @field_validator("allergens")
    @classmethod
    def normalize(cls,v):
        return allergens_normalize(v)

    @model_validator(mode="after")
    def location(self):
        if (self.lat is None) != (self.lng is None): raise ValueError("Provide both latitude and longitude")
        if self.lat is None: self.lat,self.lng = CITIES[self.city]
        if not self.address: self.address = f"{self.city} city centre (demo address)"
        return self

class Signup(BaseModel):
    email: str = Field(min_length=3,max_length=254)
    password: str = Field(min_length=8,max_length=128)
    name: str = Field(min_length=1,max_length=80)
    profile: Profile

class Login(BaseModel):
    email: str
    password: str = Field(max_length=128)

class Dish(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: VegType
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int
    available: bool
    restaurant_name: str
    cuisine: str
    city: str

class Restaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float
    eta_minutes: int | None
    description: str
    matching_dishes: list[Dish]

class SearchResult(BaseModel):
    restaurants: list[Restaurant]
    count: int
    profile: Profile

class MenuResult(BaseModel):
    restaurant: Restaurant
    dishes: list[Dish]

class CartItem(BaseModel):
    dish: Dish
    quantity: int
    subtotal: int

class Cart(BaseModel):
    items: list[CartItem]
    total: int
    currency: str = "INR"
    budget: int
    eta_minutes: int
    revision: int
    address: str
    requires_extra_confirmation: bool
    max_total: int | None = None
    required_diets: list[Diet] = Field(default_factory=list)
    excluded_allergens: list[str] = Field(default_factory=list)
    max_eta_minutes: int | None = None
    note: str = "Demo prices are inclusive; allergen labels cannot guarantee absence of cross-contact."

class Preview(BaseModel):
    confirmation_id: str
    expires_at: float
    cart: Cart
    requires_extra_confirmation: bool
    ready_to_place: bool
    message: str

class Order(BaseModel):
    id: str
    status: Literal["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED","CANCELLED"]
    items: list[CartItem]
    total: int
    currency: str = "INR"
    address: str
    eta_minutes: int
    created_at: float
    status_history: list[str]
    simulated: bool = True

class OrderList(BaseModel):
    orders: list[Order]

class SearchArgs(BaseModel):
    query: str | None = None
    cuisine: str | None = None
    city: str | None = None
    diet: Diet | None = None
    veg_only: bool | None = None
    veg_type: Literal["veg", "egg", "nonveg"] | None = Field(default=None, description="Exact dish category, in addition to the authenticated profile diet restrictions")
    jain_friendly: bool | None = None
    exclude_allergens: list[str] = Field(default_factory=list)
    max_price: int | None = Field(default=None, ge=1)
    min_rating: float | None = Field(default=None, ge=0, le=5)
    max_eta_minutes: int | None = Field(default=None, ge=1)
    min_spice: int | None = Field(default=None, ge=1, le=5)
    max_spice: int | None = Field(default=None, ge=1, le=5)
    open_only: bool = True
    restaurant_id: str | None = None
    limit: int = Field(default=20, ge=1, le=120)
    sort_by: Literal["rating", "price"] = "rating"

class AddArgs(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=100)
    max_total: int | None = Field(default=None, ge=1)
    diet: Diet | None = None
    exclude_allergens: list[str] = Field(default_factory=list)
    max_eta_minutes: int | None = Field(default=None, ge=1)
    replace_dish_id: str | None = None
    set_quantity: bool = False
    expected_revision: int | None = Field(default=None, ge=0)

class ChatRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1500)

class GroupCreate(BaseModel):
    name: str = Field(default="Group meal",min_length=1,max_length=80)

class GroupJoin(BaseModel):
    invite: str = Field(min_length=20,max_length=100)

class GroupAdd(BaseModel):
    dish_id: str
    quantity: int = Field(ge=0,le=100)

class GroupLine(BaseModel):
    participant: str
    mine: bool
    dish: Dish
    quantity: int
    subtotal: int

class GroupView(BaseModel):
    id: str
    name: str
    owner: bool
    status: Literal["OPEN","IMPORTED","ORDERED","CLOSED"]
    member_count: int
    expires_at: float
    total: int
    items: list[GroupLine]
    invite: str | None = None
    note: str = "Each participant's diet and allergens and the host's constraints are rechecked at checkout. Only the host can check out."
