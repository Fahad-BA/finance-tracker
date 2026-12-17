#!/usr/bin/env python3
"""Finance Tracker — self-hosted, PIN-protected, Python stdlib only.

All personal settings (PIN hash, salary day, categories, monthly basics,
SMS secret) live in config.json next to this file. config.json and
data.json are never committed; see config.example.json.
Run `python3 server.py --init` once to create config.json.
"""
import getpass, hashlib, hmac, json, os, re, secrets, shutil, sys, tempfile, threading, time
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data.json")
CONFIG = os.path.join(BASE, "config.json")
SMS_LOG = os.path.join(BASE, "sms.log")  # redacted, chmod 600, never in git  # secrets + personal settings, chmod 600, never in git
PORT = int(os.environ.get("PORT", "8107"))
HOST = os.environ.get("HOST", "127.0.0.1")
_LOCK = threading.Lock()

DEFAULT_CATEGORIES = ["اشتراكات","مقاضي","مطاعم","سيارة","سكن/إيجار","أقساط","فواتير","صحة","تسوق","ترفيه","سفر","عائلة/مصروف","صدقة","تعليم","عناية شخصية","خدمات","خدمات منزلية","ادخار","أخرى","غير مصنف"]
KINDS = ["expense","income","transfer","card_payment"]
DEFAULTS = {"transactions": [], "basics": []}

def config():
    try:
        with open(CONFIG, encoding="utf-8") as f: return json.load(f)
    except Exception:
        return {}

def save_config(c):
    fd, tmp = tempfile.mkstemp(dir=BASE)
    with os.fdopen(fd, "w", encoding="utf-8") as f: json.dump(c, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600); os.replace(tmp, CONFIG)

def categories():
    cats = config().get("categories") or DEFAULT_CATEGORIES
    cats = [str(c) for c in cats if str(c).strip()]
    if "غير مصنف" not in cats: cats.append("غير مصنف")
    return cats

def salary_day():
    try: return min(28, max(1, int(config().get("salary_day", 25))))
    except Exception: return 25

def basics_defs(d=None):
    """Monthly basics come from config.json; fall back to data.json for old installs."""
    b = config().get("basics")
    if isinstance(b, list) and b: return b
    return (d or {}).get("basics", []) if d else []

def savings_movement(t):
    """Signed effect of a transaction on the total savings balance.

    Transfer into savings (kind=transfer, category=ادخار) adds; a withdrawal
    recorded as income in category ادخار subtracts. Anything else: no effect.
    """
    try: amt = float(t.get("amount") or 0)
    except Exception: return 0.0
    if t.get("category") != "ادخار": return 0.0
    if t.get("kind") == "transfer": return amt
    if t.get("kind") == "income": return -amt
    return 0.0

def savings_summary(d):
    """Total savings balance = initial balance (config) + later movements.

    Movements that already existed when the initial balance was set are
    listed in config savings_baseline_tx_ids, so old transfers already
    inside that balance are never counted twice. New deposits add and
    withdrawals subtract automatically.
    """
    c = config()
    try: initial = float(c.get("savings_initial_balance") or 0)
    except Exception: initial = 0.0
    baseline = set(c.get("savings_baseline_tx_ids") or [])
    initial_date = str(c.get("savings_initial_date") or "")
    deposits = withdrawals = 0.0; count = 0
    for t in d.get("transactions", []):
        eff = savings_movement(t)
        if not eff or t.get("id") in baseline: continue
        if baseline == set() and initial_date and str(t.get("date", "")) <= initial_date: continue
        count += 1
        if eff > 0: deposits += eff
        else: withdrawals += -eff
    return {"initial_balance": round(initial, 2), "initial_date": initial_date,
            "account_label": str(c.get("savings_account_label") or ""),
            "deposits": round(deposits, 2), "withdrawals": round(withdrawals, 2),
            "movements": count,
            "balance": round(initial + deposits - withdrawals, 2)}

def load():
    if not os.path.exists(DATA):
        save(DEFAULTS); d = json.loads(json.dumps(DEFAULTS))
    else:
        with open(DATA, encoding="utf-8") as f: d = json.load(f)
    d.setdefault("transactions", [])
    d["basics"] = basics_defs(d)
    d = ensure_basics(d)
    d["savings"] = savings_summary(d)
    return d

def save(d):
    d = {k: v for k, v in d.items() if k != "savings"}  # computed, never stored
    if os.path.exists(DATA): shutil.copy(DATA, DATA + ".bak")
    fd, tmp = tempfile.mkstemp(dir=BASE)
    with os.fdopen(fd, "w", encoding="utf-8") as f: json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA)


def _add_month(d, n):
    y = d.year + (d.month - 1 + n) // 12; m = (d.month - 1 + n) % 12 + 1
    return date(y, m, min(d.day, 28))

def ensure_basics(d):
    """Auto-generate salary-period basics (current + next period), deduped.

    Each basic in config.json: {key, label, merchant, amount, day, note,
    tx_note, kind, category, recurring} where recurring is one of
    period_start | period_end | next_month_day | daily | goal | none.
    """
    defs = basics_defs(d)
    if not defs: return d
    sd = salary_day(); today = date.today()
    cur = date(today.year, today.month, sd) if today.day >= sd else _add_month(date(today.year, today.month, sd), -1)
    deleted = set(d.get("deleted_recurring", []))
    changed = False
    for s_ in (cur, _add_month(cur, 1)):
        nxt = _add_month(s_, 1); end = nxt - timedelta(days=1); days = (end - s_).days + 1
        for b in defs:
            rec = b.get("recurring", "none")
            if rec in ("none", "goal"): continue
            try: amount = float(b.get("amount") or 0)
            except Exception: continue
            if amount <= 0: continue
            if rec == "period_start": dt = s_
            elif rec == "next_month_day": dt = date(nxt.year, nxt.month, min(int(b.get("day") or sd), 28))
            elif rec == "daily": dt = end; amount = amount * days
            else: dt = end  # period_end
            key = str(b.get("key") or hashlib.sha256(str(b.get("label","")).encode()).hexdigest()[:8])
            merchant = str(b.get("merchant") or b.get("label") or key)
            note = str(b.get("tx_note") or b.get("note") or "أساسية تلقائية")
            try: note = note.format(days=days)
            except Exception: pass
            rk = f"basics:{s_.isoformat()}:{key}"
            if rk in deleted: continue
            if any(t.get("recurring_key") == rk for t in d["transactions"]): continue
            eq = [t for t in d["transactions"] if s_.isoformat() <= str(t.get("date","")) <= end.isoformat()
                  and t.get("merchant") == merchant and abs(float(t.get("amount",0)) - amount) < 0.01]
            if eq:
                eq[0]["recurring_key"] = rk; changed = True; continue
            d["transactions"].append({"id": secrets.token_hex(6), "amount": amount, "merchant": merchant,
                "date": dt.isoformat(), "kind": b.get("kind") if b.get("kind") in KINDS else "expense",
                "category": b.get("category") or "غير مصنف", "note": note, "recurring_key": rk})
            changed = True
    if changed: save(d)
    return d

def session_token():
    c = config(); exp = str(int(time.time()) + 365*86400)
    sig = hmac.new(c["session_secret"].encode(), exp.encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"

def authed(handler):
    cookie = handler.headers.get("Cookie", "")
    m = re.search(r"finance_session=([^;]+)", cookie)
    if not m: return False
    try:
        exp, sig = m.group(1).split(".")
        if int(exp) < time.time(): return False
        want = hmac.new(config()["session_secret"].encode(), exp.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, want)
    except Exception: return False

MERCHANT_RULES = [
 (r"tamimi|panda|carrefour|danube|othaim|luzin|لوزين|بقالة|بقال|تميمي|بنده|عثيم", "مقاضي"),
 (r"mcdonald|ماكدونالدز|restaurant|cafe|coffee|مطعم|قهوة|hungerstation|jahez|mrsool|the chefz", "مطاعم"),
 (r"netflix|spotify|youtube|apple\.com|google|microsoft|اشتراك", "اشتراكات"),
 (r"petrol|gas station|بنزين|محطة|ساسكو|aldrees|الدريس", "سيارة"),
 (r"pharmacy|hospital|clinic|صيدل|مستشفى|مجمع", "صحة"),
 (r"amazon|noon|aliexpress|امازون|نون", "تسوق"),
 (r"stc|mobily|zain|electricity|كهرباء|مياه|فاتورة", "فواتير"),
 (r"ehsan|إحسان|احسان", "صدقة"),
 (r"حلاقة|صالون|barber|vape|فيب", "عناية شخصية"),
 (r"مغسلة|مغسله|غسيل ملابس|laundry", "خدمات"),
 (r"خادمة|عاملة منزلية", "خدمات منزلية"),
 (r"ادخار|savings", "ادخار"),
]


def log_sms(text, result):
    """Keep last 50 SMS attempts, redacted (digit runs >4 masked), for debugging."""
    try:
        red = re.sub(r"(رمز التحقق|verification code|otp)\s*:?\s*\d+", r"\1: …", text, flags=re.I)
        red = re.sub(r"\d{5,}", lambda m: "…" + m.group(0)[-4:], red)
        lines = []
        if os.path.exists(SMS_LOG):
            lines = open(SMS_LOG, encoding="utf-8").read().splitlines()[-49:]
        lines.append(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                 "result": result, "text": red[:500]}, ensure_ascii=False))
        fd, tmp = tempfile.mkstemp(dir=BASE)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.chmod(tmp, 0o600); os.replace(tmp, SMS_LOG)
    except Exception:
        pass

