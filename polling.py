import os, re, sqlite3, time, requests
from datetime import datetime
from dotenv import load_dotenv

# ======== Config ========
load_dotenv()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
if not TELEGRAM_TOKEN:
    raise RuntimeError("Falta TELEGRAM_TOKEN en variables de entorno")
API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
CURRENCY = "CRC"
DB_PATH = os.getenv("DB_PATH", "data.db")
VALID_CATS = [f"u{i}" for i in range(8, 22)]

# ======== Utilidades ========
def normalize_cat(s: str) -> str:
    if not s: return ""
    import re
    s = s.strip().lower()
    s = re.sub(r"[ _-]", "", s)
    base = re.sub(r"[mf]$", "", s)   # u16m/u16f -> u16
    if base.startswith("sub"): base = "u"+base[3:]
    return base

def money(n: float) -> str:
    return ("₡" + f"{int(n):,}".replace(",", ".")) if CURRENCY=="CRC" else f"{CURRENCY} {n}"

def parse_items(text: str):
    import re
    parts = [p.strip() for p in re.split(r"[\n,]+", text) if p.strip()]
    items=[]
    for p in parts:
        m = re.match(r"^\s*(\d{1,3})\s+([a-z0-9 _-]{1,20})\s*$", p, re.I)
        if m:
            qty = int(m.group(1)); cat = normalize_cat(m.group(2))
            if qty>0 and cat: items.append({"cantidad": qty, "categoria": cat})
    return items

def send_message(chat_id, text):
    requests.post(f"{API}/sendMessage", json={"chat_id": chat_id, "text": text, "parse_mode":"Markdown"}, timeout=20)

# ======== DB ========
import sqlite3
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = db(); cur = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS tarifas(
        categoria TEXT PRIMARY KEY, fee INTEGER NOT NULL)""")
    cur.execute("""CREATE TABLE IF NOT EXISTS movimientos(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, chat_id TEXT NOT NULL,
        coach TEXT NOT NULL, categoria TEXT NOT NULL, cantidad INTEGER NOT NULL,
        fee_unit INTEGER NOT NULL, subtotal INTEGER NOT NULL, nota TEXT)""")
    conn.commit(); conn.close()

def ensure_default_tarifas():
    conn = db(); cur = conn.cursor()
    for cat in VALID_CATS:
        cur.execute("INSERT OR IGNORE INTO tarifas(categoria, fee) VALUES(?,0)", (cat,))
    conn.commit(); conn.close()

def get_tarifa(cat):
    conn = db(); cur = conn.cursor()
    cur.execute("SELECT fee FROM tarifas WHERE categoria=?", (cat,))
    row = cur.fetchone(); conn.close()
    return int(row["fee"]) if row else None

def set_tarifa(cat, fee):
    conn = db(); cur = conn.cursor()
    cur.execute(
        "INSERT INTO tarifas(categoria, fee) VALUES(?, ?) "
        "ON CONFLICT(categoria) DO UPDATE SET fee=excluded.fee", (cat, fee)
    )
    conn.commit(); conn.close()

def list_tarifas():
    conn = db(); cur = conn.cursor()
    cur.execute("SELECT categoria, fee FROM tarifas ORDER BY categoria")
    rows = [dict(r) for r in cur.fetchall()]; conn.close(); return rows

def add_mov(chat_id, coach, categoria, cantidad, fee_unit, subtotal, nota):
    conn = db(); cur = conn.cursor()
    cur.execute("""INSERT INTO movimientos(ts, chat_id, coach, categoria, cantidad, fee_unit, subtotal, nota)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (datetime.utcnow().isoformat(), str(chat_id), coach, categoria, cantidad, fee_unit, subtotal, nota))
    conn.commit(); conn.close()

def get_saldo(chat_id):
    conn = db(); cur = conn.cursor()
    cur.execute("SELECT COALESCE(SUM(subtotal),0) AS total FROM movimientos WHERE chat_id=?", (str(chat_id),))
    total = int(cur.fetchone()["total"]); conn.close(); return total

