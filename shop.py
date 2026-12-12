#!/usr/bin/env python3
"""Shop-service bot logic: pure functions, no Telegram objects.

`Engine` keeps per-user state in memory and returns a list of actions
(text + optional inline keyboard) that the Telegram layer sends.

Data is kept in a JSON file and mirrored to a pinned message in the owner's
chat, so a redeploy on an ephemeral filesystem doesn't wipe the shop's menu.
"""
import hashlib
import json
import os
import secrets
import time

DEFAULT_DATA = {
    "shop": {"name": "", "hours": "", "address": "", "phone": "", "location": ""},
    "menu": [],
    "password": None,
    "salt": None,
    "owner_id": None,
}


def _hash(password, salt):
    return hashlib.sha256((salt + password).encode("utf-8")).hexdigest()


class Store:
    def __init__(self, path, owner_chat_id=None):
        self.path = path
        self.owner_chat_id = owner_chat_id
        self.data = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                d = json.load(fh)
            base = json.loads(json.dumps(DEFAULT_DATA))
            base.update(d)
            base["shop"] = {**DEFAULT_DATA["shop"], **(d.get("shop") or {})}
            return base
        except Exception:
            return json.loads(json.dumps(DEFAULT_DATA))

    def save(self):
        tmp = self.path + ".tmp"
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    # --- owner
    def owner_id(self):
        """The shop owner's chat id: the claimed owner, else the env fallback."""
        return self.data.get("owner_id") or self.owner_chat_id

    def claim_owner(self, uid):
        if not self.data.get("owner_id"):
            self.data["owner_id"] = int(uid)
            self.save()
            return True
        return False

    # --- shop fields
    def set_shop(self, field, value):
        self.data["shop"][field] = clean(value)
        self.save()

    # --- menu
    def next_id(self):
        return max([i["id"] for i in self.data["menu"]] or [0]) + 1

    def add_item(self, name, price, desc=""):
        item = {"id": self.next_id(), "name": clean(name), "price": price, "desc": clean(desc)}
        self.data["menu"].append(item)
        self.save()
        return item

    def remove_item(self, item_id):
        before = len(self.data["menu"])
        self.data["menu"] = [i for i in self.data["menu"] if i["id"] != int(item_id)]
        self.save()
        return before != len(self.data["menu"])

    # --- password
    def set_password(self, password):
        salt = secrets.token_hex(8)
        self.data["salt"] = salt
        self.data["password"] = _hash(password, salt)
        self.save()

    def check_password(self, password):
        if not self.data.get("password"):
            return False
        return _hash(password, self.data["salt"]) == self.data["password"]

    def has_password(self):
        return bool(self.data.get("password"))


MD_STRIP = str.maketrans({c: None for c in "*_`[]()~>"})


def clean(value):
    """Strip characters that would break Telegram Markdown in our messages."""
    return (value or "").translate(MD_STRIP).strip()


def _btn(text, data):
    return {"text": text, "data": data}


def money(v):
    v = float(v)
    return str(int(v)) if v == int(v) else f"{v:g}"