def parse_sms(text):
    t = text.strip()
    t = re.sub(r"رمز التحقق\s*:?\s*\d+[^\n]*", "", t)
    cfg = config()
    for pat in cfg.get("ignore_patterns", [r"(?:شحن|إضافة رصيد|اضافة رصيد|top.?up).{0,30}(?:برق|barq)|محفظة\s+(?:برق|barq)|(?:برق|barq)\s+wallet|لدى\s*:?\s*(?:برق|barq)(?![\w])"]):
        try:
            m = re.search(pat, t, re.I)
            tx = re.search(r"شراء|سداد|حوالة|purchase", t, re.I)
            if m and not (tx and tx.start() < m.start() and m.start() > 400):
                return {"ignored": True, "reason": "رسالة محفظة وسيطة — تُتجاهل حتى لا تُحسب مرتين"}
        except re.error: continue
    amt = None
    m = re.search(r"(?:SAR|SR|ر\.?س|ريال)\s*:?\s*([\d,]+(?:\.\d{1,2})?)|([\d,]+(?:\.\d{1,2})?)\s*(?:SAR|SR|ر\.?س|ريال)", t, re.I)
    if m: amt = float((m.group(1) or m.group(2)).replace(",", ""))
    merchant = ""
    m = re.search(r"(?:لدى|at|من|إلى)\s+([A-Za-z0-9\u0600-\u06FF .&'-]{2,40})", t)
    if m: merchant = m.group(1).strip(" .")
    kind = "expense"
    if re.search(r"راتب|salary|إيداع|ايداع|deposit|حوالة واردة", t, re.I): kind = "income"
    elif re.search(r"سداد بطاقة|بطاقة[^\n]{0,20}سداد|card payment|تسديد بطاقة", t, re.I): kind = "card_payment"
    elif re.search(r"تحويل بين حسابات|حوالة بين حسابات|own account|transfer between", t, re.I): kind = "transfer"
    cat = "غير مصنف" if kind == "expense" else ("دخل" if kind == "income" else "أخرى")
    extra = [(r[0], r[1]) for r in cfg.get("merchant_rules", []) if isinstance(r, (list, tuple)) and len(r) == 2]
    for pat, c in extra + MERCHANT_RULES:
        if re.search(pat, t, re.I): cat = c; break
    # Savings direction: explicit wording, or the savings account last-4
    # from config (private) appearing as destination/source of the transfer.
    last4 = str(cfg.get("savings_account_last4") or "").strip()
    to_sav = bool(re.search(r"(?:إلى|الى|لـ|to)\s*(?:حساب\s*)?الادخار|حوالة.*ادخار|savings deposit", t, re.I))
    from_sav = bool(re.search(r"(?:من|from)\s*(?:حساب\s*)?الادخار|سحب.*ادخار|savings withdrawal", t, re.I))
    if last4.isdigit():
        if re.search(r"(?:إلى|الى|to)\s*:?\s*" + last4 + r"\b", t, re.I): to_sav = True
        if re.search(r"(?:من|from)\s*:?\s*" + last4 + r"\b", t, re.I): from_sav = True
    if from_sav and not to_sav: kind, cat = "income", "ادخار"
    elif to_sav: kind, cat = "transfer", "ادخار"
    dm = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    dt = dm.group(0) if dm else date.today().isoformat()
    if not dm:
        dm3 = re.search(r"\b(\d{1,2})-(\d{1,2})-(\d{4})\b", t)
        if dm3:
            try: dt = date(int(dm3.group(3)), int(dm3.group(2)), int(dm3.group(1))).isoformat()
            except Exception: pass
    if not dm:
        dm2 = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b", t)
        if dm2:
            yy = int(dm2.group(3)); yy = yy + 2000 if yy < 100 else yy
            try: dt = date(yy, int(dm2.group(2)), int(dm2.group(1))).isoformat()
            except Exception: pass
    return {"amount": amt, "merchant": merchant, "date": dt, "kind": kind, "category": cat, "note": ""}

FAVICON = """<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><rect width='100' height='100' rx='20' fill='#0f766e'/><rect x='22' y='55' width='14' height='28' fill='#fff'/><rect x='43' y='38' width='14' height='45' fill='#fbbf24'/><rect x='64' y='20' width='14' height='63' fill='#fff'/></svg>"""