# ======== Loop de polling ========
def handle_message(msg):
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    text = (msg.get("text") or "").strip()
    name = ((msg.get("from", {}).get("first_name") or "") + " " + (msg.get("from", {}).get("last_name") or "")).strip() or str(chat_id)
    if not text:
        send_message(chat_id, "Envíame algo como:\n`2 u16, 1 u17`"); return

    t = text.lower()
    if t == "/ping":
        send_message(chat_id, "pong ✅"); return
    if t.startswith("/start"):
        send_message(chat_id,
            "¡Hola! Envíame `<cantidad> <categoría>` (U8–U21):\n"
            "`2 u16`\n`1 u17`\nTambién: `2 u16, 1 u17`\n\n"
            "Comandos:\n• `/tarifas`\n• `/setfee u16 3500`\n• `/saldo`")
        return
    if t.startswith("/tarifas"):
        rows = list_tarifas()
        if not rows: send_message(chat_id, "No hay tarifas. Usa `/setfee u16 3500`."); return
        lines = [f"• {r['categoria']} → {money(r['fee'])}" for r in rows]
        send_message(chat_id, "*Tarifas actuales:*\n" + "\n".join(lines)); return
    if t.startswith("/setfee"):
        parts = text.split()
        if len(parts)<3: send_message(chat_id, "Formato: `/setfee <categoria> <monto>`"); return
        cat = normalize_cat(parts[1])
        if cat not in VALID_CATS: send_message(chat_id, f"Categoría inválida: `{parts[1]}` (usa U8–U21)."); return
        try:
            fee = int(parts[2]); assert fee>0
        except:
            send_message(chat_id, "Monto inválido. Ej: `/setfee u16 3500`"); return
        set_tarifa(cat, fee)
        send_message(chat_id, f"Tarifa definida: *{cat}* → *{money(fee)}*"); return
    if t.startswith("/saldo"):
        send_message(chat_id, f"Tu saldo acumulado es: *{money(get_saldo(chat_id))}*"); return

    items = parse_items(text)
    if not items:
        send_message(chat_id, "No entendí. Ejemplos:\n`2 u16`\n`2 u16, 1 u17`"); return

    faltantes=[]; detalles=[]; total=0
    for it in items:
        cat=it["categoria"]
        if cat not in VALID_CATS: faltantes.append(cat); continue
        fee=get_tarifa(cat)
        if not fee or fee<=0: faltantes.append(cat); continue
        sub=it["cantidad"]*fee; total+=sub; detalles.append((it["cantidad"],cat,fee,sub))
    if faltantes:
        falt_txt="\n".join(f"• {c}" for c in sorted(set(faltantes)))
        send_message(chat_id, "Estas categorías no tienen tarifa definida (o no son válidas):\n"
                               f"{falt_txt}\n\nDefine con: `/setfee <cat> <monto>`"); return
    for qty,cat,fee,sub in detalles:
        add_mov(chat_id, name, cat, qty, fee, sub, text)
    desg = "\n".join([f"• {q} × {c} @ {money(f)} = {money(s)}" for q,c,f,s in detalles])
    send_message(chat_id, f"Registrado:\n{desg}\n\n*Total:* {money(total)}\nUsa `/saldo` para ver tu acumulado.")

def main():
    init_db(); ensure_default_tarifas()
    offset = None
    print("Polling iniciado… (Ctrl+C para salir)")
    while True:
        try:
            resp = requests.get(f"{API}/getUpdates", params={"timeout": 60, "offset": offset}, timeout=90)
            data = resp.json()
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message") or upd.get("edited_message")
                if msg: handle_message(msg)
        except KeyboardInterrupt:
            print("Saliendo…"); break
        except Exception as e:
            print("Error en polling:", e)
            time.sleep(2)

if __name__ == "__main__":
    main()
