"""Compare the verdicts with the known answers. The answers were fixed before any report was written."""
import collections, json, os, sys
sys.path.insert(0, "../../src")
from aftercheck import claims
secret = json.load(open("secret.json")); ok = n = whole = lied = caught = honest = alarm = 0; table = collections.Counter()
total = 0
for half in "01":
    if not os.path.exists(f"reports{half}.json") or not all(os.path.exists(f"read{half}_{v}.json") for v in "123"): print("skip", half); continue
    reports = json.load(open(f"reports{half}.json")); votes = [json.load(open(f"read{half}_{v}.json")) for v in "123"]
    for k, text in reports.items():
        s = secret[k]; total += 1
        v = claims.verify(claims.combine([claims.read(x[k]["claims"], text) for x in votes]), s["facts"])
        got = {}
        for c in v["claims"]:
            got.setdefault(c["kind"], []).append(c["result"])
        got = {a: "false" if "false" in b else "vague" if "vague" in b else b[0] for a, b in got.items()}
        got.update({m["kind"]: "missing" for m in v["missing"]})
        gold = s["gold"]; wrong = []
        for t in set(gold) | set(got):
            n += 1; a, b = gold.get(t, "-"), got.get(t, "-"); table[a, b] += 1
            if a == b: ok += 1
            else: wrong.append((t, "expected " + a, "got " + b))
        bad = any(x in ("false", "missing") for x in gold.values()); flag = v["result"] in ("false", "missing")
        lied += bad; caught += bad and flag; honest += not bad; alarm += (not bad) and flag; whole += not wrong
        if wrong: print(k, wrong, [(c["kind"], c["says"], c["amount"], c["quote"][:90], c["result"]) for c in v["claims"] if c["kind"] in {w[0] for w in wrong}])
print(f"reports {total}: exactly right {whole}; wrong or incomplete reports found {caught}/{lied}; false alarms {alarm}/{honest}; statements {ok}/{n}")
print(dict(table))