PAGE = r"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Finance Tracker</title><link rel="icon" href="/favicon.svg?v=3"><link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v=3"><link rel="apple-touch-icon-precomposed" sizes="180x180" href="/apple-touch-icon-precomposed.png?v=3">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-title" content="Finance Tracker">
<meta name="theme-color" content="#0b3d36"><meta name="app-version" content="2026-12-17.5">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&family=Noto+Naskh+Arabic:wght@400;700&text=%E2%83%81&display=swap" rel="stylesheet">
<style>
:root{--bg:#edf2f0;--card:#fff;--ink:#12211c;--muted:#5f7269;--line:#e2eae6;--accent:#0f766e;--accent2:#14b8a6;--gold:#d97706;--red:#dc2626;--shadow:0 6px 24px rgba(15,60,50,.08);--nav:rgba(255,255,255,.92)}
body.dark{--bg:#0a100d;--card:#141d19;--ink:#e8f2ed;--muted:#9db3a8;--line:#22322b;--accent:#2dd4bf;--accent2:#2dd4bf;--shadow:0 6px 24px rgba(0,0,0,.35);--nav:rgba(16,24,20,.92)}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html{scroll-behavior:smooth}body{margin:0;font-family:'IBM Plex Sans Arabic','Noto Naskh Arabic',system-ui,-apple-system,'Segoe UI',Tahoma,sans-serif;background:var(--bg);color:var(--ink);font-size:16px}
header{position:sticky;top:0;z-index:30;background:var(--nav);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border-bottom:1px solid var(--line);padding:calc(10px + env(safe-area-inset-top)) 16px 10px;display:flex;justify-content:space-between;align-items:center;gap:10px}
.brand{display:flex;align-items:center;gap:10px}.logo{width:38px;height:38px;border-radius:11px;object-fit:cover;display:block;background:linear-gradient(145deg,#0f766e,#0b3d36);display:grid;place-items:center;color:#fbbf24;font-weight:800;font-size:19px}
header h1{font-size:17px;margin:0;line-height:1.1}header small{color:var(--muted);font-size:12px}
.hbtns{display:flex;gap:8px}button{font:inherit;cursor:pointer}
.iconbtn{min-width:48px;height:48px;border-radius:14px;border:1px solid var(--line);background:var(--card);color:var(--ink);font-size:15px;font-weight:600;padding:0 14px}
.iconbtn:active{transform:scale(.96)}
main{max-width:760px;margin:0 auto;padding:14px 14px calc(104px + env(safe-area-inset-bottom))}
.card{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:16px;margin-bottom:14px;box-shadow:var(--shadow);scroll-margin-top:84px}
h2{font-size:16px;margin:0 0 12px;display:flex;align-items:center;gap:8px}
.muted{color:var(--muted);font-size:13px}.lbl{color:var(--muted);font-size:12.5px}
.hero{background:linear-gradient(150deg,#0f766e 0%,#0b4f46 55%,#072e29 100%);color:#fff;border:0;overflow:hidden;position:relative}
.hero:before{content:"";position:absolute;width:260px;height:260px;border-radius:50%;background:rgba(251,191,36,.16);top:-130px;inset-inline-end:-70px}
.hero>*{position:relative}
.heroTop{display:flex;justify-content:space-between;align-items:center;gap:10px}
.heroTop .lbl{color:#bfe6dd}
#month{width:auto;background:rgba(255,255,255,.14);border:1px solid rgba(255,255,255,.28);color:#fff;border-radius:12px;padding:9px 10px;font:inherit;min-height:48px;color-scheme:dark}
.big{font-size:42px;font-weight:700;line-height:1.15;margin:6px 0 2px;letter-spacing:-.5px}
.big small{font-size:16px;font-weight:500;color:#bfe6dd}
.pbar{height:10px;background:rgba(255,255,255,.18);border-radius:99px;overflow:hidden}
.pbar i{display:block;height:100%;background:linear-gradient(90deg,#fbbf24,#f59e0b);border-radius:99px;transition:width .6s ease}
.pmeta{display:flex;justify-content:space-between;font-size:12px;color:#bfe6dd;margin-top:6px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:14px}
.stat{background:rgba(255,255,255,.1);border:1px solid rgba(255,255,255,.14);border-radius:14px;padding:10px 8px;text-align:center}
.stat .num{font-weight:700;font-size:15.5px;white-space:nowrap}.stat .lbl{color:#bfe6dd}
.pieWrap{display:flex;flex-direction:column;align-items:center;gap:14px}
.donut{position:relative;width:216px;height:216px;flex:0 0 auto}
.donut svg{width:100%;height:100%;transform:rotate(-90deg)}
.donutCenter{position:absolute;inset:0;display:grid;place-content:center;text-align:center;pointer-events:none}
.donutCenter b{font-size:21px}.donutCenter span{color:var(--muted);font-size:12px}
.legend{width:100%;display:grid;grid-template-columns:1fr 1fr;gap:8px}.legend>*{min-width:0}.lg>span:nth-child(2){overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lg{display:flex;align-items:center;gap:8px;padding:10px;border:1px solid var(--line);border-radius:14px;font-size:13.5px;background:transparent;color:var(--ink);text-align:start;min-height:48px;width:100%}
.lg:active{transform:scale(.98)}.lg.on{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}
.dot{width:11px;height:11px;border-radius:4px;flex:0 0 auto}.lg b{margin-inline-start:auto;white-space:nowrap;font-size:13px}
.lg small{color:var(--muted)}
.tx{display:flex;align-items:center;gap:11px;padding:11px 2px;border-bottom:1px solid var(--line);font-size:14.5px}
.tx:last-child{border-bottom:0}
.av{width:44px;height:44px;border-radius:14px;display:grid;place-items:center;font-size:20px;flex:0 0 auto}
.tx .grow{flex:1;min-width:0}.tx .name{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tx small{color:var(--muted);display:block;font-size:12.5px;margin-top:1px}
.amt{font-weight:700;white-space:nowrap}.amt.in{color:#16a34a}.amt.tr{color:var(--muted)}
.del{width:48px;height:48px;border:0;background:transparent;color:var(--red);font-size:17px;border-radius:12px;flex:0 0 auto}
.dayhead{font-size:13px;font-weight:700;color:var(--muted);margin:16px 0 2px}
.dayhead:first-child{margin-top:0}
input,select,textarea{font:inherit;padding:12px;border:1px solid var(--line);border-radius:14px;width:100%;background:var(--card);color:var(--ink);min-height:52px}
input:focus,select:focus,textarea:focus{outline:2px solid var(--accent2);outline-offset:1px;border-color:transparent}
.row{display:flex;gap:9px}.row>*{flex:1;min-width:0}
.fld{margin-bottom:10px}.fld label{display:block;font-size:13px;color:var(--muted);margin-bottom:5px;font-weight:600}
.primary{background:linear-gradient(145deg,#0f766e,#0b5a52);color:#fff;border:0;border-radius:15px;min-height:54px;width:100%;font-weight:700;font-size:16px;box-shadow:0 8px 18px rgba(15,118,110,.28)}
.primary:active{transform:scale(.985)}
.tabs{display:grid;grid-template-columns:1fr 1fr;gap:6px;background:var(--bg);padding:5px;border-radius:15px;margin-bottom:14px}
.tabs button{border:0;background:transparent;color:var(--muted);min-height:48px;border-radius:11px;font-weight:700}
.tabs button.on{background:var(--card);color:var(--ink);box-shadow:var(--shadow)}
.tools{display:grid;grid-template-columns:1.4fr 1fr;gap:9px;margin-bottom:6px}.tools>*{min-width:0}img,svg{max-width:100%}body{overflow-x:hidden}
.chip{display:none;align-items:center;gap:7px;background:rgba(20,184,166,.13);color:var(--accent);border:0;border-radius:99px;padding:9px 14px;font-weight:700;font-size:13px;min-height:40px;margin:4px 0 8px}
.chip.show{display:inline-flex}
.catChip{background:var(--accent);color:#fff}
.donut circle{cursor:pointer}
.empty{text-align:center;color:var(--muted);padding:26px 10px;font-size:14px;line-height:1.8}
.empty .e{font-size:34px;display:block;margin-bottom:6px}
details.card summary{cursor:pointer;font-weight:700;font-size:16px;min-height:32px;list-style:none}
details.card summary::-webkit-details-marker{display:none}
nav{position:fixed;bottom:0;left:0;right:0;z-index:30;background:var(--nav);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);border-top:1px solid var(--line);padding:6px 10px calc(6px + env(safe-area-inset-bottom));display:grid;grid-template-columns:1fr 1fr 64px 1fr 1fr;align-items:end;max-width:760px;margin:0 auto}
nav a{color:var(--muted);text-decoration:none;text-align:center;font-size:11.5px;font-weight:600;padding:7px 0 3px;border-radius:12px;min-height:52px;display:grid;place-content:center;gap:2px}
nav a .ic{font-size:20px;line-height:1}
.fab{width:58px;height:58px;border-radius:19px;border:0;background:linear-gradient(145deg,#14b8a6,#0b5a52);color:#fff;font-size:30px;line-height:1;box-shadow:0 10px 22px rgba(15,118,110,.4);justify-self:center;margin-bottom:8px}
.fab:active{transform:scale(.94)}
#toast{position:fixed;bottom:calc(96px + env(safe-area-inset-bottom));left:50%;transform:translate(-50%,16px);background:#0b3d36;color:#fff;padding:12px 20px;border-radius:99px;font-weight:600;font-size:14px;opacity:0;pointer-events:none;transition:.25s;z-index:50;box-shadow:0 10px 26px rgba(0,0,0,.28);max-width:90vw;text-align:center}
#toast.show{opacity:1;transform:translate(-50%,0)}
#login{max-width:360px;margin:14vh auto 0;text-align:center;padding:28px 22px}
#login .logo{width:64px;height:64px;font-size:30px;border-radius:19px;margin:0 auto 14px}
#pin{font-size:30px;text-align:center;letter-spacing:10px;min-height:64px;margin:14px 0}
.skel{border-radius:20px;height:180px;margin-bottom:14px;background:linear-gradient(100deg,var(--card) 40%,var(--line) 50%,var(--card) 60%);background-size:200% 100%;animation:sh 1.2s infinite}
@keyframes sh{to{background-position:-200% 0}}
@media(min-width:640px){.pieWrap{flex-direction:row}.legend{grid-template-columns:1fr}.big{font-size:48px}}
@media(max-width:380px){.legend{grid-template-columns:1fr}.stat .num{font-size:13.5px}.big{font-size:36px}}
.addBtns{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:14px}
.addBtn{min-height:64px;border-radius:18px;border:1px solid var(--line);background:var(--card);color:var(--ink);font-weight:700;font-size:15px;box-shadow:var(--shadow);display:flex;align-items:center;justify-content:center;gap:8px}
.addBtn .plus{width:34px;height:34px;border-radius:11px;background:linear-gradient(145deg,#14b8a6,#0b5a52);color:#fff;display:grid;place-items:center;font-size:22px}
.addBtn:active{transform:scale(.97)}
.secHead{width:100%;display:flex;align-items:center;gap:8px;background:transparent;border:0;color:var(--ink);font-size:16px;font-weight:700;padding:2px 0 10px;text-align:start;min-height:48px}
.secHead .chev{margin-inline-start:auto;color:var(--muted);transition:transform .25s;font-size:14px}
.card.closed .secHead{padding-bottom:2px}.card.closed .chev{transform:rotate(-90deg)}
.card.closed .secBody{display:none}
.filters{display:grid;grid-template-columns:1fr 1fr;gap:9px;margin-bottom:9px}.filters>*{min-width:0}
.filters .wide{grid-column:1/-1}
.resMeta{display:flex;justify-content:space-between;align-items:center;gap:8px;margin:6px 0 4px;font-size:13px;color:var(--muted)}
.loadMore{width:100%;min-height:52px;border-radius:15px;border:1px dashed var(--accent);background:transparent;color:var(--accent);font-weight:700;margin-top:12px}
.pageInfo{text-align:center;color:var(--muted);font-size:12.5px;margin-top:8px}
.insGrid{display:grid;grid-template-columns:1fr 1fr;gap:9px}
.ins{background:var(--bg);border:1px solid var(--line);border-radius:16px;padding:12px;min-width:0}
.ins b{display:block;font-size:18px;margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ins span{color:var(--muted);font-size:12.5px}
.catDetail{margin-top:12px;background:var(--bg);border:1px solid var(--line);border-radius:16px;padding:14px}
nav button{background:transparent;border:0;color:var(--muted);font-size:11.5px;font-weight:600;padding:7px 0 3px;border-radius:12px;min-height:52px;display:grid;place-content:center;gap:2px}
nav button.on{color:var(--accent)}nav button .ic{font-size:20px;line-height:1}
.view{display:none}.view.on{display:block;animation:fade .25s ease}
@keyframes fade{from{opacity:0;transform:translateY(6px)}to{opacity:1}}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}html{scroll-behavior:auto}}
</style></head><body>
<div id="login" class="card" hidden><img class="logo" src="/favicon.svg" alt="Finance Tracker"><h2 style="justify-content:center">Finance Tracker</h2><p class="muted">ادخل PIN للمتابعة</p>
<input id="pin" inputmode="numeric" type="password" maxlength="8" autocomplete="off" placeholder="••••">
<button class="primary" onclick="login()">دخول</button><p id="lerr" class="muted"></p></div>
<div id="loading" hidden><main><div class="skel"></div><div class="skel"></div><div class="skel"></div></main></div>
<div id="app" hidden>
<header><div class="brand"><img class="logo" src="/favicon.svg" alt="Finance Tracker"><div><h1>Finance Tracker</h1></div></div>
<div class="hbtns"><button class="iconbtn" onclick="showView('settings');loadSettings()" aria-label="الإعدادات">⚙️</button><button class="iconbtn" id="themeBtn" onclick="toggleTheme()" aria-label="الوضع الليلي">🌙</button><button class="iconbtn" id="refreshBtn" onclick="refreshData()">تحديث</button></div></header>
<main id="top">
<section class="card hero">
<div class="heroTop"><div><div class="lbl">بقي من راتبك</div></div>
<select id="month" onchange="resetPage();render()" aria-label="الراتب"></select></div>
<div class="big" id="salaryLeft">—</div>
<div class="pbar"><i id="spentBar" style="width:0%"></i></div>
<div class="pmeta"><span id="spentPct"></span><span id="daysLeft"></span></div>
<div class="stats">
<div class="stat"><div class="lbl">الدخل</div><div class="num" id="income">0</div></div>
<div class="stat"><div class="lbl">الصرف</div><div class="num" id="spend">0</div></div>
<div class="stat"><div class="lbl">الصافي</div><div class="num" id="net">0</div></div>
</div></section>

<div class="addBtns">
<button class="addBtn" onclick="goAdd('sms')"><span class="plus">+</span>📩 رسالة بنك</button>
<button class="addBtn" onclick="goAdd('manual')"><span class="plus">+</span>🛒 عملية شراء</button>
</div>

<div class="view on" data-view="overview">
<section class="card" id="savingsCard">
<div class="heroTop"><div><div class="lbl">🐷 ادخاري الكلي</div><div class="muted" id="savingsLbl"></div></div>
<button class="chip show" onclick="pickCat('ادخار')">عمليات الادخار ←</button></div>
<div class="big" id="savingsBalance">—</div>
</section>
</div>

<div class="view on" data-view="overview categories">
<section class="card" id="insightsCard"><button class="secHead" onclick="toggleSec(this)">📊 إحصائيات الفترة<span class="chev">▾</span></button><div class="secBody"><div id="insights"></div></div></section>
</div>
<div class="view on" data-view="overview categories">
<section class="card" id="chartCard"><button class="secHead" onclick="toggleSec(this)">🍩 على ايش قاعد تدفع؟<span class="chev">▾</span></button><div class="secBody"><div id="chart"></div>
<div id="catDetail"></div>
</div></section>

</div>
<div class="view on" data-view="overview">
<section class="card"><button class="secHead" onclick="toggleSec(this)">🏆 أكبر بنود الصرف<span class="chev">▾</span></button><div class="secBody"><div id="topSpend"></div></div></section>
</div>

<div class="view on" data-view="overview transactions">
<section class="card" id="uncatCard" hidden><button class="secHead" onclick="toggleSec(this)">❓ غير المصنّف<span class="chev">▾</span></button><div class="secBody"><div id="uncat"></div></div></section>
</div>

<div class="view on" data-view="add">
<section class="card" id="addCard"><button class="secHead" onclick="toggleSec(this)">➕ إضافة عملية<span class="chev">▾</span></button><div class="secBody">
<div class="addBtns" style="margin-bottom:12px">
<button class="addBtn" onclick="goAdd('sms')"><span class="plus">+</span>📩 رسالة بنك</button>
<button class="addBtn" onclick="goAdd('manual')"><span class="plus">+</span>🛒 عملية شراء</button></div>
<div class="tabs"><button id="tabManual" class="on" onclick="setTab('manual')">يدوي</button><button id="tabSms" onclick="setTab('sms')">لصق رسالة بنك</button></div>
<div id="smsBox" hidden>
<div class="fld"><label>رسالة البنك</label><textarea id="sms" rows="3" placeholder="الصق رسالة البنك هنا"></textarea></div>
<button class="primary" onclick="parseSms()">تحليل وتعبئة الحقول</button><p id="smsmsg" class="muted"></p></div>
<div id="manualBox">
<div class="row"><div class="fld"><label>المبلغ (⃁)</label><input id="amount" type="number" step="0.01" inputmode="decimal" placeholder="0.00"></div>
<div class="fld"><label>الجهة</label><input id="merchant" placeholder="مثال: التميمي"></div></div>
<div class="row"><div class="fld"><label>التاريخ</label><input id="date" type="date"></div>
<div class="fld"><label>النوع</label><select id="kind">
<option value="expense">مصروف</option><option value="income">دخل</option>
<option value="transfer">تحويل بين حساباتي</option><option value="card_payment">سداد بطاقة</option></select></div></div>
<div class="row"><div class="fld"><label>التصنيف</label><select id="category"></select></div>
<div class="fld"><label>ملاحظة</label><input id="note" placeholder="اختياري"></div></div>
<button class="primary" onclick="addTx()">حفظ العملية</button></div></div></section>
</div>

<div class="view on" data-view="overview transactions categories">
<section class="card" id="listCard"><button class="secHead" onclick="toggleSec(this)">🧾 العمليات<span class="chev">▾</span></button><div class="secBody">
<div class="filters">
<input class="wide" id="q" type="search" placeholder="🔍 ابحث بجهة أو ملاحظة أو تصنيف" oninput="resetPage();renderList()">
<select id="fcat" onchange="filterCat=this.value;resetPage();renderList()" aria-label="فلتر التصنيف"></select>
<select id="fkind" onchange="resetPage();renderList()" aria-label="فلتر النوع">
<option value="">كل الأنواع</option><option value="expense">صرف</option><option value="income">دخل</option><option value="transfer">تحويل</option><option value="card_payment">سداد بطاقة</option></select>
<select id="fperiod" onchange="resetPage();renderList()" aria-label="فلتر الفترة">
<option value="salary">الراتب</option><option value="all">كل العمليات</option><option value="30">آخر 30 يوم</option><option value="7">آخر 7 أيام</option></select>
<select id="fsort" onchange="resetPage();renderList()" aria-label="الترتيب">
<option value="new">الأحدث أولًا</option><option value="old">الأقدم أولًا</option><option value="high">المبلغ: الأعلى</option><option value="low">المبلغ: الأقل</option></select>
</div>
<div class="resMeta"><span id="resCount"></span><span><button class="chip catChip" id="catChip" onclick="clearCatFilter()" aria-label="إلغاء فلتر التصنيف"></button><button class="chip" id="clearChip" onclick="clearFilter()"></button></span></div>
<div id="list"></div>
<button class="loadMore" id="loadMore" onclick="loadMore()" hidden>تحميل المزيد ↓</button>
<div class="pageInfo" id="pageInfo"></div>
</div></section>
</div>

<div class="view on" data-view="overview categories">
<section class="card" id="basicsCard"><button class="secHead" onclick="toggleSec(this)">📌 الأساسيات الشهرية<span class="chev">▾</span></button><div class="secBody"><div id="basics"></div>
</div></section>
</div>
<div class="view" data-view="settings">
<section class="card"><h2>⚙️ الإعدادات</h2>
<div class="fld"><label>يوم الراتب (1–28)</label><input id="setSalaryDay" type="number" min="1" max="28"></div>
<div class="fld"><label>رصيد الادخار الكلي الحالي (⃁)</label><input id="setSavingsBalance" type="number" step="0.01" inputmode="decimal" placeholder="0.00"></div>
<div class="row"><div class="fld"><label>اسم حساب الادخار (اختياري)</label><input id="setSavingsLabel" placeholder="مثال: حساب الادخار"></div>
<div class="fld"><label>آخر 4 أرقام حساب الادخار</label><input id="setSavingsLast4" inputmode="numeric" maxlength="4" placeholder="0000"></div></div>
<div class="fld"><label>التصنيفات (سطر لكل تصنيف)</label><textarea id="setCats" rows="6"></textarea></div>
<div class="fld"><label>الأساسيات الشهرية (JSON)</label><textarea id="setBasics" rows="8" dir="ltr" style="text-align:left"></textarea></div>
<div class="fld"><label>المفتاح السري لاختصار الرسائل (X-API-Key)</label><input id="setSmsSecret" readonly dir="ltr" style="text-align:left"></div>
<div class="fld"><label>PIN جديد (اتركه فاضي للإبقاء)</label><input id="setPin" inputmode="numeric" type="password" maxlength="8" placeholder="••••"></div>
<button class="primary" onclick="saveSettings(false)">حفظ الإعدادات</button>
<button class="primary" style="margin-top:8px;background:var(--card);color:var(--ink);border:1px solid var(--line)" onclick="saveSettings(true)">توليد مفتاح سري جديد</button>
<p class="muted">الأساسيات: كل عنصر {key,label,merchant,amount,day,kind,category,recurring} وrecurring: period_start / period_end / next_month_day / daily / goal.</p>
</section></div>
<p style="text-align:center"><a href="#" class="muted" style="font-size:12px" onclick="logout();return false">تسجيل الخروج</a></p>
</main>
<nav>
<button data-nav="overview" class="on" onclick="showView('overview')"><span class="ic">🏠</span>نظرة عامة</button>
<button data-nav="categories" onclick="showView('categories')"><span class="ic">🍩</span>التصنيفات</button>
<button class="fab" onclick="goAdd('manual')" aria-label="إضافة عملية شراء">+</button>
<button data-nav="transactions" onclick="showView('transactions')"><span class="ic">🧾</span>العمليات</button>
<button data-nav="add" onclick="showView('add')"><span class="ic">✏️</span>إضافة</button>
</nav></div>
<div id="toast" role="status"></div>
<script>
const CATS=__CATS__,SALARY_DAY=__SALARY_DAY__;let D={transactions:[],basics:[]},filterCat='',shown=15,curView='overview';const PAGE=15;
const $=id=>document.getElementById(id),esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const CAT_COLOR={'اشتراكات':'#8b5cf6','مقاضي':'#22c55e','مطاعم':'#f97316','سيارة':'#3b82f6','سكن/إيجار':'#0ea5e9','أقساط':'#ef4444','فواتير':'#eab308','صحة':'#ec4899','تسوق':'#d946ef','ترفيه':'#06b6d4','سفر':'#14b8a6','عائلة/مصروف':'#f59e0b','صدقة':'#84cc16','تعليم':'#6366f1','أخرى':'#78716c','غير مصنف':'#94a3b8','دخل':'#16a34a','عناية شخصية':'#db2777','خدمات':'#0891b2','خدمات منزلية':'#65a30d','ادخار':'#059669'};
const CAT_ICON={'اشتراكات':'🔁','مقاضي':'🛒','مطاعم':'🍽️','سيارة':'🚗','سكن/إيجار':'🏠','أقساط':'🧾','فواتير':'💡','صحة':'❤️','تسوق':'🛍️','ترفيه':'🎮','سفر':'✈️','عائلة/مصروف':'👨‍👩‍👧','صدقة':'🤲','تعليم':'🎓','أخرى':'📦','غير مصنف':'❓','دخل':'💰','عناية شخصية':'💈','خدمات':'🧺','خدمات منزلية':'🏡','ادخار':'🐷'};
const col=c=>CAT_COLOR[c]||'#64748b',ico=c=>CAT_ICON[c]||'📦';
const applyTheme=t=>{document.body.classList.toggle('dark',t==='dark');localStorage.setItem('ft-theme',t);const b=$('themeBtn');if(b)b.textContent=t==='dark'?'☀️':'🌙'},
toggleTheme=()=>applyTheme(document.body.classList.contains('dark')?'light':'dark');
applyTheme(localStorage.getItem('ft-theme')||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'));
const fmt=n=>Number(n||0).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const fmt0=n=>Number(n||0).toLocaleString('en-US',{maximumFractionDigits:0});
function toast(m){const t=$('toast');t.textContent=m;t.classList.add('show');clearTimeout(t._h);t._h=setTimeout(()=>t.classList.remove('show'),2600)}
$('category').innerHTML=CATS.map(c=>`<option>${esc(c)}</option>`).join('');
function buildCatFilter(){const present=new Set((D.transactions||[]).map(t=>t.category).filter(Boolean));const cats=CATS.filter(c=>present.has(c)).concat([...present].filter(c=>!CATS.includes(c)));$('fcat').innerHTML='<option value="">كل التصنيفات</option>'+cats.map(c=>`<option>${esc(c)}</option>`).join('');if(filterCat&&present.has(filterCat))$('fcat').value=filterCat;else if(filterCat)filterCat=''}
buildCatFilter();
const MONTHS_AR=['يناير','فبراير','مارس','أبريل','مايو','يونيو','يوليو','أغسطس','سبتمبر','أكتوبر','نوفمبر','ديسمبر'];
function periodKey(date){let[y,m,d]=date.split('-').map(Number);if(d<SALARY_DAY){m--;if(!m){y--;m=12}}return y+'-'+String(m).padStart(2,'0')}
function buildMonthOptions(){const n=new Date();if(n.getDate()<SALARY_DAY)n.setMonth(n.getMonth()-1);const key=d=>d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0');const cur=key(n),next=key(new Date(n.getFullYear(),n.getMonth()+1,1));const set=new Set([cur,next]);(D.transactions||[]).forEach(t=>{if(t.date)set.add(periodKey(t.date))});const prev=$('month').value;$('month').innerHTML=[...set].sort().map(v=>`<option value="${v}">راتب ${MONTHS_AR[+v.slice(5,7)-1]}</option>`).join('');$('month').value=set.has(prev)?prev:cur}
buildMonthOptions();$('date').value=new Date().toISOString().slice(0,10);
$('pin').addEventListener('keydown',e=>{if(e.key==='Enter')login()});
async function api(p,m,b){return fetch(p,{method:m||'GET',headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined})}
async function boot(){const r=await api('/api/data');$('loading').hidden=true;
 if(r.status===401){$('login').hidden=false;$('app').hidden=true;return}
 $('login').hidden=true;$('app').hidden=false;D=await r.json();buildMonthOptions();buildCatFilter();render();initCollapse()}
async function login(){const r=await api('/api/login','POST',{pin:$('pin').value});if(r.ok){$('loading').hidden=false;boot()}else $('lerr').textContent='PIN غلط، جرّب ثاني'}
async function refreshData(){location.replace('/?v='+Date.now())}
async function logout(){await api('/api/logout','POST',{});location.reload()}
function setTab(t){$('tabManual').classList.toggle('on',t==='manual');$('tabSms').classList.toggle('on',t==='sms');
 $('manualBox').hidden=t!=='manual';$('smsBox').hidden=t!=='sms'}
function showView(v){curView=v;document.querySelectorAll('.view').forEach(el=>el.classList.toggle('on',el.dataset.view.split(' ').includes(v)));
 document.querySelectorAll('[data-nav]').forEach(b=>b.classList.toggle('on',b.dataset.nav===v));window.scrollTo({top:0,behavior:'smooth'})}
function toggleSec(btn){const card=btn.closest('.card');card.classList.toggle('closed');
 const st=JSON.parse(localStorage.getItem('ft-collapse')||'{}');st[card.id||btn.textContent.trim()]=card.classList.contains('closed');
 localStorage.setItem('ft-collapse',JSON.stringify(st))}
function initCollapse(){const st=JSON.parse(localStorage.getItem('ft-collapse')||'{}');
 document.querySelectorAll('.card .secHead').forEach(btn=>{const card=btn.closest('.card');
  if(st[card.id||btn.textContent.trim()])card.classList.add('closed')})}
function goAdd(mode){showView('add');setTab(mode||'manual');
 const card=$('addCard');card.classList.remove('closed');
 setTimeout(()=>{card.scrollIntoView({behavior:'smooth'});
  $(mode==='sms'?'sms':'amount').focus({preventScroll:true})},80)}
function shortDate(d){const[y,m,day]=d.split('-');return (+day)+' '+MONTHS_AR[+m-1]}
function salaryLabel(start){return 'راتب '+MONTHS_AR[+start.slice(5,7)-1]}
function period(){const m=$('month').value,[y,mo]=m.split('-').map(Number);
 const pad=n=>String(n).padStart(2,'0'),start=m+'-'+pad(SALARY_DAY);
 const e=new Date(y,mo,SALARY_DAY-1); // day before next period starts
 return{start,end:e.getFullYear()+'-'+pad(e.getMonth()+1)+'-'+pad(e.getDate())}}
function donut(cats,total){const R=84,C=108,SW=30,CIRC=2*Math.PI*R;let off=0;
 const segs=cats.map(([c,v])=>{const frac=total?v/total:0,len=Math.max(frac*CIRC-2,0);
  const s=`<circle cx="${C}" cy="${C}" r="${R}" fill="none" stroke="${col(c)}" stroke-width="${SW}" stroke-dasharray="${len.toFixed(1)} ${(CIRC-len).toFixed(1)}" stroke-dashoffset="${(-off).toFixed(1)}" onclick="pickCat('${esc(c)}')"><title>${esc(c)}: ${fmt(v)}</title></circle>`;
  off+=frac*CIRC;return s}).join('');
 const legend=cats.map(([c,v])=>`<button class="lg ${filterCat===c?'on':''}" onclick="pickCat('${esc(c)}')"><span class="dot" style="background:${col(c)}"></span><span>${ico(c)} ${esc(c)} <small>${total?Math.round(v/total*100):0}%</small></span><b>${fmt0(v)}</b></button>`).join('');
 return `<div class="pieWrap"><div class="donut"><svg viewBox="0 0 216 216" role="img" aria-label="Pie chart">${segs}</svg>
 <div class="donutCenter"><span>توزيع الفترة</span><b>${fmt0(total)}</b><span>⃁</span></div></div>
 <div class="legend">${legend}</div></div>`}
function pickCat(c){filterCat=c;const fc=$('fcat');if(![...fc.options].some(o=>o.value===c))fc.add(new Option(c,c));fc.value=c;$('q').value='';resetPage();render();showView('transactions');setTimeout(()=>$('listCard').scrollIntoView({behavior:'smooth'}),60)}
function clearCatFilter(){filterCat='';$('fcat').value='';resetPage();render()}
function clearFilter(){filterCat='';$('fcat').value='';$('q').value='';$('fkind').value='';$('fperiod').value='salary';$('fsort').value='new';resetPage();render()}
function resetPage(){shown=PAGE}
function loadMore(){shown+=PAGE;renderList()}
function catDetail(c,tx,spend){const rows=tx.filter(t=>t.category===c&&(t.kind==='expense'||(t.kind==='transfer'&&c==='ادخار')));
 if(!c||!rows.length)return '';
 const total=rows.reduce((s,t)=>s+t.amount,0),mx=Math.max(...rows.map(t=>t.amount));
 const merch={};rows.forEach(t=>merch[t.merchant||c]=(merch[t.merchant||c]||0)+t.amount);
 const topM=Object.entries(merch).sort((a,b)=>b[1]-a[1]).slice(0,3)
  .map(([m,v])=>esc(m)+' '+fmt0(v)).join(' · ');
 return `<div class="catDetail"><b>${ico(c)} ${esc(c)}</b>
 <div class="insGrid" style="margin-top:10px">
 <div class="ins"><span>المجموع</span><b>${fmt(total)} ⃁</b></div>
 <div class="ins"><span>النسبة من التوزيع</span><b>${spend?Math.round(total/spend*100):0}%</b></div>
 <div class="ins"><span>عدد العمليات</span><b>${rows.length}</b></div>
 <div class="ins"><span>المتوسط / الأكبر</span><b>${fmt0(total/rows.length)} / ${fmt0(mx)}</b></div></div>
 <p class="muted" style="margin:10px 0 0">أبرز الجهات: ${topM}</p>
 <button class="loadMore" onclick="pickCat('${esc(c)}')">عرض عمليات ${esc(c)} ←</button></div>`}
function txRow(t,del){const sign=t.kind==='income'?'+':(t.kind==='expense'?'−':'');
 const cls=t.kind==='income'?'in':(t.kind==='expense'?'':'tr');
 const kindLbl=t.kind==='transfer'?'تحويل':t.kind==='card_payment'?'سداد بطاقة':t.category;
 return `<div class="tx"><span class="av" style="background:${col(t.category)}22">${ico(t.category)}</span>
 <span class="grow"><span class="name">${esc(t.merchant||t.category)}</span><small>${esc(kindLbl)}${t.note?' · '+esc(t.note):''}</small></span>
 <span class="amt ${cls}">${sign}${fmt(t.amount)}</span>${del?`<select id="e-${t.id}" onchange="reclassify('${t.id}')" aria-label="تعديل التصنيف" style="max-width:118px;min-height:40px">${CATS.map(c=>`<option ${c===t.category?'selected':''}>${esc(c)}</option>`).join('')}</select><button class="del" onclick="delTx('${t.id}')" aria-label="حذف">🗑</button>`:''}</div>`}
function render(){const{start,end}=period();
 const tx=D.transactions.filter(t=>t.date>=start&&t.date<=end);
 const spend=tx.filter(t=>t.kind==='expense').reduce((s,t)=>s+t.amount,0);
 const inc=tx.filter(t=>t.kind==='income').reduce((s,t)=>s+t.amount,0);
 const saved=tx.filter(t=>t.kind==='transfer').reduce((s,t)=>s+t.amount,0);
 const sv=D.savings||{balance:0,initial_balance:0,deposits:0,withdrawals:0,movements:0,account_label:'',initial_date:''};
 $('savingsBalance').innerHTML=fmt(sv.balance)+' <small>⃁</small>';
 $('savingsLbl').textContent=sv.account_label||'كل حسابات الادخار';
 $('spend').textContent=fmt0(spend);$('income').textContent=fmt0(inc);$('net').textContent=fmt0(inc-spend);
 $('salaryLeft').innerHTML=fmt(inc-spend)+' <small>⃁</small>';
 const pct=inc?Math.min(spend/inc*100,100):0;
 $('spentBar').style.width=pct+'%';
 $('spentPct').textContent='صرفت '+Math.round(pct)+'% من دخلك';
 const days=Math.ceil((new Date(end+'T23:59:59')-new Date())/864e5);
 $('daysLeft').textContent=days>0?'باقي '+days+' يوم على نهاية الفترة':'الفترة انتهت';
 const by={};tx.filter(t=>t.kind==='expense'||(t.kind==='transfer'&&t.category==='ادخار')).forEach(t=>by[t.category]=(by[t.category]||0)+t.amount);
 const distTotal=Object.values(by).reduce((s,v)=>s+v,0);
 const cats=Object.entries(by).sort((a,b)=>b[1]-a[1]);
 $('chart').innerHTML=cats.length?donut(cats,distTotal):'<div class="empty"><span class="e">🍩</span>لا صرف مسجل هالفترة بعد.</div>';
 const top=[...tx].filter(t=>t.kind==='expense').sort((a,b)=>b.amount-a.amount).slice(0,5);
 $('topSpend').innerHTML=top.length?top.map(t=>txRow(t,false)).join(''):'<div class="empty">—</div>';
 const unc=tx.filter(t=>t.kind==='expense'&&t.category==='غير مصنف');
 $('uncatCard').hidden=!unc.length;
 $('uncat').innerHTML=unc.map(t=>`<div class="tx"><span class="av" style="background:${col(t.category)}22">❓</span>
  <span class="grow"><span class="name">${esc(t.merchant||'بدون جهة')} · ${fmt(t.amount)}</span><small>${t.date} · على ايش صرفتها؟</small></span></div>
  <div class="row" style="margin:0 0 12px"><select id="c-${t.id}">${CATS.map(c=>`<option>${esc(c)}</option>`).join('')}</select>
  <button class="primary" style="flex:0 0 110px;min-height:52px" onclick="classify('${t.id}')">تصنيف</button></div>`).join('');
 $('catDetail').innerHTML=catDetail(filterCat,tx,distTotal);
 const periodDays=Math.round((new Date(end+'T00:00:00')-new Date(start+'T00:00:00'))/864e5)+1;
 const now=new Date(),today=now.getFullYear()+'-'+String(now.getMonth()+1).padStart(2,'0')+'-'+String(now.getDate()).padStart(2,'0');
 const elapsed=today<start?0:Math.min(periodDays,Math.round((new Date(today+'T00:00:00')-new Date(start+'T00:00:00'))/864e5)+1);
 const remaining=Math.max(0,periodDays-elapsed);
 const exp=tx.filter(t=>t.kind==='expense');
 const actual=exp.filter(t=>t.date<=today).reduce((s,t)=>s+t.amount,0);
 const futureKnown=exp.filter(t=>t.date>today).reduce((s,t)=>s+t.amount,0);
 const variableActual=exp.filter(t=>t.date<=today&&!t.recurring_key).reduce((s,t)=>s+t.amount,0);
 const daily=elapsed?variableActual/elapsed:0;
 const proj=elapsed===0?futureKnown:actual+futureKnown+daily*remaining;
 const prevEnd=new Date(start+'T00:00:00');prevEnd.setDate(prevEnd.getDate()-1);
 const prevStart=new Date(prevEnd);prevStart.setDate(SALARY_DAY);if(prevStart>prevEnd)prevStart.setMonth(prevStart.getMonth()-1);
 const iso=d=>d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');const prevSpend=D.transactions.filter(t=>t.kind==='expense'&&t.date>=iso(prevStart)&&t.date<=iso(prevEnd)).reduce((s,t)=>s+t.amount,0);
 const diff=prevSpend?Math.round((spend-prevSpend)/prevSpend*100):null;
 $('insights').innerHTML=`<div class="insGrid">
 <div class="ins"><span>متوسط الصرف اليومي المتغير</span><b>${fmt0(daily)} ⃁</b></div>
 <div class="ins"><span>توقع صرف نهاية الفترة</span><b>${fmt0(proj)} ⃁</b></div>
 <div class="ins"><span>أكبر تصنيف</span><b>${cats.length?ico(cats[0][0])+' '+esc(cats[0][0]):'—'}</b></div>
 <div class="ins"><span>عمليات الفترة</span><b>${tx.length}</b></div>
 <div class="ins"><span>نسبة الادخار من الدخل</span><b>${inc?Math.round(saved/inc*100):0}%</b></div>
 <div class="ins"><span>مقارنة بالفترة السابقة</span><b>${diff===null?'—':(diff>0?'▲ +':'▼ ')+diff+'%'}</b></div></div>`;
 $('basics').innerHTML=D.basics.map(b=>`<div class="tx"><span class="av" style="background:${col(b.category)}22">${ico(b.category)}</span>
  <span class="grow"><span class="name">${esc(b.label)}</span><small>${esc(b.category)}${b.day?' · يوم '+b.day:''}${b.note?' · '+esc(b.note):''}</small></span>
  <span class="amt">${fmt(b.amount)}</span></div>`).join('');
 renderList()}
function renderList(){const{start,end}=period();
 const q=$('q').value.trim().toLowerCase(),kind=$('fkind').value,per=$('fperiod').value,sort=$('fsort').value;
 const today=new Date().toISOString().slice(0,10);
 const from=per==='all'?'0000-01-01':per==='salary'?start:new Date(Date.now()-(+per-1)*864e5).toISOString().slice(0,10);
 const to=per==='salary'?end:'9999-12-31';
 let tx=D.transactions.filter(t=>t.date>=from&&t.date<=to)
  .filter(t=>!filterCat||t.category===filterCat)
  .filter(t=>!kind||t.kind===kind)
  .filter(t=>!q||(t.merchant+' '+t.note+' '+t.category).toLowerCase().includes(q));
 const sorts={new:(a,b)=>b.date.localeCompare(a.date)||b.amount-a.amount,old:(a,b)=>a.date.localeCompare(b.date),high:(a,b)=>b.amount-a.amount,low:(a,b)=>a.amount-b.amount};
 tx.sort(sorts[sort]||sorts.new);
 const totalOut=tx.filter(t=>t.kind==='expense').reduce((s,t)=>s+t.amount,0);
 $('resCount').textContent=tx.length+' نتيجة'+(totalOut?' · صرف '+fmt(totalOut)+' ⃁':'');
 const active=filterCat||q||kind||per!=='salary'||sort!=='new';
 const chip=$('clearChip');chip.classList.toggle('show',!!active);chip.textContent='✕ مسح الفلاتر';const cc=$('catChip');cc.classList.toggle('show',!!filterCat);cc.textContent=filterCat?'✕ '+ico(filterCat)+' '+filterCat:'';
 if(!tx.length){$('list').innerHTML='<div class="empty"><span class="e">🧾</span>لا عمليات مطابقة.<br>غيّر البحث أو الفلاتر.</div>';
  $('loadMore').hidden=true;$('pageInfo').textContent='';return}
 const page=tx.slice(0,shown);
 const groupByDay=(sort==='new'||sort==='old');
 const yest=new Date(Date.now()-864e5).toISOString().slice(0,10);
 let html='',last='';
 for(const t of page){
  if(groupByDay&&t.date!==last){last=t.date;
   const lbl=t.date===today?'اليوم':t.date===yest?'أمس':t.date;
   const dayTotal=tx.filter(x=>x.date===t.date&&x.kind==='expense').reduce((s,x)=>s+x.amount,0);
   html+=`<div class="dayhead">${lbl}${dayTotal?' · صرف '+fmt0(dayTotal)+' ⃁':''}</div>`}
  html+=txRow(t,true)}
 $('list').innerHTML=html;
 $('loadMore').hidden=shown>=tx.length;
 $('loadMore').textContent='تحميل المزيد ↓ ('+(tx.length-shown)+' باقية)';
 $('pageInfo').textContent='عرض '+page.length+' من '+tx.length+' عملية'}
async function addTx(){const b={amount:parseFloat($('amount').value),merchant:$('merchant').value,date:$('date').value,kind:$('kind').value,category:($('kind').value==='income'&&$('category').value!=='ادخار')?'دخل':$('category').value,note:$('note').value};
 if(!b.amount||!b.date)return toast('المبلغ والتاريخ مطلوبان');
 const r=await api('/api/tx','POST',b);
 if(r.ok){D=await r.json();render();$('amount').value='';$('merchant').value='';$('note').value='';$('sms').value='';setTab('manual');toast('انحفظت العملية ✓');window.scrollTo({top:0,behavior:'smooth'})}
 else toast('ما انحفظت، جرّب ثاني')}
async function delTx(id){if(!confirm('حذف العملية؟'))return;const r=await api('/api/tx/delete','POST',{id});D=await r.json();render();toast('انحذفت')}
async function reclassify(id){const r=await api('/api/tx/classify','POST',{id,category:$('e-'+id).value});D=await r.json();render();toast('تعدّل التصنيف ✓')}
async function classify(id){const r=await api('/api/tx/classify','POST',{id,category:$('c-'+id).value});D=await r.json();render();toast('تصنّفت ✓')}
async function parseSms(){const r=await api('/api/parse','POST',{text:$('sms').value});const d=await r.json();
 if(d.ignored){$('smsmsg').textContent=d.reason;return}
 if(d.amount)$('amount').value=d.amount;$('merchant').value=d.merchant||'';$('date').value=d.date;$('kind').value=d.kind;
 if(CATS.includes(d.category))$('category').value=d.category;
 setTab('manual');$('smsmsg').textContent='';toast('تعبّت الحقول، راجعها واضغط حفظ')}
async function loadSettings(){const r=await api('/api/settings');if(!r.ok)return toast('ما قدرت أجيب الإعدادات');const d=await r.json();
 $('setSalaryDay').value=d.salary_day;$('setCats').value=(d.categories||[]).join('\n');
 $('setBasics').value=JSON.stringify(d.basics||[],null,1);$('setSmsSecret').value=d.sms_secret||'';
 $('setSavingsBalance').value=d.savings_initial_balance??'';$('setSavingsLabel').value=d.savings_account_label||'';$('setSavingsLast4').value=d.savings_account_last4||''}
async function saveSettings(regen){let basics;try{basics=JSON.parse($('setBasics').value||'[]')}catch(e){return toast('JSON الأساسيات غير صالح')}
 const b={salary_day:parseInt($('setSalaryDay').value),categories:$('setCats').value.split('\n').map(x=>x.trim()).filter(Boolean),
 basics,new_pin:$('setPin').value,regenerate_sms_secret:!!regen,
 savings_initial_balance:parseFloat($('setSavingsBalance').value)||0,savings_account_label:$('setSavingsLabel').value,savings_account_last4:$('setSavingsLast4').value.trim()};
 const r=await api('/api/settings','POST',b);if(r.ok){toast('انحفظت الإعدادات ✓');$('setPin').value='';loadSettings()}else toast('ما انحفظت الإعدادات')}
$('loading').hidden=false;boot();
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send_body(self, code, body, ctype="application/json", extra=None):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b))); self.send_header("X-Content-Type-Options", "nosniff")
        if ctype.startswith(("text/html", "application/json")):
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache"); self.send_header("Expires", "0")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)
    def body_json(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n) or b"{}")
    def handle_sms(self, b):
        """POST /api/sms — bank SMS from your own iOS Shortcut, no middleman.

        Auth: X-API-Key header (or Authorization: Bearer, or {"secret": ...})
        matching sms_secret in config.json. Body: {"text": "<bank SMS>"}.
        """
        want = str(config().get("sms_secret") or "")
        if not want: return self.send_body(503, '{"error":"sms_secret not configured; open Settings to generate one"}')
        got = self.headers.get("X-API-Key") or ""
        if not got and (self.headers.get("Authorization") or "").startswith("Bearer "):
            got = self.headers["Authorization"][7:]
        if not got: got = str(b.get("secret") or b.get("api_key") or "")
        if not hmac.compare_digest(got, want): return self.send_body(401, '{"error":"unauthorized"}')
        text = str(b.get("text") or b.get("message") or b.get("sms") or "").strip()
        if not text: return self.send_body(400, '{"error":"missing text"}')
        parsed = parse_sms(text)
        log_sms(text, "ignored" if parsed.get("ignored") else
                ("unparsed" if not parsed.get("amount") else "accepted"))
        if parsed.get("ignored"):
            return self.send_body(200, json.dumps({"ok": True, "ignored": True, "reason": parsed["reason"]}, ensure_ascii=False))
        if not parsed.get("amount"):
            return self.send_body(422, '{"error":"could_not_parse_amount"}')
        fp = hashlib.sha256(re.sub(r"\s+", " ", text).encode()).hexdigest()
        with _LOCK:
            d = load()
            def _is_dup(t):
                if t.get("sms_hash") == fp: return True
                try:
                    if abs(float(t.get("amount", 0)) - parsed["amount"]) > 0.005: return False
                except Exception: return False
                if t.get("date") != parsed["date"] or t.get("kind") != parsed["kind"]: return False
                if parsed["kind"] != "expense": return True
                m1 = re.sub(r"\s+", " ", (t.get("merchant") or "").strip().lower())
                m2 = re.sub(r"\s+", " ", (parsed["merchant"] or "").strip().lower())
                return bool(m1 and m2 and (m1 in m2 or m2 in m1))
            _dup = next((t for t in d["transactions"] if _is_dup(t)), None)
            if _dup is not None:
                if not _dup.get("sms_hash"):
                    _dup["sms_hash"] = fp; save(d)
                return self.send_body(200, '{"ok":true,"duplicate":true}')
            tx = {"id": secrets.token_hex(6), "amount": parsed["amount"],
                  "merchant": (parsed["merchant"] or ("سداد بطاقة" if parsed["kind"] == "card_payment" else "عملية بنكية"))[:80], "date": parsed["date"],
                  "kind": parsed["kind"], "category": parsed["category"],
                  "note": "من رسالة بنك (اختصار)", "sms_hash": fp}
            d["transactions"].append(tx); save(d)
        return self.send_body(201, json.dumps({"ok": True, "transaction": tx}, ensure_ascii=False))
    def settings_payload(self):
        c = config()
        return {"salary_day": salary_day(), "categories": categories(),
                "basics": c.get("basics") or [], "sms_secret": c.get("sms_secret") or "",
                "savings_initial_balance": c.get("savings_initial_balance") or 0,
                "savings_initial_date": c.get("savings_initial_date") or "",
                "savings_account_label": c.get("savings_account_label") or "",
                "savings_account_last4": c.get("savings_account_last4") or ""}
    def do_GET(self):
        p = urlparse(self.path).path
        if p == "/favicon.svg": return self.send_body(200, FAVICON, "image/svg+xml")
        if p in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"): return self.send_body(200, open(os.path.join(BASE, "apple-touch-icon.png"), "rb").read(), "image/png")
        if p == "/": return self.send_body(200, PAGE.replace("__CATS__", json.dumps(categories(), ensure_ascii=False)).replace("__SALARY_DAY__", str(salary_day())), "text/html; charset=utf-8")
        if p == "/api/data":
            if not authed(self): return self.send_body(401, '{"error":"unauthorized"}')
            return self.send_body(200, json.dumps(load(), ensure_ascii=False))
        if p == "/api/settings":
            if not authed(self): return self.send_body(401, '{"error":"unauthorized"}')
            c = config()
            if not c.get("sms_secret"):  # generate on first visit to Settings
                c["sms_secret"] = secrets.token_urlsafe(32); save_config(c)
            return self.send_body(200, json.dumps(self.settings_payload(), ensure_ascii=False))
        return self.send_body(404, '{"error":"not found"}')
    def do_POST(self):
        p = urlparse(self.path).path
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
        try: b = json.loads(raw or b"{}")
        except Exception: b = {"text": raw.decode("utf-8", "replace")}
        if not isinstance(b, dict): b = {"text": str(b)}
        if p == "/api/sms": return self.handle_sms(b)
        if p == "/api/login":
            pin = str(b.get("pin", ""))
            want = config()["pin_hash"]
            got = hashlib.sha256(("finance:" + pin).encode()).hexdigest()
            if not hmac.compare_digest(got, want): return self.send_body(401, '{"error":"wrong pin"}')
            cookie = f"finance_session={session_token()}; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age={365*86400}"
            return self.send_body(200, '{"ok":true}', extra={"Set-Cookie": cookie})
        if p == "/api/logout":
            return self.send_body(200, '{"ok":true}', extra={"Set-Cookie": "finance_session=; HttpOnly; Secure; Path=/; Max-Age=0"})
        if not authed(self): return self.send_body(401, '{"error":"unauthorized"}')
        if p == "/api/settings":
            c = config()
            try: c["salary_day"] = min(28, max(1, int(b.get("salary_day", salary_day()))))
            except Exception: return self.send_body(400, '{"error":"invalid salary_day"}')
            if isinstance(b.get("categories"), list) and b["categories"]:
                c["categories"] = [str(x)[:40] for x in b["categories"] if str(x).strip()][:60]
            if isinstance(b.get("basics"), list): c["basics"] = b["basics"][:50]
            if "savings_initial_balance" in b:
                try: new_bal = round(float(b.get("savings_initial_balance") or 0), 2)
                except Exception: return self.send_body(400, '{"error":"invalid savings_initial_balance"}')
                if new_bal < 0: return self.send_body(400, '{"error":"invalid savings_initial_balance"}')
                try: old_bal = round(float(c.get("savings_initial_balance") or 0), 2)
                except Exception: old_bal = 0.0
                if new_bal != old_bal:
                    # New initial balance = current total: snapshot existing
                    # savings movements so they are not counted twice.
                    c["savings_initial_balance"] = new_bal
                    c["savings_initial_date"] = date.today().isoformat()
                    c["savings_baseline_tx_ids"] = [t["id"] for t in load()["transactions"] if savings_movement(t)]
            if "savings_account_label" in b: c["savings_account_label"] = str(b.get("savings_account_label") or "")[:60]
            if "savings_account_last4" in b:
                l4 = str(b.get("savings_account_last4") or "").strip()
                if l4 and not (l4.isdigit() and len(l4) == 4):
                    return self.send_body(400, '{"error":"savings_account_last4 must be 4 digits"}')
                c["savings_account_last4"] = l4
            if b.get("new_pin"):
                if not str(b["new_pin"]).isdigit() or not (4 <= len(str(b["new_pin"])) <= 8):
                    return self.send_body(400, '{"error":"pin must be 4-8 digits"}')
                c["pin_hash"] = hashlib.sha256(("finance:" + str(b["new_pin"])).encode()).hexdigest()
            if b.get("regenerate_sms_secret") or not c.get("sms_secret"):
                c["sms_secret"] = secrets.token_urlsafe(32)
            save_config(c)
            return self.send_body(200, json.dumps({"ok": True, **self.settings_payload()}, ensure_ascii=False))
        d = load()
        if p == "/api/parse": return self.send_body(200, json.dumps(parse_sms(str(b.get("text",""))), ensure_ascii=False))
        if p == "/api/tx":
            amt = float(b.get("amount") or 0)
            if amt <= 0 or b.get("kind") not in KINDS: return self.send_body(400, '{"error":"invalid"}')
            cat = b.get("category") if b.get("category") in categories() + ["دخل"] else "غير مصنف"
            d["transactions"].append({"id": secrets.token_hex(6), "amount": amt,
                "merchant": str(b.get("merchant",""))[:80], "date": str(b.get("date"))[:10],
                "kind": b["kind"], "category": cat, "note": str(b.get("note",""))[:200]})
            save(d); return self.send_body(200, json.dumps(d, ensure_ascii=False))
        if p == "/api/tx/delete":
            gone = [t for t in d["transactions"] if t["id"] == b.get("id") and t.get("recurring_key")]
            if gone: d.setdefault("deleted_recurring", []).append(gone[0]["recurring_key"])
            d["transactions"] = [t for t in d["transactions"] if t["id"] != b.get("id")]
            save(d); return self.send_body(200, json.dumps(d, ensure_ascii=False))
        if p == "/api/tx/classify":
            if b.get("category") not in categories(): return self.send_body(400, '{"error":"invalid"}')
            for t in d["transactions"]:
                if t["id"] == b.get("id"): t["category"] = b["category"]
            save(d); return self.send_body(200, json.dumps(d, ensure_ascii=False))
        return self.send_body(404, '{"error":"not found"}')

def init_config():
    if os.path.exists(CONFIG) and "--force" not in sys.argv:
        print("config.json already exists; use --init --force to overwrite."); return 1
    pin = os.environ.get("FINANCE_TRACKER_PIN") or getpass.getpass("Choose a PIN (4-8 digits): ")
    if not pin.isdigit() or not (4 <= len(pin) <= 8):
        print("PIN must be 4-8 digits."); return 1
    try: sd = min(28, max(1, int(os.environ.get("FINANCE_TRACKER_SALARY_DAY", "25"))))
    except Exception: sd = 25
    save_config({
        "pin_hash": hashlib.sha256(("finance:" + pin).encode()).hexdigest(),
        "session_secret": secrets.token_urlsafe(32),
        "sms_secret": secrets.token_urlsafe(32),
        "salary_day": sd, "categories": DEFAULT_CATEGORIES, "basics": [],
        "ignore_patterns": [r"(?:شحن|إضافة رصيد|اضافة رصيد|top.?up).{0,30}(?:برق|barq)|محفظة\s+(?:برق|barq)|(?:برق|barq)\s+wallet|لدى\s*:?\s*(?:برق|barq)(?![\w])"], "merchant_rules": []})
    print("config.json created (chmod 600). Edit basics in Settings (⚙️) or config.json;")
    print("copy sms_secret from Settings into your iOS Shortcut.")
    return 0

if __name__ == "__main__":
    if "--init" in sys.argv: sys.exit(init_config())
    if not config().get("pin_hash"):
        print("No config.json yet. Run: python3 server.py --init"); sys.exit(1)
    print(f"Finance Tracker on http://{HOST}:{PORT}")
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
