"""Oracle fuzz test (v10 review): random sparse store vs ground truth.

220 adversarially-similar entities ("Entity 6" vs "Entity 61"), 4 attrs,
50% density, 880 ground-truth checks, then 300 random mutations
(update/delete/add-entity/add-attribute, incl. absent-entity writes that
must refuse) with full re-checks. Any wrong value, fabricated answer, or
silent loss fails the suite. Run: python3 prototype/test_oracle.py
"""
import os, random, shutil, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import loom_core

rng = random.Random(2026)
N, ATTRS = 220, ["employer", "city", "salary", "population"]
store = os.path.join(tempfile.mkdtemp(prefix="loom_oracle_"), "store")

people, gt = {}, {}
for i in range(N):
    name = f"Entity {i}"
    e = {"name": name}
    for a in ATTRS:
        if rng.random() < 0.5:
            v = f"v{i}-{a}-{rng.randrange(10**6)}"
            e[a] = {v}
            gt[(name, a)] = v
    people[f"e{i}"] = e
loom_core.ingest_people(people, ATTRS, store)

def check_all(tag):
    bad = 0
    man_attrs = loom_core.store_stats(store)["attrs"]
    names = [f"Entity {i}" for i in range(N)] + [n for (n, _a) in gt if n.startswith("Added")]
    for name in sorted(set(names)):
        for a in man_attrs:
            r = loom_core.query_entity(store, name, a)
            want = gt.get((name, a))
            if want is None:
                if r.get("answered"):
                    bad += 1; print(f"FABRICATED {tag}: {name}/{a} -> {r.get('value')}")
            elif not r.get("answered") or r.get("value") != want:
                bad += 1; print(f"MISMATCH {tag}: {name}/{a} want={want} got={r}")
    for ghost in ("Entity 999", "Entity 5000", "Entity 6x", "Added 99999"):
        for a in man_attrs:
            r = loom_core.query_entity(store, ghost, a)
            if r.get("answered"):
                bad += 1; print(f"GHOST ANSWER {tag}: {ghost}/{a} -> {r.get('value')}")
    assert bad == 0, f"{bad} oracle mismatches ({tag})"
    print(f"PASS oracle check ({tag})")

check_all("initial")

added_counter = 0
for step in range(300):
    op = rng.random()
    if op < 0.45:  # update existing entity (fact may or may not exist)
        name = f"Entity {rng.randrange(N)}"; a = rng.choice(ATTRS)
        v = f"u{step}-{rng.randrange(10**6)}"
        r = loom_core.update_fact(store, name, a, v)
        assert r.get("updated") is True and r.get("entity") == name, (step, r)
        gt[(name, a)] = v
    elif op < 0.60:  # update absent entity WITHOUT create -> must refuse, GT unchanged
        ghost = f"Entity {rng.randrange(5000, 9000)}"
        name_before = gt.get((ghost, ATTRS[0]))
        r = loom_core.update_fact(store, ghost, ATTRS[0], "evil")
        assert r.get("updated") is False, (step, r)
        assert gt.get((ghost, ATTRS[0])) == name_before
    elif op < 0.75:  # delete existing or absent fact
        name = f"Entity {rng.randrange(N)}"; a = rng.choice(ATTRS)
        if (name, a) in gt:
            r = loom_core.delete_fact(store, name, a)
            assert r.get("deleted") is True, (step, r)
            del gt[(name, a)]
        else:
            r = loom_core.delete_fact(store, name, a)
            assert r.get("deleted") is False, (step, r)
    elif op < 0.90:  # add a similar-named entity via create-on-update
        added_counter += 1
        name = f"Added {added_counter}"
        a = rng.choice(ATTRS); v = f"new{added_counter}"
        r = loom_core.update_fact(store, name, a, v, create_entity=True)
        assert r.get("updated") is True and r.get("entity") == name, (step, r)
        gt[(name, a)] = v
    else:  # add a new attribute, then set it on someone
        a = f"extra{step}"
        r = loom_core.add_attribute(store, a)
        assert r.get("added") is True, (step, r)
        ATTRS.append(a)
        name = f"Entity {rng.randrange(N)}"; v = f"x{step}"
        r = loom_core.update_fact(store, name, a, v)
        assert r.get("updated") is True, (step, r)
        gt[(name, a)] = v
    if (step + 1) % 100 == 0:
        check_all(f"after {step+1} mutations")

check_all("final")
print("ALL ORACLE TESTS PASSED")
