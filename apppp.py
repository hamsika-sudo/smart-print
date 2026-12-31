import os
import re
import uuid
import sqlite3
import hashlib
import hmac
import inspect
from pathlib import Path
from urllib.parse import quote
from contextlib import contextmanager
from datetime import datetime

import pandas as pd
import requests
import streamlit as st


# =========================================================
# SMART PRINT - SMART STATIONERY MANAGEMENT SYSTEM
# =========================================================

APP_NAME = "Smart Print"

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
DB_FILE = BASE_DIR / "smart_print.db"

UPLOAD_DIR.mkdir(exist_ok=True)

MAX_FILE_SIZE_MB = 20

# set_page_config MUST be the first Streamlit call
st.set_page_config(
    page_title="Smart Print | Printing & Stationery",
    page_icon="🖨️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Newer Streamlit versions replaced use_container_width with width="stretch".
# This works on both old and new versions.
if "width" in inspect.signature(st.button).parameters:
    FULL = {"width": "stretch"}
else:
    FULL = {"use_container_width": True}


# =========================================================
# DESIGN
# =========================================================

st.markdown("""
<style>
    .stApp { background: #F3F8FF; color: #18344D; }
    [data-testid="stHeader"] { background: rgba(243,248,255,0.95); }
    [data-testid="stSidebar"] {
        background: linear-gradient(180deg,#DCEEFF,#F5FAFF);
        border-right: 1px solid #D5E6F7;
    }
    [data-testid="stSidebar"] * { color: #17466D; }
    h1, h2, h3 { color: #164B78 !important; }
    p, label, .stMarkdown { color: #294B68; }

    .hero {
        background: linear-gradient(120deg,#1265A8,#3198D5);
        color: white; padding: 32px; border-radius: 20px;
        margin-bottom: 24px; box-shadow: 0 5px 18px rgba(28,95,150,.12);
    }
    .hero h1, .hero h2, .hero p { color: white !important; }

    .feature-card {
        background: white; padding: 20px; border-radius: 16px;
        border: 1px solid #DCEAF8; box-shadow: 0 3px 12px rgba(40,90,140,.06);
        min-height: 120px;
    }
    div[data-testid="stMetric"] {
        background: white; border: 1px solid #DCEAF8;
        padding: 17px; border-radius: 14px;
    }
    div.stButton > button {
        background: #176EAE; color: white; border: none;
        border-radius: 10px; padding: 9px 18px; font-weight: 600;
    }
    div.stButton > button:hover { background: #10588E; color: white; border: none; }
    div[data-testid="stForm"] {
        background: white; border: 1px solid #DFEAF5;
        padding: 20px; border-radius: 15px;
    }
    div[data-testid="stExpander"] { background: white; border-radius: 12px; }
    .footer { text-align: center; color: #7891A8; padding: 24px 0; font-size: 13px; }
</style>
""", unsafe_allow_html=True)


# =========================================================
# HELPERS
# =========================================================

def flash(message, kind="success"):
    """Store a message that survives st.rerun()."""
    st.session_state.setdefault("flash", []).append((kind, message))


def show_flash():
    for kind, message in st.session_state.pop("flash", []):
        getattr(st, kind)(message)


def current_time():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def rupees(value):
    return f"₹{float(value):,.2f}"


# =========================================================
# DATABASE
# =========================================================

@contextmanager
def db():
    conn = sqlite3.connect(DB_FILE, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------- passwords (defined before use) ----------

def make_password(password):
    salt = os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), 200000
    ).hex()
    return salt + "$" + digest


def check_password(password, saved):
    try:
        salt, expected = saved.split("$", 1)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), salt.encode(), 200000
        ).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, AttributeError):
        return False


ADMIN_PHONE = os.getenv("SMARTPRINT_ADMIN_PHONE", "9999999999")
ADMIN_PASSWORD = os.getenv("SMARTPRINT_ADMIN_PASSWORD", "SmartPrint@123")
USING_DEFAULT_ADMIN = "SMARTPRINT_ADMIN_PASSWORD" not in os.environ


