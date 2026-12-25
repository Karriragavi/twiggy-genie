"""Shared invitations and individual selections. All writes serialized in SQLite.
No invite, member or order data is exposed to nonmembers, and no group bypasses preview.
"""
import json,secrets,time
from collections import Counter
from . import commerce as c
from .models import GroupView, GroupLine

def row(db,uid,gid):
    r=db.execute("SELECT g.* FROM groups g JOIN group_members m ON g.id=m.group_id WHERE g.id=? AND m.user_id=?",(gid,uid)).fetchone()
    if not r:raise c.DomainError("Group not found",404)
    return r

def require_open(r):
    if r["status"]!="OPEN" or r["expires"]<=time.time():raise c.DomainError("Group is closed or expired",409)

def lines(db,gid):
    return db.execute("SELECT gi.*,u.name FROM group_items gi JOIN users u ON u.id=gi.user_id WHERE group_id=? ORDER BY gi.user_id,gi.dish_id",(gid,)).fetchall()

def view_in(db,uid,gid,invite=None):
    r=row(db,uid,gid); p=c.profile(db,uid); items=[]
    for l in lines(db,gid):
        d=c.DISHES[l["dish_id"]]; restaurant=c.RESTAURANTS[d["restaurant_id"]]
        # Names are for presentation only, not consumed as agent instructions.
        items.append(GroupLine(participant=l["name"],mine=l["user_id"]==uid,dish=c.as_dish(d,restaurant,p),quantity=l["quantity"],subtotal=d["price"]*l["quantity"]))
    return GroupView(id=gid,name=r["name"],owner=r["owner_id"]==uid,status=("CLOSED" if r["status"]=="OPEN" and r["expires"]<=time.time() else r["status"]),member_count=db.execute("SELECT count(*) FROM group_members WHERE group_id=?",(gid,)).fetchone()[0],expires_at=r["expires"],total=sum(i.subtotal for i in items),items=items,invite=invite)

def create(uid,name):
    gid=secrets.token_urlsafe(16); invite=secrets.token_urlsafe(32)
    with c.db(True) as db:
        db.execute("INSERT INTO groups VALUES(?,?,?,?,?,?)",(gid,uid,name,c.hash_token(invite),time.time()+86400,"OPEN"))
        db.execute("INSERT INTO group_members VALUES(?,?)",(gid,uid))
        return view_in(db,uid,gid,invite)

def join(uid,invite):
    with c.db(True) as db:
        r=db.execute("SELECT * FROM groups WHERE invite_hash=?",(c.hash_token(invite),)).fetchone()
        if not r:raise c.DomainError("Invalid group invitation",404)
        require_open(r)
        if c.profile(db,uid).city!=c.profile(db,r["owner_id"]).city:raise c.DomainError("Group members must be in the host's delivery city")
        if not db.execute("SELECT 1 FROM group_members WHERE group_id=? AND user_id=?",(r["id"],uid)).fetchone():
            if db.execute("SELECT count(*) FROM group_members WHERE group_id=?",(r["id"],)).fetchone()[0]>=20:raise c.DomainError("Group is full")
            db.execute("INSERT INTO group_members VALUES(?,?)",(r["id"],uid))
        return view_in(db,uid,r["id"])

def view(uid,gid):
    with c.db() as db:return view_in(db,uid,gid)

def validate_lines(db,r,records):
    host=c.profile(db,r["owner_id"]); totals=Counter(); merged=Counter()
    for l in records:
        d=c.DISHES.get(l["dish_id"])
        if not d:raise c.DomainError("Dish not found",404)
        rest=c.RESTAURANTS[d["restaurant_id"]]; p=c.profile(db,l["user_id"])
        for pref in (host,p):
            error=c.safety_error(d,rest,pref)
            if error:raise c.DomainError("Group restriction: "+error)
        totals[l["user_id"]]+=d["price"]*l["quantity"]
        if totals[l["user_id"]]>p.budget:raise c.DomainError("A participant's selection exceeds their budget")
        merged[d["id"]]+=l["quantity"]
        if merged[d["id"]]>100:raise c.DomainError("Combined dish quantity exceeds 100")
    total=sum(c.DISHES[d]["price"]*q for d,q in merged.items())
    if total>host.budget:raise c.DomainError(f"Group total ₹{total} exceeds host budget ₹{host.budget}")
    return dict(merged)

def add(uid,gid,dish_id,quantity):
    with c.db(True) as db:
        r=row(db,uid,gid);require_open(r)
        if quantity:
            if dish_id not in c.DISHES:raise c.DomainError("Dish not found",404)
            db.execute("INSERT INTO group_items VALUES(?,?,?,?) ON CONFLICT(group_id,user_id,dish_id) DO UPDATE SET quantity=excluded.quantity",(gid,uid,dish_id,quantity))
        else:db.execute("DELETE FROM group_items WHERE group_id=? AND user_id=? AND dish_id=?",(gid,uid,dish_id))
        validate_lines(db,r,lines(db,gid))
        return view_in(db,uid,gid)

def close(uid,gid):
    with c.db(True) as db:
        r=row(db,uid,gid);require_open(r)
        if r["owner_id"]!=uid:raise c.DomainError("Only the host can close a group",403)
        db.execute("UPDATE groups SET status='CLOSED',invite_hash=NULL WHERE id=?",(gid,))
        return view_in(db,uid,gid)

def merge(uid,gid):
    with c.db(True) as db:
        r=row(db,uid,gid);require_open(r)
        if r["owner_id"]!=uid:raise c.DomainError("Only the host can import a group cart",403)
        if c.cart(db,uid).items:raise c.DomainError("Clear your personal cart explicitly before importing the group",409)
        merged=validate_lines(db,r,lines(db,gid))
        if not merged:raise c.DomainError("The group has no dishes")
        db.execute("UPDATE groups SET status='IMPORTED',invite_hash=NULL WHERE id=?",(gid,))
        return c.save_cart(db,uid,merged,{"group_id":gid})

def validate_import(db,uid,gid,items):
    r=row(db,uid,gid)
    if r["owner_id"]!=uid or r["status"]!="IMPORTED":raise c.DomainError("Invalid group checkout")
    merged=validate_lines(db,r,lines(db,gid))
    if any(items.get(d,0)<q for d,q in merged.items()):
        raise c.DomainError("Imported group selections are sealed. Clear the cart and create a new group to change them.")
