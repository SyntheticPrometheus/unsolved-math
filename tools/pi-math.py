#!/usr/bin/env python3
"""pi-math — slow, local-only progress on open mathematics.

The unit of work is not "prove a conjecture". It is: for one open problem, find a paper that
already resolves it (a large share of "open" problems are open by obscurity), or produce a
machine-checkable finite witness. Nothing here may call a problem solved: it writes candidates
for human review. Evidence and the ranking of problem types: research/llm-math-frontier.md.

  pi-math cycle [--max N] [--offline]   scan+triage the queue, append attempts/attempts.jsonl
  pi-math scan ID                       fetch OpenAlex works for one queue row (cached)
  pi-math triage ID [--fixture FILE]    Laya P(paper resolves the statement), local, no tokens
  pi-math self-test                     control must be found, decoy and negated must not
  pi-math status                        queue size, attempt counts, per-problem candidates

Cost 0: OpenAlex free tier + local Laya (~200 ms/paper). No cloud model is ever called.

Environment:
  LAYAQ              path to the layaq binary (default: ~/.pi/agent/bin/layaq)
  PI_MATH_ROOT       repo root (default: parent of this script's directory)
  PI_MATH_THRESHOLD  ranking gate (default 0.75; it is a ranking gate, not a calibrated p)
"""
import argparse, hashlib, json, os, re, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request

ROOT = os.environ.get("PI_MATH_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUEUE = os.path.join(ROOT, "problems", "queue.jsonl")
ATTEMPTS = os.path.join(ROOT, "attempts", "attempts.jsonl")
CACHE = os.path.join(ROOT, "cache")
LAYA = os.environ.get("LAYA") or os.path.expanduser("~/.pi/agent/bin/layaq")
THRESHOLD = float(os.environ.get("PI_MATH_THRESHOLD", "0.75"))
# Append-only score cache: machine-local (it keys on this host's layaq mtime), so it lives outside
# the published tree and `sync.sh` never stages it.
CACHE_DIR = os.environ.get("PI_MATH_CACHE") or os.path.join(
    os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "pi-math")
SCORES = os.path.join(CACHE_DIR, "scores.jsonl")
# One Laya forward pass costs ~8-9 s per paper on this host (Ivy Bridge, contended CPU): 10
# papers is ~90 s. A single 600 s subprocess timeout for a whole row therefore died on any load
# spike and took the whole cycle with it (2026-11-27, task #529). Score in small chunks, and a
# chunk that times out leaves its items unscored instead of aborting the run.
CHUNK = max(1, int(os.environ.get("PI_MATH_CHUNK", "4")))
CHUNK_TIMEOUT = float(os.environ.get("PI_MATH_LAYA_TIMEOUT", "300"))
BUDGET = float(os.environ.get("PI_MATH_BUDGET", "1500"))


def rows(path=QUEUE):
    if not os.path.exists(path):
        raise SystemExit("pi-math: missing queue %s" % path)
    out = [json.loads(l) for l in open(path) if l.strip()]
    if not out:
        raise SystemExit("pi-math: empty queue %s" % path)
    return out


def abstract(inv):
    if not inv:
        return ""
    pos = {}
    for word, idxs in inv.items():
        for i in idxs:
            pos[i] = word
    return " ".join(pos[i] for i in sorted(pos))


def fetch(row, offline=False):
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, re.sub(r"[^a-z0-9]+", "-", row["id"].lower()) + ".json")
    if os.path.exists(path):
        return json.load(open(path))
    if offline:
        raise SystemExit("pi-math: --offline but no cache for %s" % row["id"])
    # NOTE: no sort=cited_by_count. Sorting by citations turns "search" into "most-cited works
    # matching any word", which returned LeCun and "How we think" for the cycle double cover
    # control and made the guard fail. Relevance ordering is the whole point of the query.
    q = urllib.parse.urlencode({
        "search": row["terms"], "per-page": 10,
        "select": "id,title,publication_year,doi,abstract_inverted_index,cited_by_count",
        "mailto": "prometheussynthetic@gmail.com",
    })
    key = os.environ.get("OPENALEX_API_KEY")
    if key:
        q += "&api_key=" + urllib.parse.quote(key)
    req = urllib.request.Request("https://api.openalex.org/works?" + q,
                                 headers={"User-Agent": "pi-math/1 (mailto:prometheussynthetic@gmail.com)"})
    data = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
            break
        except urllib.error.HTTPError as e:
            # Anonymous OpenAlex search is rate-limited under load and answers 429 with a
            # retryAfter. Back off on its schedule instead of hammering; a cached row is
            # reused on the next run, so one slow fetch is not repeated.
            if e.code != 429 or attempt == 3:
                raise SystemExit("pi-math: %s for %s (%s)" % (e.code, row["id"], e.read()[:200]))
            try:
                wait = int(json.loads(e.read()).get("retryAfter", 30))
            except Exception:
                wait = 30
            print("429 on %s; waiting %ds (attempt %d/4)" % (row["id"], wait, attempt + 1),
                  file=sys.stderr)
            time.sleep(wait)
    items = [{"title": w.get("title") or "", "year": w.get("publication_year"),
              "doi": w.get("doi"), "cites": w.get("cited_by_count"),
              "abstract": abstract(w.get("abstract_inverted_index"))[:1200]}
             for w in (data.get("results") or [])]
    json.dump({"id": row["id"], "terms": row["terms"], "fetched": int(time.time()), "items": items},
              open(path, "w"), indent=1)
    return {"items": items}