class Engine:
    """One instance for the whole bot; per-user state lives in self.users."""

    def __init__(self, store):
        self.store = store
        self.users = {}

    def state(self, uid):
        return self.users.setdefault(uid, {"flow": None, "draft": {}, "cart": []})

    # ---------------------------------------------------------------- rendering
    def shop_name(self):
        return self.store.data["shop"].get("name") or "محلنا"

    def main_menu(self, uid):
        s = self.store.data["shop"]
        name = self.shop_name()
        lines = [f"*{name}*"]
        if s.get("hours"):
            lines.append(f"🕒 {s['hours']}")
        if s.get("address"):
            lines.append(f"📍 {s['address']}")
        if s.get("phone"):
            lines.append(f"📞 {s['phone']}")
        lines.append("\nاختار من الأزرار:")
        rows = [
            [_btn("📋 المنيو", "menu"), _btn("🛒 اطلب", "order")],
            [_btn("🕒 المواعيد", "hours"), _btn("📍 العنوان", "address")],
            [_btn("📞 التواصل", "contact")],
        ]
        if self.is_owner(uid):
            rows.append([_btn("⚙️ لوحة صاحب المحل", "owner")])
        return [{"text": "\n".join(lines), "buttons": rows}]

    def is_owner(self, uid):
        oid = self.store.owner_id()
        return oid is not None and int(uid) == int(oid)

    def menu_text(self):
        items = self.store.data["menu"]
        if not items:
            return "المنيو لسه فاضي. صاحب المحل يضيف الأصناف من لوحة التحكم."
        out = ["*المنيو*"]
        for i in items:
            line = f"• {i['name']} — {money(i['price'])} جنيه"
            if i.get("desc"):
                line += f"\n   {i['desc']}"
            out.append(line)
        return "\n".join(out)

    def menu_kb(self, prefix="add"):
        rows = [[_btn(f"{i['name']} — {money(i['price'])}", f"{prefix}:{i['id']}")
                 for i in self.store.data["menu"][n:n + 2]]
                for n in range(0, len(self.store.data["menu"]), 2)]
        rows.append([_btn("⬅️ رجوع", "home")])
        return rows

    # ---------------------------------------------------------------- customer
    def show_menu(self):
        return [{"text": self.menu_text(), "buttons": [[_btn("⬅️ رجوع", "home")]]}]

    def show_hours(self):
        v = self.store.data["shop"].get("hours")
        return [{"text": f"🕒 *المواعيد*\n{v}" if v else "المواعيد لسه مش متسجلة.",
                 "buttons": [[_btn("⬅️ رجوع", "home")]]}]

    def show_address(self):
        s = self.store.data["shop"]
        txt = f"📍 *العنوان*\n{s.get('address') or 'لسه مش متسجل.'}"
        if s.get("location"):
            txt += f"\n\n🗺 {s['location']}"
        return [{"text": txt, "buttons": [[_btn("⬅️ رجوع", "home")]]}]

    def show_contact(self):
        v = self.store.data["shop"].get("phone")
        return [{"text": f"📞 *التواصل*\n{v}" if v else "رقم التواصل لسه مش متسجل.",
                 "buttons": [[_btn("⬅️ رجوع", "home")]]}]

    def start_order(self, uid):
        if not self.store.data["menu"]:
            return [{"text": "المنيو لسه فاضي.", "buttons": [[_btn("⬅️ رجوع", "home")]]}]
        st = self.state(uid)
        st["flow"] = "ordering"
        st["cart"] = []
        return [{"text": "اختار الأصناف اللي عايزها:", "buttons": self._order_kb(uid)}]

    def _order_kb(self, uid):
        st = self.state(uid)
        rows = self.menu_kb("add")
        total_qty = sum(l["qty"] for l in st["cart"])
        rows.insert(0, [_btn(f"✅ خلصت ({total_qty})", "cart")])
        return rows

    def add_to_cart(self, uid, item_id):
        st = self.state(uid)
        item = next((i for i in self.store.data["menu"] if i["id"] == int(item_id)), None)
        if not item:
            return [{"text": "الصنف مش موجود.", "buttons": self._order_kb(uid)}]
        for line in st["cart"]:
            if line["id"] == item["id"]:
                line["qty"] += 1
                break
        else:
            st["cart"].append({"id": item["id"], "name": item["name"],
                               "price": float(item["price"]), "qty": 1})
        return [{"text": f"اتضاف: {item['name']} ✅\nتحب تضيف حاجة تانية؟",
                 "buttons": self._order_kb(uid)}]

    def cart_total(self, uid):
        return sum(l["price"] * l["qty"] for l in self.state(uid)["cart"])

    def show_cart(self, uid):
        st = self.state(uid)
        if not st["cart"]:
            return [{"text": "السلة فاضية.", "buttons": self._order_kb(uid)}]
        lines = ["🛒 *طلبك*"]
        for l in st["cart"]:
            lines.append(f"• {l['name']} × {l['qty']} = {money(l['price'] * l['qty'])} جنيه")
        lines.append(f"\n*الإجمالي: {money(self.cart_total(uid))} جنيه*")
        rows = [[_btn("✅ تأكيد الطلب", "checkout")],
                [_btn("🧹 مسح السلة", "clear"), _btn("➕ ضيف تاني", "order")],
                [_btn("⬅️ رجوع", "home")]]
        return [{"text": "\n".join(lines), "buttons": rows}]

    def checkout(self, uid):
        st = self.state(uid)
        if not st["cart"]:
            return [{"text": "السلة فاضية.", "buttons": [[_btn("⬅️ رجوع", "home")]]}]
        st["flow"] = "ask_name"
        return [{"text": "اكتب اسمك من فضلك:"}]

    def order_summary(self, uid, name, phone, username=""):
        st = self.state(uid)
        lines = ["🛒 *أوردر جديد*", f"الاسم: {name}", f"الرقم: {phone}"]
        if username:
            lines.append(f"تليجرام: @{username}")
        lines.append("")
        for l in st["cart"]:
            lines.append(f"• {l['name']} × {l['qty']} = {money(l['price'] * l['qty'])} جنيه")
        lines.append(f"\n*الإجمالي: {money(self.cart_total(uid))} جنيه*")
        lines.append(f"\nوقت الطلب: {time.strftime('%Y-%m-%d %H:%M')}")
        return "\n".join(lines)

    # ------------------------------------------------------------------- owner
    def owner_gate(self, uid):
        st = self.state(uid)
        if not self.store.has_password():
            st["flow"] = "set_password"
            return [{"text": "أهلاً! دي أول مرة.\nاكتب كلمة سر لوحة صاحب المحل (٤ حروف على الأقل):"}]
        st["flow"] = "ask_password"
        return [{"text": "اكتب كلمة سر صاحب المحل:"}]

    def owner_panel(self):
        s = self.store.data["shop"]
        lines = ["⚙️ *لوحة صاحب المحل*",
                 f"الاسم: {s.get('name') or '—'}",
                 f"المواعيد: {s.get('hours') or '—'}",
                 f"العنوان: {s.get('address') or '—'}",
                 f"التواصل: {s.get('phone') or '—'}",
                 f"عدد الأصناف: {len(self.store.data['menu'])}"]
        rows = [
            [_btn("✏️ اسم المحل", "o_name"), _btn("🕒 المواعيد", "o_hours")],
            [_btn("📍 العنوان", "o_address"), _btn("📞 التواصل", "o_phone")],
            [_btn("🍽 المنيو", "o_menu"), _btn("🔑 كلمة السر", "o_pass")],
            [_btn("⬅️ رجوع", "home")],
        ]
        return [{"text": "\n".join(lines), "buttons": rows}]

    def owner_menu(self):
        rows = []
        for i in self.store.data["menu"]:
            rows.append([_btn(f"❌ {i['name']} — {money(i['price'])}", f"del:{i['id']}")])
        rows.append([_btn("➕ ضيف صنف", "add_item")])
        rows.append([_btn("⬅️ رجوع", "owner")])
        txt = self.menu_text() + "\n\n(دوس على الصنف عشان تمسحه)"
        return [{"text": txt, "buttons": rows}]

    # ------------------------------------------------------------------ router
    def handle(self, uid, action, text=None, username=""):
        """action is a callback_data string, or None for a plain text message."""
        st = self.state(uid)
        flow = st.get("flow")
        uid = int(uid)

        # ---- text input flows
        if action is None:
            if flow == "set_password":
                if len(text or "") < 4:
                    return [{"text": "كلمة السر قصيرة. اكتب ٤ حروف على الأقل:"}]
                self.store.set_password(text)
                st["flow"] = None
                return [{"text": "تمام ✅ كلمة السر اتسجلت."}] + self.owner_panel()
            if flow == "ask_password":
                if not self.store.check_password(text or ""):
                    return [{"text": "كلمة السر غلط. جرب تاني:"}]
                st["flow"] = None
                return self.owner_panel()
            if flow and flow.startswith("o_"):
                field = flow[2:]
                value = (text or "").strip()
                if field == "pass":
                    if len(value) < 4:
                        return [{"text": "كلمة السر قصيرة. اكتب ٤ حروف على الأقل:"}]
                    self.store.set_password(value)
                    st["flow"] = None
                    return [{"text": "تم تغيير كلمة السر ✅"}] + self.owner_panel()
                self.store.set_shop(field, value)
                st["flow"] = None
                return [{"text": "تم الحفظ ✅"}] + self.owner_panel()
            if flow == "item_name":
                st["draft"] = {"name": (text or "").strip()}
                st["flow"] = "item_price"
                return [{"text": f"اسم الصنف: {st['draft']['name']}\nاكتب السعر بالجنيه (رقم فقط):"}]
            if flow == "item_price":
                raw = (text or "").replace("جنيه", "").strip()
                try:
                    price = float(raw)
                    if price < 0:
                        raise ValueError
                except ValueError:
                    return [{"text": "السعر لازم يكون رقم. اكتب السعر تاني:"}]
                st["draft"]["price"] = price
                st["flow"] = "item_desc"
                return [{"text": "تحب تضيف وصف قصير للصنف؟ اكتبه، أو اكتب \"تخطي\"."}]
            if flow == "item_desc":
                desc = "" if (text or "").strip() in ("تخطي", "تخطى", "-") else (text or "").strip()
                d = st["draft"]
                self.store.add_item(d["name"], d["price"], desc)
                st["flow"] = None
                st["draft"] = {}
                return [{"text": "اتضاف الصنف ✅"}] + self.owner_menu()
            if flow == "ask_name":
                st["draft"] = {"name": (text or "").strip()}
                st["flow"] = "ask_phone"
                return [{"text": "اكتب رقم تليفونك:"}]
            if flow == "ask_phone":
                phone = (text or "").strip()
                if len("".join(ch for ch in phone if ch.isdigit())) < 8:
                    return [{"text": "الرقم مش مظبوط. اكتبه بالأرقام:"}]
                st["draft"]["phone"] = phone
                st["flow"] = None
                return [{"text": "تمام. دوس تأكيد عشان نبعت الطلب للمحل.",
                         "buttons": [[_btn("✅ ابعت الطلب", "send_order")],
                                     [_btn("✖️ إلغاء", "home")]]}]
            return self.main_menu(uid)

        # ---- buttons
        if action == "home":
            st["flow"] = None
            return self.main_menu(uid)
        if action == "menu":
            return self.show_menu()
        if action == "hours":
            return self.show_hours()
        if action == "address":
            return self.show_address()
        if action == "contact":
            return self.show_contact()
        if action == "order":
            return self.start_order(uid)
        if action.startswith("add:"):
            return self.add_to_cart(uid, action.split(":", 1)[1])
        if action == "cart":
            return self.show_cart(uid)
        if action == "clear":
            st["cart"] = []
            return [{"text": "اتمسحت السلة."}] + self.start_order(uid)
        if action == "checkout":
            return self.checkout(uid)
        if action == "send_order":
            d = st.get("draft") or {}
            if not d.get("name") or not d.get("phone"):
                return [{"text": "في بيانات ناقصة. ابدأ الطلب تاني من الأول.",
                         "buttons": [[_btn("⬅️ رجوع", "home")]]}]
            summary = self.order_summary(uid, d["name"], d["phone"], username)
            st["cart"] = []
            st["draft"] = {}
            st["flow"] = None
            return [{"text": summary, "to": "owner"},
                    {"text": "تم إرسال طلبك ✅\nهنكلمك على الرقم اللي كتبته.",
                     "buttons": [[_btn("⬅️ رجوع", "home")]]}]
        # owner area
        if action == "owner":
            return self.owner_gate(uid)
        if not self.is_owner(uid):
            return self.main_menu(uid)
        if action == "o_menu":
            return self.owner_menu()
        if action == "o_pass":
            st["flow"] = "o_pass"
            return [{"text": "اكتب كلمة السر الجديدة (٤ حروف على الأقل):"}]
        if action.startswith("o_"):
            field = action[2:]
            if field in ("name", "hours", "address", "phone", "location"):
                st["flow"] = f"o_{field}"
                labels = {"name": "اسم المحل", "hours": "المواعيد",
                          "address": "العنوان", "phone": "رقم التواصل",
                          "location": "لينك اللوكيشن"}
                return [{"text": f"اكتب {labels[field]}:"}]
        if action == "add_item":
            st["flow"] = "item_name"
            return [{"text": "اسم الصنف:"}]
        if action.startswith("del:"):
            ok = self.store.remove_item(action.split(":", 1)[1])
            return [{"text": "اتمسح ✅" if ok else "الصنف مش موجود."}] + self.owner_menu()
        return self.main_menu(uid)