def initialize_database():
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phone TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS print_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_code TEXT UNIQUE NOT NULL,
            student_id INTEGER NOT NULL,
            student_name TEXT NOT NULL,
            student_phone TEXT NOT NULL,
            original_filename TEXT NOT NULL,
            stored_filename TEXT NOT NULL,
            print_color TEXT NOT NULL,
            sides TEXT NOT NULL,
            page_range TEXT NOT NULL,
            page_count INTEGER NOT NULL,
            copies INTEGER NOT NULL,
            instructions TEXT,
            amount REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending',
            whatsapp_sent INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(student_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            price REAL NOT NULL,
            stock INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS stationery_sales (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            student_name TEXT NOT NULL,
            product_id INTEGER,
            product_name TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            unit_price REAL NOT NULL,
            total REAL NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS settings (
            setting_key TEXT PRIMARY KEY,
            setting_value TEXT NOT NULL
        );
        """)

        defaults = {"bw_price": "2", "color_price": "10", "double_discount": "0"}
        for key, value in defaults.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (setting_key, setting_value) VALUES (?,?)",
                (key, value),
            )

        existing = conn.execute(
            "SELECT id FROM users WHERE phone=?", (ADMIN_PHONE,)
        ).fetchone()

        if not existing:
            conn.execute(
                "INSERT INTO users (name,phone,password_hash,role,created_at) "
                "VALUES (?,?,?,?,?)",
                ("Shopkeeper", ADMIN_PHONE, make_password(ADMIN_PASSWORD),
                 "shopkeeper", current_time()),
            )


# =========================================================
# ACCOUNTS
# =========================================================

def register_student(name, phone, password):
    name = name.strip()
    phone = re.sub(r"\D", "", phone)

    if not name:
        return False, "Enter your full name."
    if len(phone) != 10:
        return False, "Enter a valid 10-digit mobile number."
    if len(password) < 8:
        return False, "Password must have at least 8 characters."

    try:
        with db() as conn:
            conn.execute(
                "INSERT INTO users (name,phone,password_hash,role,created_at) "
                "VALUES (?,?,?,?,?)",
                (name, phone, make_password(password), "student", current_time()),
            )
        return True, "Registration successful. Please log in."
    except sqlite3.IntegrityError:
        return False, "This mobile number is already registered."


def authenticate(phone, password):
    phone = re.sub(r"\D", "", phone)

    with db() as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE phone=?", (phone,)
        ).fetchone()

    if user and check_password(password, user["password_hash"]):
        st.session_state.user = dict(user)
        return True
    return False


def change_user_password(user_id, old_password, new_password):
    if len(new_password) < 8:
        return False, "New password must have at least 8 characters."

    with db() as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE id=?", (user_id,)
        ).fetchone()

        if not user or not check_password(old_password, user["password_hash"]):
            return False, "Current password is incorrect."

        conn.execute(
            "UPDATE users SET password_hash=? WHERE id=?",
            (make_password(new_password), user_id),
        )
    return True, "Password changed successfully."


# =========================================================
# SETTINGS AND PRICING
# =========================================================

def get_setting(key, default="0"):
    with db() as conn:
        result = conn.execute(
            "SELECT setting_value FROM settings WHERE setting_key=?", (key,)
        ).fetchone()
    return result["setting_value"] if result else default


def set_setting(key, value):
    with db() as conn:
        conn.execute("""
            INSERT INTO settings(setting_key,setting_value) VALUES (?,?)
            ON CONFLICT(setting_key)
            DO UPDATE SET setting_value=excluded.setting_value
        """, (key, str(value)))


def calculate_price(color, sides, pages, copies):
    key = "bw_price" if color == "Black & White" else "color_price"
    rate = float(get_setting(key, "2" if key == "bw_price" else "10"))
    total = rate * int(pages) * int(copies)

    if sides == "Double-sided":
        discount = float(get_setting("double_discount", "0"))
        total *= (1 - discount / 100)

    return round(total, 2)


# =========================================================
# FILE UPLOAD
# =========================================================

ALLOWED_EXTENSIONS = {".pdf", ".doc", ".docx", ".jpg", ".jpeg", ".png"}


def save_document(uploaded):
    extension = Path(uploaded.name).suffix.lower()

    if extension not in ALLOWED_EXTENSIONS:
        raise ValueError("This file format is not supported.")
    if uploaded.size > MAX_FILE_SIZE_MB * 1024 * 1024:
        raise ValueError(f"Maximum file size is {MAX_FILE_SIZE_MB} MB.")

    stored_name = uuid.uuid4().hex + extension
    with open(UPLOAD_DIR / stored_name, "wb") as file:
        file.write(uploaded.getbuffer())
    return stored_name


# =========================================================
# WHATSAPP
# =========================================================

def send_whatsapp(phone, student_name, order_code):
    token = os.getenv("WHATSAPP_TOKEN")
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID")
    template = os.getenv("WHATSAPP_TEMPLATE_NAME")

    if not token or not phone_id or not template:
        return False, "WhatsApp credentials are not configured."

    recipient = re.sub(r"\D", "", phone)
    if len(recipient) == 10:
        recipient = "91" + recipient

    version = os.getenv("WHATSAPP_GRAPH_VERSION", "v23.0")
    language = os.getenv("WHATSAPP_TEMPLATE_LANGUAGE", "en")
    url = f"https://graph.facebook.com/{version}/{phone_id}/messages"

    payload = {
        "messaging_product": "whatsapp",
        "to": recipient,
        "type": "template",
        "template": {
            "name": template,
            "language": {"code": language},
            "components": [{
                "type": "body",
                "parameters": [
                    {"type": "text", "text": student_name},
                    {"type": "text", "text": order_code},
                ],
            }],
        },
    }

    try:
        response = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
            timeout=20,
        )
        if response.ok:
            return True, "WhatsApp message accepted by Meta."
        return False, response.text[:400]
    except requests.RequestException as error:
        return False, str(error)


# =========================================================
# COMMON HEADER / FOOTER
# =========================================================

def show_header():
    st.markdown("""
    <div class="hero">
        <h1>🖨️ SMART PRINT</h1>
        <p>Smart Stationery Management System</p>
        <p>Upload • Print • Track • Shop</p>
    </div>
    """, unsafe_allow_html=True)
    show_flash()


def show_footer():
    st.markdown("""
    <div class="footer">
        SMART PRINT | Smart Stationery Management System
        <br>Your Printing, Made Simple.
    </div>
    """, unsafe_allow_html=True)


# =========================================================
# LOGIN / REGISTRATION
# =========================================================

def authentication_page():
    show_header()

    st.markdown("## Welcome to Smart Print")
    st.write(
        "A simple place to upload your documents, "
        "order printouts and purchase stationery."
    )

    login_tab, register_tab = st.tabs(["🔐 Login", "📝 Student Registration"])

    with login_tab:
        st.subheader("Login to Your Account")

        with st.form("login_form"):
            phone = st.text_input("Mobile Number", placeholder="Enter your 10-digit number")
            password = st.text_input("Password", type="password")
            login = st.form_submit_button("Login", type="primary", **FULL)

        if login:
            if authenticate(phone, password):
                st.rerun()
            else:
                st.error("Incorrect mobile number or password.")

        if USING_DEFAULT_ADMIN:
            st.info(
                f"Demo shopkeeper login: {ADMIN_PHONE} | Password: {ADMIN_PASSWORD}\n\n"
                "(Set SMARTPRINT_ADMIN_PASSWORD before real use.)"
            )

    with register_tab:
        st.subheader("Create Student Account")

        with st.form("registration_form"):
            name = st.text_input("Full Name")
            reg_phone = st.text_input("Mobile Number", max_chars=10)
            reg_password = st.text_input("Create Password", type="password")
            confirm = st.text_input("Confirm Password", type="password")
            register = st.form_submit_button("Register", **FULL)

        if register:
            if reg_password != confirm:
                st.error("Passwords do not match.")
            else:
                success, message = register_student(name, reg_phone, reg_password)
                (st.success if success else st.error)(message)

    show_footer()


# =========================================================
# STUDENT PAGES
# =========================================================

def student_home(user):
    show_header()
    st.title(f"Welcome, {user['name']}!")
    st.write("What would you like to do today?")

    a, b, c = st.columns(3)
    cards = [
        (a, "📄", "Upload & Print", "Upload your documents and choose printing options."),
        (b, "📦", "Track Orders", "View your printing order status and history."),
        (c, "📚", "Stationery Shop", "Browse available stationery and prices."),
    ]
    for col, icon, title, text in cards:
        with col:
            st.markdown(f"""
            <div class="feature-card">
                <h2>{icon}</h2><h3>{title}</h3><p>{text}</p>
            </div>
            """, unsafe_allow_html=True)

    st.subheader("Your Account")

    with db() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS total FROM print_orders WHERE student_id=?",
            (user["id"],),
        ).fetchone()["total"]

        pending = conn.execute(
            "SELECT COUNT(*) AS total FROM print_orders "
            "WHERE student_id=? AND status IN ('Pending','Processing')",
            (user["id"],),
        ).fetchone()["total"]

    x, y = st.columns(2)
    x.metric("Total Print Orders", count)
    y.metric("Orders in Progress", pending)

    st.info("Choose an option from the Student Menu in the left sidebar.")


def student_print_page(user):
    show_header()
    st.title("📄 Upload Document for Printing")
    st.write("Upload your file and select your preferred printing options.")

    # Changing this key resets the uploader after a successful order
    upload_n = st.session_state.get("upload_n", 0)

    uploaded = st.file_uploader(
        "Choose your document",
        type=["pdf", "doc", "docx", "jpg", "jpeg", "png"],
        key=f"uploader_{upload_n}",
    )

    left, right = st.columns(2)

    with left:
        color = st.selectbox("Printing Type", ["Black & White", "Colour"])
        sides = st.selectbox("Printing Sides", ["Single-sided", "Double-sided"])
        pages = st.number_input("Number of Pages", min_value=1, max_value=1000, value=1)

    with right:
        copies = st.number_input("Number of Copies", min_value=1, max_value=500, value=1)
        page_range = st.text_input(
            "Page Range", value="All pages", placeholder="Example: 1-5, 8, 10-12"
        )

    instructions = st.text_area(
        "Additional Instructions",
        placeholder="Example: Staple the pages, print neatly...",
    )

    # Outside a form, so the estimate updates live
    estimate = calculate_price(color, sides, pages, copies)
    st.info(f"Estimated Printing Cost: {rupees(estimate)}")

    if st.button("🖨️ Place Print Order", type="primary", **FULL):
        if uploaded is None:
            st.error("Please upload your document.")
        elif not page_range.strip():
            st.error("Please enter the page range.")
        else:
            try:
                stored_name = save_document(uploaded)
                order_code = "SP-" + uuid.uuid4().hex[:8].upper()
                now = current_time()

                with db() as conn:
                    conn.execute("""
                        INSERT INTO print_orders (
                            order_code,student_id,student_name,student_phone,
                            original_filename,stored_filename,print_color,sides,
                            page_range,page_count,copies,instructions,amount,
                            status,created_at,updated_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """, (
                        order_code, user["id"], user["name"], user["phone"],
                        uploaded.name, stored_name, color, sides,
                        page_range.strip(), int(pages), int(copies),
                        instructions.strip(), estimate, "Pending", now, now,
                    ))

                flash(
                    f"Your print order has been placed! Your Order ID is "
                    f"**{order_code}**. Track it under My Print Orders."
                )
                st.session_state.upload_n = upload_n + 1
                st.rerun()

            except ValueError as error:
                st.error(str(error))
            except sqlite3.Error as error:
                st.error(f"Unable to place order: {error}")

    st.caption(
        "Supported documents: PDF, DOC, DOCX, JPG, JPEG and PNG. "
        f"Maximum upload size: {MAX_FILE_SIZE_MB} MB."
    )
    st.caption("Page count is entered by you. Please enter the correct number of pages.")


def student_orders_page(user):
    show_header()
    st.title("📦 My Print Orders")

    with db() as conn:
        orders = conn.execute(
            "SELECT * FROM print_orders WHERE student_id=? ORDER BY id DESC",
            (user["id"],),
        ).fetchall()

    if not orders:
        st.info("You have not placed any print orders yet.")
        return

    for order in orders:
        with st.expander(
            f"{order['order_code']} | {order['status']} | {rupees(order['amount'])}"
        ):
            col1, col2 = st.columns(2)

            with col1:
                st.write("**Document:**", order["original_filename"])
                st.write("**Printing:**", order["print_color"])
                st.write("**Sides:**", order["sides"])
                st.write("**Page Range:**", order["page_range"])

            with col2:
                st.write("**Pages:**", order["page_count"])
                st.write("**Copies:**", order["copies"])
                st.write("**Amount:**", rupees(order["amount"]))
                st.write("**Status:**", order["status"])

            st.write("**Placed on:**", order["created_at"])

            if order["instructions"]:
                st.write("**Instructions:**", order["instructions"])


def buy_product(user, product_id, product_name, quantity):
    """Atomically reduce stock and record the sale."""
    with db() as conn:
        cursor = conn.execute(
            "UPDATE products SET stock = stock - ? "
            "WHERE id=? AND active=1 AND stock >= ?",
            (quantity, product_id, quantity),
        )
        if cursor.rowcount == 0:
            return None

        price = conn.execute(
            "SELECT price FROM products WHERE id=?", (product_id,)
        ).fetchone()["price"]
        total = round(float(price) * quantity, 2)

        conn.execute("""
            INSERT INTO stationery_sales (
                student_id,student_name,product_id,product_name,
                quantity,unit_price,total,created_at
            ) VALUES (?,?,?,?,?,?,?,?)
        """, (user["id"], user["name"], product_id, product_name,
              quantity, float(price), total, current_time()))
    return total


def student_stationery_page(user):
    show_header()
    st.title("📚 Stationery Shop")

    with db() as conn:
        products = conn.execute(
            "SELECT * FROM products WHERE active=1 ORDER BY category,name"
        ).fetchall()

    if not products:
        st.info("No stationery products are currently available.")
        return

    for product in products:
        with st.container(border=True):
            left, middle, right = st.columns([3, 2, 2])

            with left:
                st.subheader(product["name"])
                st.caption(product["category"])

            with middle:
                st.write("**Price:**", rupees(product["price"]))
                st.write("Stock:", product["stock"])

            with right:
                if product["stock"] <= 0:
                    st.warning("Out of stock")
                else:
                    quantity = st.number_input(
                        "Quantity",
                        min_value=1,
                        max_value=int(product["stock"]),
                        value=1,
                        key=f"qty_{product['id']}",
                    )

                    if st.button("Buy", key=f"buy_{product['id']}"):
                        total = buy_product(
                            user, product["id"], product["name"], int(quantity)
                        )
                        if total is None:
                            flash("Product is no longer available.", "error")
                        else:
                            flash(
                                f"Purchase recorded: {product['name']} × {int(quantity)}. "
                                f"Total: {rupees(total)}. Please collect it from the shop."
                            )
                        st.rerun()


# =========================================================
# SHOPKEEPER PAGES
# =========================================================

def admin_dashboard():
    show_header()
    st.title("📊 Shopkeeper Dashboard")
    st.write("Overview of Smart Print shop activities.")

    with db() as conn:
        def count_status(status):
            return conn.execute(
                "SELECT COUNT(*) AS n FROM print_orders WHERE status=?", (status,)
            ).fetchone()["n"]

        total = conn.execute("SELECT COUNT(*) AS n FROM print_orders").fetchone()["n"]
        pending = count_status("Pending")
        processing = count_status("Processing")
        ready = count_status("Ready")
        completed = count_status("Completed")

        students = conn.execute(
            "SELECT COUNT(*) AS n FROM users WHERE role='student'"
        ).fetchone()["n"]

        print_revenue = conn.execute(
            "SELECT COALESCE(SUM(amount),0) AS total FROM print_orders "
            "WHERE status IN ('Ready','Completed')"
        ).fetchone()["total"]

        stationery_revenue = conn.execute(
            "SELECT COALESCE(SUM(total),0) AS total FROM stationery_sales"
        ).fetchone()["total"]

        recent = pd.read_sql_query("""
            SELECT order_code,student_name,original_filename,
                   print_color,amount,status,created_at
            FROM print_orders ORDER BY id DESC LIMIT 10
        """, conn)

    a, b, c = st.columns(3)
    a.metric("Total Orders", total)
    b.metric("Pending Orders", pending)
    c.metric("Processing", processing)

    d, e, f = st.columns(3)
    d.metric("Ready Orders", ready)
    e.metric("Completed Orders", completed)
    f.metric("Registered Students", students)

    st.metric("Recorded Revenue", rupees(float(print_revenue) + float(stationery_revenue)))
    st.caption(
        "Revenue includes print orders marked Ready or Completed and recorded "
        "stationery sales. It does not represent online payment transactions."
    )

    st.subheader("Recent Print Orders")

    if recent.empty:
        st.info("No orders available.")
    else:
        st.dataframe(recent, hide_index=True, **FULL)


def admin_orders_page():
    show_header()
    st.title("🧾 Manage Print Orders")

    with db() as conn:
        orders = conn.execute("SELECT * FROM print_orders ORDER BY id DESC").fetchall()

    if not orders:
        st.info("No print orders available.")
        return

    options = {o["order_code"]: o["id"] for o in orders}
    selected = st.selectbox("Select Print Order", list(options.keys()))
    order = next(o for o in orders if o["id"] == options[selected])

    st.subheader("Order Details")
    left, right = st.columns(2)

    with left:
        st.write("**Order ID:**", order["order_code"])
        st.write("**Student:**", order["student_name"])
        st.write("**Mobile:**", order["student_phone"])
        st.write("**Document:**", order["original_filename"])
        st.write("**Print Type:**", order["print_color"])

    with right:
        st.write("**Sides:**", order["sides"])
        st.write("**Page Range:**", order["page_range"])
        st.write("**Pages:**", order["page_count"])
        st.write("**Copies:**", order["copies"])
        st.write("**Amount:**", rupees(order["amount"]))
        st.write("**Status:**", order["status"])

    st.write("**Instructions:**", order["instructions"] or "No additional instructions.")

    if order["status"] == "Ready":
        wa_phone = "91" + order["student_phone"]
        wa_text = (
            f"Hello {order['student_name']}, your printout order "
            f"{order['order_code']} ({order['original_filename']}) is ready. "
            f"Amount: {rupees(order['amount'])}. Please collect it from Smart Print."
        )
        st.link_button(
            "💬 Notify student on WhatsApp",
            f"https://wa.me/{wa_phone}?text={quote(wa_text)}",
            **FULL,
        )

    file_path = UPLOAD_DIR / order["stored_filename"]

    if file_path.is_file():
        st.download_button(
            "⬇️ Download Student Document",
            data=file_path.read_bytes(),
            file_name=order["original_filename"],
            key=f"file_{order['id']}",
            **FULL,
        )
    else:
        st.error("Uploaded document not found in the uploads folder.")

    st.divider()
    st.subheader("Update Order")

    statuses = ["Pending", "Processing", "Ready", "Completed", "Cancelled"]

    with st.form(f"update_order_form_{order['id']}"):
        status = st.selectbox(
            "Order Status",
            statuses,
            index=statuses.index(order["status"]) if order["status"] in statuses else 0,
        )
        amount = st.number_input(
            "Final Printing Amount (₹)",
            min_value=0.0,
            value=float(order["amount"]),
            step=1.0,
        )
        save = st.form_submit_button("Save Order Update", type="primary", **FULL)

    if save:
        with db() as conn:
            conn.execute(
                "UPDATE print_orders SET status=?,amount=?,updated_at=? WHERE id=?",
                (status, float(amount), current_time(), order["id"]),
            )

        flash("Order updated successfully.")

        if (
            status == "Ready"
            and order["status"] != "Ready"
            and order["whatsapp_sent"] == 0
        ):
            sent, message = send_whatsapp(
                order["student_phone"], order["student_name"], order["order_code"]
            )
            if sent:
                with db() as conn:
                    conn.execute(
                        "UPDATE print_orders SET whatsapp_sent=1 WHERE id=?",
                        (order["id"],),
                    )
                flash("WhatsApp message accepted by Meta.")
            else:
                flash("Order saved. WhatsApp was not sent: " + message, "warning")

        st.rerun()


def admin_products_page():
    show_header()
    st.title("📚 Manage Stationery")

    st.subheader("Add New Product")

    with st.form("add_product_form", clear_on_submit=True):
        name = st.text_input("Product Name")
        category = st.text_input("Product Category")
        price = st.number_input("Price (₹)", min_value=0.0, value=10.0, step=1.0)
        stock = st.number_input("Available Stock", min_value=0, value=0, step=1)
        add = st.form_submit_button("Add Product", **FULL)

    if add:
        if not name.strip() or not category.strip():
            st.error("Enter product name and category.")
        else:
            with db() as conn:
                conn.execute(
                    "INSERT INTO products (name,category,price,stock,active) "
                    "VALUES (?,?,?,?,1)",
                    (name.strip(), category.strip(), float(price), int(stock)),
                )
            flash("Product added.")
            st.rerun()

    st.divider()
    st.subheader("Edit Products")

    with db() as conn:
        products = conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()

    if not products:
        st.info("No products have been added.")
        return

    product_options = {f"{p['name']} (ID {p['id']})": p["id"] for p in products}
    selected = st.selectbox("Choose Product", list(product_options.keys()))
    product_id = product_options[selected]
    product = next(p for p in products if p["id"] == product_id)

    with st.form(f"edit_product_form_{product_id}"):
        edit_name = st.text_input("Product Name", value=product["name"])
        edit_category = st.text_input("Category", value=product["category"])
        edit_price = st.number_input(
            "Price", min_value=0.0, value=float(product["price"]), step=1.0
        )
        edit_stock = st.number_input(
            "Stock", min_value=0, value=int(product["stock"]), step=1
        )
        active = st.checkbox("Visible to students", value=bool(product["active"]))
        update = st.form_submit_button("Save Changes", **FULL)

    if update:
        if not edit_name.strip() or not edit_category.strip():
            st.error("Name and category are required.")
        else:
            with db() as conn:
                conn.execute(
                    "UPDATE products SET name=?,category=?,price=?,stock=?,active=? "
                    "WHERE id=?",
                    (edit_name.strip(), edit_category.strip(), float(edit_price),
                     int(edit_stock), int(active), product_id),
                )
            flash("Product updated.")
            st.rerun()

    if st.button("Hide Selected Product"):
        with db() as conn:
            conn.execute("UPDATE products SET active=0 WHERE id=?", (product_id,))
        flash("Product hidden from the student shop.")
        st.rerun()

    st.divider()
    st.subheader("All Products")

    with db() as conn:
        data = pd.read_sql_query(
            "SELECT id,name,category,price,stock,active FROM products ORDER BY name",
            conn,
        )

    st.dataframe(data, hide_index=True, **FULL)


def admin_pricing_page():
    show_header()
    st.title("💰 Printing Price Settings")

    with st.form("price_settings"):
        bw = st.number_input(
            "Black & White Price per Page (₹)",
            min_value=0.0, value=float(get_setting("bw_price", "2")), step=0.5,
        )
        color = st.number_input(
            "Colour Price per Page (₹)",
            min_value=0.0, value=float(get_setting("color_price", "10")), step=0.5,
        )
        discount = st.number_input(
            "Double-sided Discount (%)",
            min_value=0.0, max_value=100.0,
            value=float(get_setting("double_discount", "0")), step=1.0,
        )
        save = st.form_submit_button("Save Printing Prices", **FULL)

    if save:
        set_setting("bw_price", bw)
        set_setting("color_price", color)
        set_setting("double_discount", discount)
        st.success("Printing prices saved.")

    st.info(
        "The estimated price is calculated as price per page × number of pages "
        "× copies. The double-sided discount is applied to the estimate."
    )


def admin_reports_page():
    show_header()
    st.title("📈 Sales & Reports")

    with db() as conn:
        print_data = pd.read_sql_query("""
            SELECT order_code,student_name,student_phone,original_filename,
                   print_color,sides,page_count,copies,amount,status,created_at
            FROM print_orders ORDER BY id DESC
        """, conn)

        sales_data = pd.read_sql_query("""
            SELECT student_name,product_name,quantity,unit_price,total,created_at
            FROM stationery_sales ORDER BY id DESC
        """, conn)

    st.subheader("Print Orders Report")

    if print_data.empty:
        st.info("No print order records.")
    else:
        st.dataframe(print_data, hide_index=True, **FULL)
        st.download_button(
            "⬇️ Download Print Orders CSV",
            data=print_data.to_csv(index=False).encode("utf-8"),
            file_name="smart_print_orders.csv",
            mime="text/csv",
        )

    st.divider()
    st.subheader("Stationery Sales Report")

    if sales_data.empty:
        st.info("No stationery sales records.")
    else:
        st.dataframe(sales_data, hide_index=True, **FULL)
        st.download_button(
            "⬇️ Download Stationery Sales CSV",
            data=sales_data.to_csv(index=False).encode("utf-8"),
            file_name="smart_print_stationery_sales.csv",
            mime="text/csv",
        )


def account_settings_page(user):
    show_header()
    st.title("⚙️ Account Settings")
    st.write("Change your account password.")

    with st.form("password_change_form"):
        old_password = st.text_input("Current Password", type="password")
        new_password = st.text_input("New Password", type="password")
        confirm_password = st.text_input("Confirm New Password", type="password")
        save = st.form_submit_button("Change Password", **FULL)

    if save:
        if new_password != confirm_password:
            st.error("New passwords do not match.")
        else:
            success, message = change_user_password(
                user["id"], old_password, new_password
            )
            (st.success if success else st.error)(message)


# =========================================================
# MAIN
# =========================================================

def main():
    initialize_database()

    if "user" not in st.session_state:
        st.session_state.user = None

    if st.session_state.user is None:
        authentication_page()
        return

    user = st.session_state.user

    st.sidebar.markdown("## 🖨️ SMART PRINT")
    st.sidebar.caption("Smart Stationery Management System")
    st.sidebar.divider()
    st.sidebar.write(f"Welcome, **{user['name']}**")
    st.sidebar.caption("Account: " + user["role"].title())

    if user["role"] == "student":
        page = st.sidebar.radio(
            "Student Menu",
            ["Home", "Upload & Print", "My Print Orders",
             "Stationery Shop", "Account Settings"],
        )

        if page == "Home":
            student_home(user)
        elif page == "Upload & Print":
            student_print_page(user)
        elif page == "My Print Orders":
            student_orders_page(user)
        elif page == "Stationery Shop":
            student_stationery_page(user)
        else:
            account_settings_page(user)

    elif user["role"] == "shopkeeper":
        page = st.sidebar.radio(
            "Shopkeeper Menu",
            ["Dashboard", "Manage Print Orders", "Manage Stationery",
             "Printing Prices", "Sales & Reports", "Account Settings"],
        )

        if page == "Dashboard":
            admin_dashboard()
        elif page == "Manage Print Orders":
            admin_orders_page()
        elif page == "Manage Stationery":
            admin_products_page()
        elif page == "Printing Prices":
            admin_pricing_page()
        elif page == "Sales & Reports":
            admin_reports_page()
        else:
            account_settings_page(user)

    else:
        st.error("Invalid account role.")
        st.session_state.user = None
        st.rerun()

    st.sidebar.divider()

    if st.sidebar.button("Logout", **FULL):
        st.session_state.user = None
        st.rerun()

    show_footer()


main()