"""Deterministic fictional additions to the bearing catalogue and demo workspace."""
import csv
from pathlib import Path

# These are demonstration attributes, never a manufacturer specification.
EXTRA_PARTS = []
for base, bore, od, width, load, speed in [
    ("6001",12,28,8,"5.1 kN","24,000 rpm"),
    ("6002",15,32,9,"5.6 kN","22,000 rpm"),
    ("6004",20,42,12,"9.4 kN","18,000 rpm"),
    ("6005",25,47,12,"10.1 kN","16,000 rpm"),
    ("6006",30,55,13,"13.2 kN","14,000 rpm"),
    ("6203",17,40,12,"9.5 kN","18,000 rpm"),
    ("6207",35,72,17,"25.0 kN","9,500 rpm"),
    ("6208",40,80,18,"29.1 kN","8,500 rpm"),
    ("6302",15,42,13,"11.5 kN","16,000 rpm"),
    ("6303",17,47,14,"13.6 kN","14,000 rpm"),
    ("6306",30,72,19,"28.2 kN","9,500 rpm"),
    ("6307",35,80,21,"33.2 kN","8,000 rpm"),
]:
    for suffix, seal in [("2RS","Rubber seals (2RS)"),("ZZ","Metal shields (ZZ)")]:
        EXTRA_PARTS.append({"id":f"{base}-{suffix}", "name":"Deep groove ball bearing",
            "maker":"Fictional sample bearing catalogue", "bore":bore,"od":od,"width":width,
            "seal":seal,"load":load,"speed":speed})

def extra_inventory():
    """Each organization has 24 diverse records with some intentionally slow-moving stock."""
    for j,org in enumerate("ABCD"):
        for k,p in enumerate(EXTRA_PARTS):
            qty=8+(k*7+j*11)%37
            reserved=(k+j)%4
            unavailable=1 if (k+2*j)%11==0 else 0
            condition=("New","New","Used","Reconditioned")[(k+j*2)%4]
            status="Quarantined" if (k+j)%17==0 else "Available"
            age=20+(k*41+j*39)%530
            target=7+(k*3+j)%19
            blind=(k+j)%3!=0 and status=="Available"
            loc=f"{org}-{'Stores' if j<2 else 'Shelf'}-{k+11:02}"
            yield org,p,qty,reserved,unavailable,condition,loc,age,target,blind,status

def write_extended_csv(path):
    cols=["Part number","Description","Manufacturer","Qty","Reserved","Unavailable","Condition","Location","Status","Last movement","Target"]
    from datetime import date,timedelta
    with Path(path).open("w",encoding="utf-8",newline="") as f:
        w=csv.writer(f);w.writerow(cols)
        for org,p,q,r,u,cond,loc,age,target,blind,status in extra_inventory():
            if org=="B": w.writerow([p["id"],p["name"],p["maker"],q,r,u,cond,loc,status,(date.today()-timedelta(days=age)).isoformat(),target])
