"""Persistent commerce domain. All mutations are atomic and scoped to authenticated users."""
import os, time, json, math, secrets, hashlib, hmac, sqlite3, threading, re
from pathlib import Path
from contextlib import contextmanager
from .models import *

DATA = Path(__file__).resolve().parents[1] / "data"
RESTAURANTS = {r["id"]:r for r in json.loads((DATA/"restaurants.json").read_text())}
DISHES = {d["id"]:d for d in json.loads((DATA/"dishes.json").read_text())}
MENUS = {r:[d for d in DISHES.values() if d["restaurant_id"]==r] for r in RESTAURANTS}
DB = os.getenv("TWIGGY_DB", str(Path(__file__).resolve().parents[1]/"twiggy.db"))
STAGES = ["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED"]
STEP_SECONDS = max(1,float(os.getenv("TWIGGY_SIM_STEP_SECONDS","12")))
TTL = 300
TOKEN_TTL = 86400*7

class DomainError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message); self.status=status

@contextmanager
def db(write=False):
    conn=sqlite3.connect(DB, timeout=20, isolation_level=None)
    conn.row_factory=sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback(); raise
    finally: conn.close()

def init():
    Path(DB).parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(DB) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, email TEXT UNIQUE, name TEXT NOT NULL, password TEXT, profile TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0, constraints TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS tokens (hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS carts (user_id TEXT NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0), PRIMARY KEY(user_id,dish_id));
        CREATE TABLE IF NOT EXISTS confirmations (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), revision INTEGER NOT NULL, digest TEXT NOT NULL, expires REAL NOT NULL, stage INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), payload TEXT NOT NULL, created REAL NOT NULL, status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS groups (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES users(id), name TEXT NOT NULL, invite_hash TEXT UNIQUE, expires REAL NOT NULL, status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS group_members (group_id TEXT NOT NULL REFERENCES groups(id), user_id TEXT NOT NULL REFERENCES users(id), PRIMARY KEY(group_id,user_id));
        CREATE TABLE IF NOT EXISTS group_items (group_id TEXT NOT NULL, user_id TEXT NOT NULL, dish_id TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 100), PRIMARY KEY(group_id,user_id,dish_id), FOREIGN KEY(group_id,user_id) REFERENCES group_members(group_id,user_id));
        CREATE TABLE IF NOT EXISTS chat_state (user_id TEXT PRIMARY KEY REFERENCES users(id), state TEXT NOT NULL);
        """)

def hash_token(token): return hashlib.sha256(token.encode()).hexdigest()
def password_hash(password, salt=None):
    salt=salt or secrets.token_hex(16)
    return salt+":"+hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=2**14,r=8,p=1).hex()

def issue(c,uid):
    token=secrets.token_urlsafe(32)
    c.execute("INSERT INTO tokens VALUES (?,?,?)",(hash_token(token),uid,time.time()+TOKEN_TTL))
    return token

def create_user(profile, email=None, password=None, name="Guest"):
    uid=secrets.token_hex(16)
    if email: 
        email=email.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",email): raise DomainError("Enter a valid email")
    pw=password_hash(password) if password else None
    try:
        with db(True) as c:
            c.execute("INSERT INTO users(id,email,name,password,profile) VALUES(?,?,?,?,?)",(uid,email,name,pw,profile.model_dump_json()))
            return issue(c,uid)
    except sqlite3.IntegrityError: raise DomainError("Account already exists",409)

def login(email,password):
    with db(True) as c:
        row=c.execute("SELECT * FROM users WHERE email=?",(email.strip().lower(),)).fetchone()
        stored=row["password"] if row and row["password"] else "00"*16+":"+"00"*64
        if not hmac.compare_digest(stored,password_hash(password,stored.split(":")[0])) or not row: raise DomainError("Invalid email or password",401)
        return issue(c,row["id"])

def authenticate(token):
    if not token: return None
    with db() as c:
        row=c.execute("SELECT user_id,expires FROM tokens WHERE hash=? AND expires>?",(hash_token(token),time.time())).fetchone()
        return (row["user_id"],int(row["expires"])) if row else None

def logout(token):
    with db(True) as c: c.execute("DELETE FROM tokens WHERE hash=?",(hash_token(token),))

def user(c,uid):
    r=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
    if not r: raise DomainError("Unauthorized",401)
    return r

def profile(c,uid): return Profile.model_validate_json(user(c,uid)["profile"])
def get_profile(uid):
    with db() as c: return profile(c,uid)

def update_profile(uid,p):
    with db(True) as c:
        # Profile changes invalidate all pending previews and reset incompatible cart.
        c.execute("DELETE FROM carts WHERE user_id=?",(uid,))
        c.execute("UPDATE users SET profile=?,revision=revision+1,constraints='{}' WHERE id=?",(p.model_dump_json(),uid))
        c.execute("DELETE FROM chat_state WHERE user_id=?",(uid,))
    return p

def distance(r,p):
    a,b=math.radians(r["lat"]),math.radians(p.lat)
    dlat=b-a; dlng=math.radians(p.lng-r["lng"])
    h=math.sin(dlat/2)**2+math.cos(a)*math.cos(b)*math.sin(dlng/2)**2
    return 6371*2*math.asin(min(1,math.sqrt(h)))

def eta(d,r,p):
    # 25 km/h urban rider plus 3-minute pickup overhead
    return d["prep_minutes"]+math.ceil(distance(r,p)/25*60)+3

def diet_ok(d,diet):
    return diet is None or diet=="nonveg" or (diet=="eggetarian" and d["veg_type"] in ("veg","egg")) or (diet=="veg" and d["veg_type"]=="veg") or (diet=="jain" and d["veg_type"]=="veg" and d["jain_friendly"])

def safety_error(d,r,p,extra_diets=(),extra_allergens=()):
    if not r["is_open"]: return "Restaurant is closed"
    if r["city"]!=p.city: return "Restaurant is outside your delivery city"
    if not all(diet_ok(d,x) for x in [p.diet,*extra_diets]): return "Dish conflicts with your dietary preferences"
    excluded=set(allergens_normalize([*p.allergens,*extra_allergens]))
    # Fail closed on allergies absent from the catalogue taxonomy.
    if excluded-KNOWN_ALLERGENS: return "Catalogue cannot verify an excluded allergen"
    if excluded & set(d["allergens"]): return "Dish contains a restricted allergen"
    return None

def as_dish(d,r,p):
    return Dish(**d,eta_minutes=eta(d,r,p),available=not bool(safety_error(d,r,p)),restaurant_name=r["name"],cuisine=r["cuisine"],city=r["city"])

def as_restaurant(r,p,matched):
    return Restaurant(id=r["id"],name=r["name"],city=r["city"],cuisine=r["cuisine"],rating=r["rating"],open_hours=r["open_hours"],is_open=r["is_open"],price_band=r["price_band"],distance_km=round(distance(r,p),2),eta_minutes=min((d.eta_minutes for d in matched),default=None),description=f'{r["cuisine"]} restaurant in {r["city"]}.',matching_dishes=matched[:8])

def search(uid,args:SearchArgs):
    p=get_profile(uid)
    if args.city and args.city.strip().lower()!=p.city.lower(): return SearchResult(restaurants=[],count=0,profile=p)
    result=[]
    q=(args.query or "").strip().lower()
    extra_diets=[args.diet, "veg" if args.veg_only else None, "jain" if args.jain_friendly else None]
    for r in RESTAURANTS.values():
        if r["city"]!=p.city or (args.open_only and not r["is_open"]): continue
        if args.restaurant_id and r["id"]!=args.restaurant_id: continue
        if args.cuisine and args.cuisine.lower() not in r["cuisine"].lower(): continue
        if args.min_rating is not None and r["rating"]<args.min_rating: continue
        matched=[]
        for d in MENUS[r["id"]]:
            if args.veg_type and d["veg_type"]!=args.veg_type: continue
            if q and q not in d["name"].lower() and q not in r["name"].lower() and q not in r["cuisine"].lower(): continue
            err=safety_error(d,r,p,extra_diets,args.exclude_allergens)
            if err and not (err=="Restaurant is closed" and not args.open_only and not safety_error(d,{**r,"is_open":True},p,extra_diets,args.exclude_allergens)): continue
            if args.max_price is not None and d["price"]>args.max_price: continue
            if args.max_eta_minutes is not None and eta(d,r,p)>args.max_eta_minutes: continue
            if args.min_spice is not None and d["spice_level"]<args.min_spice: continue
            if args.max_spice is not None and d["spice_level"]>args.max_spice: continue
            matched.append(as_dish(d,r,p))
        if matched:
            matched.sort(key=(lambda d:(d.price,-d.rating,d.eta_minutes,d.id)) if args.sort_by=="price" else (lambda d:(-d.rating,d.eta_minutes,d.price,d.id)))
            result.append(as_restaurant(r,p,matched))
    result.sort(key=(lambda r:(not r.is_open,r.matching_dishes[0].price,-r.rating,r.id)) if args.sort_by=="price" else (lambda r:(not r.is_open,-r.rating,r.eta_minutes or 999,r.id)))
    return SearchResult(restaurants=result[:args.limit],count=len(result),profile=p)

def menu(uid,restaurant_id):
    p=get_profile(uid); r=RESTAURANTS.get(restaurant_id)
    if not r or r["city"]!=p.city: raise DomainError("Restaurant not found in your city",404)
    dishes=[as_dish(d,r,p) for d in MENUS[r["id"]]]
    return MenuResult(restaurant=as_restaurant(r,p,[d for d in dishes if d.available]),dishes=dishes)

def cart(c,uid):
    u=user(c,uid); p=Profile.model_validate_json(u["profile"]); rules=json.loads(u["constraints"])
    items=[]
    for row in c.execute("SELECT dish_id,quantity FROM carts WHERE user_id=? ORDER BY dish_id",(uid,)):
        d=DISHES[row["dish_id"]]; r=RESTAURANTS[d["restaurant_id"]]
        items.append(CartItem(dish=as_dish(d,r,p),quantity=row["quantity"],subtotal=d["price"]*row["quantity"]))
    total=sum(x.subtotal for x in items)
    return Cart(items=items,total=total,budget=p.budget,eta_minutes=max((x.dish.eta_minutes for x in items),default=0),revision=u["revision"],address=p.address,requires_extra_confirmation=total>2000,max_total=rules.get("max_total"),required_diets=rules.get("diets",[]),excluded_allergens=rules.get("allergens",[]),max_eta_minutes=rules.get("max_eta_minutes"))

def view(uid):
    with db() as c: return cart(c,uid)

def validate_cart(c,uid,items,rules):
    if items and rules.get("group_id"):
        from .groups import validate_import
        validate_import(c,uid,rules["group_id"],items)
    p=profile(c,uid)
    total=0
    for dish_id,qty in items.items():
        d=DISHES.get(dish_id)
        if not d: raise DomainError("Dish not found",404)
        r=RESTAURANTS[d["restaurant_id"]]
        err=safety_error(d,r,p,rules.get("diets",[]),rules.get("allergens",[]))
        if err: raise DomainError(err)
        if rules.get("max_eta_minutes") and eta(d,r,p)>rules["max_eta_minutes"]: raise DomainError("Dish exceeds the requested delivery time")
        if not 1<=qty<=100: raise DomainError("Quantity must be between 1 and 100")
        total+=d["price"]*qty
    cap=min(p.budget,rules.get("max_total",p.budget))
    if total>cap: raise DomainError(f"Cart total ₹{total} exceeds budget ₹{cap}. Update your profile budget explicitly before ordering if you want to spend more.")
    return total

def save_cart(c,uid,items,rules):
    validate_cart(c,uid,items,rules)
    c.execute("DELETE FROM carts WHERE user_id=?",(uid,))
    c.executemany("INSERT INTO carts VALUES(?,?,?)",[(uid,d,q) for d,q in items.items()])
    c.execute("UPDATE users SET revision=revision+1,constraints=? WHERE id=?",(json.dumps(rules if items else {}),uid))
    return cart(c,uid)

def add(uid,a:AddArgs):
    with db(True) as c:
        if a.expected_revision is not None and user(c,uid)["revision"]!=a.expected_revision:
            raise DomainError("Cart changed since your quote. Request fresh options.",409)
        items={x["dish_id"]:x["quantity"] for x in c.execute("SELECT * FROM carts WHERE user_id=?",(uid,))}
        rules=json.loads(user(c,uid)["constraints"])
        if a.max_total is not None: rules["max_total"]=min(a.max_total,rules.get("max_total",a.max_total))
        if a.max_eta_minutes is not None: rules["max_eta_minutes"]=min(a.max_eta_minutes,rules.get("max_eta_minutes",a.max_eta_minutes))
        if a.diet: rules["diets"]=sorted(set(rules.get("diets",[])+[a.diet]))
        rules["allergens"]=allergens_normalize(rules.get("allergens",[])+a.exclude_allergens)
        if a.replace_dish_id:
            if a.replace_dish_id not in items: raise DomainError("Dish to replace is not in your cart",404)
            items.pop(a.replace_dish_id)
        items[a.dish_id]=a.quantity if a.set_quantity else items.get(a.dish_id,0)+a.quantity
        return save_cart(c,uid,items,rules)

def remove(uid,dish_id=None):
    with db(True) as c:
        items={x["dish_id"]:x["quantity"] for x in c.execute("SELECT * FROM carts WHERE user_id=?",(uid,))}
        if dish_id:
            if dish_id not in items: raise DomainError("Dish not in cart",404)
            items.pop(dish_id)
        else: items={}
        return save_cart(c,uid,items,json.loads(user(c,uid)["constraints"]))

def digest(ct):
    return hashlib.sha256(ct.model_dump_json().encode()).hexdigest()

def validate_current(c,uid):
    ct=cart(c,uid)
    if not ct.items: raise DomainError("Cart is empty")
    validate_cart(c,uid,{x.dish.id:x.quantity for x in ct.items},json.loads(user(c,uid)["constraints"]))
    return ct

def check_confirmation(c,uid,cid,ct):
    row=c.execute("SELECT * FROM confirmations WHERE id=? AND user_id=?",(cid,uid)).fetchone()
    if not row or row["used"] or row["expires"]<=time.time() or row["revision"]!=ct.revision or row["digest"]!=digest(ct):
        raise DomainError("Invalid, expired, used, or stale confirmation. Preview the current cart again.",409)
    return row

def preview(uid,confirmation_id=None,high_value_confirmed=False):
    with db(True) as c:
        ct=validate_current(c,uid)
        stage=1 if ct.total>2000 else 2
        if high_value_confirmed:
            if not confirmation_id or ct.total<=2000: raise DomainError("A valid high-value preview is required")
            old=check_confirmation(c,uid,confirmation_id,ct)
            if old["stage"]!=1: raise DomainError("High-value approval already completed")
            c.execute("UPDATE confirmations SET used=1 WHERE id=?",(confirmation_id,))
            stage=2
        cid=secrets.token_urlsafe(24); expires=time.time()+TTL
        c.execute("INSERT INTO confirmations VALUES(?,?,?,?,?,?,0)",(cid,uid,ct.revision,digest(ct),expires,stage))
        return Preview(confirmation_id=cid,expires_at=expires,cart=ct,requires_extra_confirmation=stage==1,ready_to_place=stage==2,message="Extra explicit approval required for orders above ₹2,000." if stage==1 else "Review this exact cart and obtain explicit user approval before placing.")

def place(uid,confirmation_id):
    with db(True) as c:
        ct=validate_current(c,uid)
        row=check_confirmation(c,uid,confirmation_id,ct)
        if row["stage"]!=2: raise DomainError("Orders above ₹2,000 need a second explicit approval and new preview.",409)
        c.execute("UPDATE confirmations SET used=1 WHERE id=?",(confirmation_id,))
        oid="TW-"+secrets.token_hex(6).upper()
        order=Order(id=oid,status="PLACED",items=ct.items,total=ct.total,address=ct.address,eta_minutes=ct.eta_minutes,created_at=time.time(),status_history=["PLACED"])
        c.execute("INSERT INTO orders VALUES(?,?,?,?,?)",(oid,uid,order.model_dump_json(),order.created_at,"PLACED"))
        group_id=json.loads(user(c,uid)["constraints"]).get("group_id")
        if group_id:c.execute("UPDATE groups SET status='ORDERED' WHERE id=? AND owner_id=?",(group_id,uid))
        c.execute("DELETE FROM carts WHERE user_id=?",(uid,))
        c.execute("UPDATE users SET revision=revision+1,constraints='{}' WHERE id=?",(uid,))
        return order

def materialize_order(row):
    o=Order.model_validate_json(row["payload"])
    if row["status"]=="CANCELLED":
        o.status="CANCELLED"; o.status_history.append("CANCELLED")
    else:
        i=min(4,int((time.time()-row["created"])/STEP_SECONDS)); o.status=STAGES[i]; o.status_history=STAGES[:i+1]
    return o

def track(uid,order_id):
    with db() as c:
        row=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(order_id,uid)).fetchone()
        if not row: raise DomainError("Order not found",404)
        return materialize_order(row)

def cancel(uid,order_id):
    with db(True) as c:
        row=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(order_id,uid)).fetchone()
        if not row: raise DomainError("Order not found",404)
        o=materialize_order(row)
        if o.status=="CANCELLED": return o
        if o.status not in ("PLACED","ACCEPTED"): raise DomainError("Only placed or accepted orders may be cancelled",409)
        c.execute("UPDATE orders SET status='CANCELLED',payload=? WHERE id=?",(o.model_dump_json(),order_id))
        return materialize_order(c.execute("SELECT * FROM orders WHERE id=?",(order_id,)).fetchone())

def orders(uid):
    with db() as c: return OrderList(orders=[materialize_order(r) for r in c.execute("SELECT * FROM orders WHERE user_id=? ORDER BY created DESC LIMIT 20",(uid,))])

def chat_state(uid):
    with db() as c:
        r=c.execute("SELECT state FROM chat_state WHERE user_id=?",(uid,)).fetchone()
        return json.loads(r[0]) if r else {}

def set_chat_state(uid,state):
    with db(True) as c: c.execute("INSERT INTO chat_state VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET state=excluded.state",(uid,json.dumps(state)))