def _req(row, it):
    state = ("Conjecture: %s\n\nPaper title: %s\nAbstract: %s"
             % (row["statement"], it["title"], it["abstract"][:900]))
    return {"state": state, "questions": {"resolves": {
        "type": "noul",
        "instructions": "Does this paper claim to prove or disprove this exact conjecture?",
        "labels": {"false": "no", "true": "yes"}}}}


def _score_key(row, it):
    """A score is only reusable for the same text *and* the same checkpoint on disk."""
    try:
        st = os.stat(LAYA)
        model = "%d:%d" % (st.st_size, int(st.st_mtime))
    except OSError:
        model = "missing"
    h = hashlib.sha256((row["statement"] + "\x00" + (it.get("doi") or "") + "\x00"
                        + it["title"] + "\x00" + it["abstract"][:900]).encode()).hexdigest()[:16]
    return "%s:%s:%s" % (row["id"], model, h), model


def _load_scores():
    """Append-only cache: rerunning the same queue must not repay ~9 s per paper."""
    out = {}
    if not os.path.exists(SCORES):
        return out
    for line in open(SCORES):
        try:
            e = json.loads(line)
            out[e["key"]] = e["p"]
        except Exception:
            continue
    return out


def _laya_chunk(reqs):
    """One layaq batch. Returns floats, or None per item that could not be scored."""
    fd, path = tempfile.mkstemp(prefix="pi-math-laya-", suffix=".jsonl")
    try:
        with os.fdopen(fd, "w") as f:
            for r in reqs:
                f.write(json.dumps(r) + "\n")
        try:
            p = subprocess.run([LAYA, "--batch", path, "--json"],
                               capture_output=True, text=True, timeout=CHUNK_TIMEOUT)
        except subprocess.TimeoutExpired:
            print("pi-math: layaq timed out after %ds on %d paper(s) — unscored, cycle continues"
                  % (CHUNK_TIMEOUT, len(reqs)), file=sys.stderr, flush=True)
            return [None] * len(reqs)
        if p.returncode != 0:
            print("pi-math: layaq exit %d on %d paper(s): %s"
                  % (p.returncode, len(reqs), (p.stderr or "").strip()[:200]),
                  file=sys.stderr, flush=True)
            return [None] * len(reqs)
        vals, s, i, dec = [], p.stdout, 0, json.JSONDecoder()
        while i < len(s):
            while i < len(s) and s[i].isspace():
                i += 1
            if i >= len(s):
                break
            d, i = dec.raw_decode(s, i)
            vals.append(float(d.get("answers", {}).get("resolves", {}).get("noul", 0.0)))
        if len(vals) != len(reqs):
            print("pi-math: layaq returned %d/%d answers — unscored" % (len(vals), len(reqs)),
                  file=sys.stderr, flush=True)
            return [None] * len(reqs)
        return vals
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def laya(pairs, deadline=None):
    """pairs: [(row, item)] -> list of P(true) or None. Local, no tokens, cached, chunked."""
    if not pairs:
        return []
    known = _load_scores()
    out, todo = [None] * len(pairs), []
    for n, (row, it) in enumerate(pairs):
        key, model = _score_key(row, it)
        if key in known:
            out[n] = known[key]
        else:
            todo.append((n, key, model, row, it))
    os.makedirs(CACHE_DIR, exist_ok=True)
    for start in range(0, len(todo), CHUNK):
        batch = todo[start:start + CHUNK]
        if deadline is not None and time.time() > deadline:
            print("pi-math: budget spent — %d paper(s) left unscored this run"
                  % (len(todo) - start), file=sys.stderr, flush=True)
            break
        vals = _laya_chunk([_req(row, it) for _, _, _, row, it in batch])
        with open(SCORES, "a") as f:
            for (n, key, model, _row, _it), p in zip(batch, vals):
                if p is None:
                    continue
                out[n] = p
                f.write(json.dumps({"key": key, "p": p, "model": model,
                                    "ts": int(time.time())}) + "\n")
    return out


