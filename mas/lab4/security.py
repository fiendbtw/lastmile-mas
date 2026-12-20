"""D1/D2/D3: HMAC-подписи, anti-replay, capability-токены назначения (вручную, hmac/hashlib).

Симуляция PKI: ключ агента = HMAC(master, aid). Ядро не меняется: install_security
оборачивает Engine.send / Engine._deliver. Подпись останавливает АУТСАЙДЕРА (спуфинг,
подмена, replay), но бессильна против ИНСАЙДЕРА с легитимным ключом — против него
семантические защиты (IDS, доказательства доставки, телеметрия).
"""
from __future__ import annotations
import copy, hashlib, hmac, json


class KeyRing:
    def __init__(self, master: bytes = b"lastmile-lab4"):
        self.master, self._c = master, {}

    def key(self, aid: str) -> bytes:
        if aid not in self._c:
            self._c[aid] = hmac.new(self.master, aid.encode(), hashlib.sha256).digest()
        return self._c[aid]


def _canon(msg) -> bytes:
    d = msg.to_dict()
    d["content"] = {k: v for k, v in d["content"].items() if k != "sec"}
    return json.dumps(d, sort_keys=True, ensure_ascii=False).encode()


def sign(msg, kr):
    msg.sig = hmac.new(kr.key(msg.sender), _canon(msg), hashlib.sha256).hexdigest()


def verify(msg, kr, now, ttl, seen, rid):
    sig = getattr(msg, "sig", None)
    if sig is None:
        return "unsigned"
    exp = hmac.new(kr.key(msg.sender), _canon(msg), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, exp):
        return "bad_signature"          # спуфинг отправителя / подмена содержимого
    if now - msg.ts > ttl:
        return "stale"
    k = (msg.sender, msg.mid, rid)      # per-recipient: multicast легален
    if k in seen:
        return "replay"
    seen.add(k)
    return None


def install_security(engine, kr, ttl=30.0, on_reject=None):
    seen, rejects = set(), {}
    orig_send, orig_deliver = engine.send, engine._deliver

    def send(msg):
        orig_send(msg)                  # ядро проставит ts/mid и запланирует доставку
        sign(msg, kr)                   # доставка позже (latency>0) — подпись успеет

    def deliver(rid, msg):
        why = verify(msg, kr, engine.now, ttl, seen, rid)
        if why:
            rejects[why] = rejects.get(why, 0) + 1
            if on_reject:
                on_reject(rid, msg, why)
            return
        orig_deliver(rid, msg)

    engine.send, engine._deliver = send, deliver
    return {"deliver": deliver, "rejects": rejects, "seen": seen}


# ---- D3: capability-токены (macaroon-подобная цепочка, только аттенюация) ----
def _cj(o) -> bytes:
    return json.dumps(o, sort_keys=True, ensure_ascii=False).encode()


def mint_award(kr, disp, order, holder, term=0):
    root = {"order": order, "to": holder, "term": term}
    sig = hmac.new(kr.key(disp), _cj(root), hashlib.sha256).hexdigest()
    return {"root": root, "caveats": [], "sig": sig}


def delegate_token(token, to):
    t = copy.deepcopy(token)
    cav = {"to": to}
    t["caveats"].append(cav)
    t["sig"] = hmac.new(t["sig"].encode(), _cj(cav), hashlib.sha256).hexdigest()
    return t


def token_path(token):
    return [token["root"]["to"]] + [c["to"] for c in token["caveats"]]


def verify_award(token, kr, disp, order, holder, max_depth=2, min_term=None):
    if not isinstance(token, dict) or "root" not in token or "sig" not in token:
        return "no_token"
    if token["root"].get("order") != order:
        return "wrong_order"
    sig = hmac.new(kr.key(disp), _cj(token["root"]), hashlib.sha256).hexdigest()
    path = [token["root"]["to"]]
    for cav in token.get("caveats", []):
        sig = hmac.new(sig.encode(), _cj(cav), hashlib.sha256).hexdigest()
        path.append(cav["to"])
    if not hmac.compare_digest(sig, token["sig"]):
        return "forged_chain"
    if len(path) - 1 > max_depth:
        return "too_deep"               # I6
    if len(set(path)) != len(path):
        return "cycle"                  # I6
    if path[-1] != holder:
        return "wrong_holder"           # I5
    if min_term is not None and token["root"].get("term", 0) < min_term:
        return "stale_term"             # split-brain: устаревшая эпоха
    return None