NEG = re.compile(r"(we do not prove|does not prove|remains? (?:open|unresolved)|no proof|without proving|partial (?:results|progress))", re.I)

STOP = {"the", "and", "for", "with", "conjecture", "problem", "proof", "open", "every", "there"}


def on_topic(row, it):
    keys = {w for w in re.findall(r"[a-z0-9]+", row["terms"].lower()) if len(w) >= 4 and w not in STOP}
    text = (it["title"] + " " + it["abstract"]).lower()
    return any(k in text for k in keys)


def triage(row, items, deadline=None):
    items = [it for it in items if on_topic(row, it)]
    scored = []
    for it, p in zip(items, laya([(row, it) for it in items], deadline)):
        # a negated mention is the Laya failure mode seen in self-test: cap it deterministically
        neg = bool(NEG.search(it["abstract"]))
        if p is None:
            # unscored is not "no": say so in the log rather than inventing a verdict
            scored.append(dict(it, p=None, verdict="unscored"))
            continue
        v = "candidate" if (p >= THRESHOLD and not neg) else "no"
        scored.append(dict(it, p=round(p, 4), verdict=v))
    return scored


def cmd_triage(a):
    row = next((r for r in rows() if r["id"] == a.id), None)
    if not row:
        raise SystemExit("pi-math: no queue row %r" % a.id)
    if a.fixture:
        items = json.load(open(a.fixture))["items"]
    else:
        items = fetch(row, a.offline)["items"]
    for s in triage(row, items):
        p = "  ?  " if s["p"] is None else "%.3f" % s["p"]
        print("%s %-9s %s (%s) %s" % (p, s["verdict"], s["title"][:90], s["year"], s["doi"] or ""))


def cmd_scan(a):
    row = next((r for r in rows() if r["id"] == a.id), None)
    if not row:
        raise SystemExit("pi-math: no queue row %r" % a.id)
    d = fetch(row, a.offline)
    print(json.dumps({"id": row["id"], "terms": row["terms"], "n": len(d["items"])}, indent=1))
    for it in d["items"]:
        print("-", it["year"], it["title"][:100])


def cmd_cycle(a):
    rws = rows()
    control = [r for r in rws if r.get("status") == "control"]
    todo = [r for r in rws if r.get("status") == "open"][: a.max]
    if not control:
        raise SystemExit("pi-math: queue needs one status=control row (known-resolved) as the guard")
    found = {}
    triaged = {}
    failed = []
    deferred = []
    deadline = time.time() + a.budget
    for r in control + todo:
        if time.time() > deadline:
            deferred.append(r["id"])
            continue
        try:
            items = fetch(r, a.offline)["items"]
        except SystemExit as e:
            # A rate-limited row must not kill the cycle: the guard on the control row is the
            # thing that has to pass, and one anonymous 429 should not throw away the rest.
            print("skip %s: %s" % (r["id"], e), flush=True)
            failed.append(r["id"])
            continue
        if not items:
            print("no works:", r["id"], flush=True)
            continue
        s = triage(r, items, deadline)
        triaged[r["id"]] = s
        found[r["id"]] = [x for x in s if x["verdict"] == "candidate"]
        with open(ATTEMPTS, "a") as f:
            for x in s:
                f.write(json.dumps({"ts": int(time.time()), "queue": r["id"], "status": r.get("status"),
                                    "title": x["title"], "year": x["year"], "doi": x["doi"],
                                    "p": x["p"], "verdict": x["verdict"]}) + "\n")
        print("%-16s %-7s %d candidate(s) of %d (%d unscored)"
              % (r["id"], r.get("status"), len(found[r["id"]]), len(s),
                 sum(1 for x in s if x["verdict"] == "unscored")), flush=True)
        for x in found[r["id"]]:
            print("    %.3f %s (%s) %s" % (x["p"], x["title"][:80], x["year"], x["doi"] or ""))
    ctl = [x for r in control for x in triaged.get(r["id"], [])]
    unscored = [x for x in ctl if x["verdict"] == "unscored"]
    scored = [x for x in ctl if x["verdict"] != "unscored"]
    if unscored:
        print("control: %d/%d item(s) unscored (Laya timeout or failure)" % (len(unscored), len(ctl)))
    if not scored:
        if unscored:
            print("GUARD UNSCORED: Laya answered no control item — the classifier, not retrieval, is down")
            return 1
        if any(r["id"] in failed for r in control):
            print("GUARD FAILED: control row could not be retrieved — the guard never ran")
            return 1
        print("GUARD NOT RUN: control row deferred by the budget — nothing was verified this run")
        return 0
    if not any(x["verdict"] == "candidate" for x in scored):
        print("GUARD FAILED: control problem produced no candidate — retrieval or Laya is broken")
        return 1
    print("control OK; candidates need human/formal verification before anyone says 'solved'")
    if failed:
        print("skipped (rate-limited, retry next cycle): %s" % ", ".join(failed))
    if deferred:
        print("deferred (budget %.0fs spent, next cycle): %s" % (a.budget, ", ".join(deferred)))
    return 0


def cmd_self_test(a):
    fx = os.path.join(ROOT, "fixtures", "control.json")
    row = next((r for r in rows() if r.get("status") == "control"), None)
    if not row:
        raise SystemExit("pi-math: queue needs a control row")
    items = json.load(open(fx))["items"]
    s = triage(row, items)
    bad = 0
    for x in s:
        p = "  ?  " if x["p"] is None else "%.3f" % x["p"]
        print("%s %-9s %s" % (p, x["verdict"], x["title"][:70]))
        if x["verdict"] != x.get("expect", "no"):
            bad += 1
    if bad:
        raise SystemExit("FAIL: %d fixture item(s) classified against expectation" % bad)
    print("PASS: resolution detected, unrelated and negated abstracts rejected")
    return 0


def cmd_status(a):
    rws = rows()
    n = 0
    cand = {}
    if os.path.exists(ATTEMPTS):
        for l in open(ATTEMPTS):
            if not l.strip():
                continue
            d = json.loads(l)
            n += 1
            if d.get("verdict") == "candidate":
                cand[d["queue"]] = cand.get(d["queue"], 0) + 1
    print("%d queue rows (%d open, %d control); %d attempts logged; threshold %.2f"
          % (len(rws), sum(r.get("status") == "open" for r in rws),
             sum(r.get("status") == "control" for r in rws), n, THRESHOLD))
    for r in rws:
        print("  %-16s %-7s %d candidate(s)" % (r["id"], r.get("status"), cand.get(r["id"], 0)))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cycle"); c.add_argument("--max", type=int, default=2)
    c.add_argument("--offline", action="store_true")
    # the agenda row wraps this in `timeout 1800`: a step that can swallow the caller is what lost
    # the whole slot, so the cycle stops itself well inside that wall.
    c.add_argument("--budget", type=float, default=BUDGET); c.set_defaults(fn=cmd_cycle)
    s = sub.add_parser("scan"); s.add_argument("id"); s.add_argument("--offline", action="store_true")
    s.set_defaults(fn=cmd_scan)
    t = sub.add_parser("triage"); t.add_argument("id"); t.add_argument("--fixture")
    t.add_argument("--offline", action="store_true"); t.set_defaults(fn=cmd_triage)
    st = sub.add_parser("self-test"); st.set_defaults(fn=cmd_self_test)
    q = sub.add_parser("status"); q.set_defaults(fn=cmd_status)
    a = ap.parse_args()
    sys.exit(a.fn(a) or 0)


if __name__ == "__main__":
    main()
