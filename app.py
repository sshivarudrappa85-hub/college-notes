
import os
import sqlite3
import psycopg
from psycopg.rows import dict_row
import uuid
import requests
from io import BytesIO
from urllib.parse import quote
from pathlib import Path
from dotenv import load_dotenv

from flask import (
    Flask, render_template, request, redirect,
    url_for, flash, send_from_directory, send_file, abort
)

from flask_login import (
    LoginManager, UserMixin, login_user,
    login_required, logout_user, current_user
)

from flask_wtf.csrf import CSRFProtect

from werkzeug.security import (
    generate_password_hash, check_password_hash
)

from werkzeug.utils import secure_filename

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, PageBreak
)
from xml.sax.saxutils import escape



# Project folders
BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
UPLOAD_DIR = BASE_DIR / "uploads"

INSTANCE_DIR.mkdir(exist_ok=True)
UPLOAD_DIR.mkdir(exist_ok=True)


# Flask configuration
load_dotenv()
app = Flask(__name__)

app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY")

if not app.config["SECRET_KEY"]:
    raise RuntimeError("SECRET_KEY environment variable is required")

app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
# Supabase Storage configuration
SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY", "")
SUPABASE_BUCKET = "college-notes-files"


# Security
csrf = CSRFProtect(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"

DATABASE = INSTANCE_DIR / "college_notes.db"
DATABASE_URL = os.environ.get("DATABASE_URL")

# Database connection wrapper
class DatabaseConnection:
    def __init__(self, connection, is_postgres=False):
        self.connection = connection
        self.is_postgres = is_postgres

    def execute(self, query, params=()):
        if self.is_postgres:
            query = query.replace("?", "%s")
        return self.connection.execute(query, params)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_type:
            self.connection.rollback()
        else:
            self.connection.commit()
        self.connection.close()

# Supabase Storage helper functions
def supabase_headers():
    if not SUPABASE_URL or not SUPABASE_SECRET_KEY:
        raise RuntimeError("Supabase configuration is missing")

    return {
        "apikey": SUPABASE_SECRET_KEY,
        "Authorization": f"Bearer {SUPABASE_SECRET_KEY}"
    }


def upload_to_supabase(file_data, storage_path):
    url = (
        f"{SUPABASE_URL}/storage/v1/object/"
        f"{SUPABASE_BUCKET}/{quote(storage_path, safe='/')}"
    )

    headers = supabase_headers()
    headers["Content-Type"] = "application/pdf"
    headers["x-upsert"] = "false"

    response = requests.post(
        url,
        headers=headers,
        data=file_data,
        timeout=30
    )

    response.raise_for_status()
    return storage_path


def download_from_supabase(storage_path):
    url = (
        f"{SUPABASE_URL}/storage/v1/object/"
        f"{SUPABASE_BUCKET}/{quote(storage_path, safe='/')}"
    )

    response = requests.get(
        url,
        headers=supabase_headers(),
        timeout=30
    )

    response.raise_for_status()
    return response.content


def delete_from_supabase(storage_path):
    url = (
        f"{SUPABASE_URL}/storage/v1/object/"
        f"{SUPABASE_BUCKET}/{quote(storage_path, safe='/')}"
    )

    response = requests.delete(
        url,
        headers=supabase_headers(),
        timeout=30
    )

    response.raise_for_status()


# Database connection
def get_db():
    if DATABASE_URL:
        db = psycopg.connect(
            DATABASE_URL,
            row_factory=dict_row
        )
        return DatabaseConnection(db, is_postgres=True)

    db = sqlite3.connect(DATABASE)
    db.row_factory = sqlite3.Row
    return DatabaseConnection(db)


# Create database tables
def init_db():
    if DATABASE_URL:
        with get_db() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    email TEXT NOT NULL UNIQUE,
                    password TEXT NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS notes (
                    id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS chat_history (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    question TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)
    else:
        with get_db() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    email TEXT NOT NULL UNIQUE,
                    password TEXT NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS chat_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    question TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)

# User model
class User(UserMixin):

    def __init__(self, user_id, username, email):
        self.id = user_id
        self.username = username
        self.email = email


# Load logged-in user
@login_manager.user_loader
def load_user(user_id):

    with get_db() as db:
        user = db.execute(
            "SELECT * FROM users WHERE id = ?",
            (int(user_id),)
        ).fetchone()

    if user:
        return User(
            user["id"],
            user["username"],
            user["email"]
        )

    return None


# Homepage
@app.route("/")
def index():

    search = request.args.get("q", "").strip()

    with get_db() as db:
        notes = db.execute("""
            SELECT notes.*, users.username
            FROM notes
            JOIN users ON notes.user_id = users.id
            WHERE notes.title LIKE ?
            OR notes.subject LIKE ?
            ORDER BY notes.id DESC
        """, (
            f"%{search}%",
            f"%{search}%"
        )).fetchall()

    return render_template(
        "index.html",
        notes=notes,
        search=search
    )


# Registration
@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "POST":

        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not username or not email or len(password) < 8:
            flash(
                "Enter all details. Password must be at least 8 characters."
            )
            return redirect(url_for("register"))

        try:
            with get_db() as db:
                db.execute("""
                    INSERT INTO users
                    (username, email, password)
                    VALUES (?, ?, ?)
                """, (
                    username,
                    email,
                    generate_password_hash(password)
                ))

            flash("Registration successful. Please login.")
            return redirect(url_for("login"))

        except (sqlite3.IntegrityError, psycopg.errors.UniqueViolation):
            flash("Username or email already exists.")

    return render_template("register.html")


# Login
@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        with get_db() as db:
            user = db.execute(
                "SELECT * FROM users WHERE email = ?",
                (email,)
            ).fetchone()

        if user and check_password_hash(user["password"], password):

            login_user(
                User(
                    user["id"],
                    user["username"],
                    user["email"]
                )
            )

            return redirect(url_for("index"))

        flash("Invalid email or password.")

    return render_template("login.html")


# Upload notes
@app.route("/upload", methods=["GET", "POST"])
@login_required
def upload():

    if request.method == "POST":

        title = request.form.get("title", "").strip()
        subject = request.form.get("subject", "").strip()
        file = request.files.get("file")

        if not title or not subject or not file or not file.filename:
            flash("Please fill all fields and select a PDF.")
            return redirect(url_for("upload"))

        if not file.filename.lower().endswith(".pdf"):
            flash("Only PDF files are allowed.")
            return redirect(url_for("upload"))

        safe_name = secure_filename(file.filename)

        if not safe_name:
            flash("Invalid filename.")
            return redirect(url_for("upload"))

        file_data = file.read()

        if not file_data.startswith(b"%PDF-"):
            flash("Invalid PDF file.")
            return redirect(url_for("upload"))

        stored_name = f"{current_user.id}/{uuid.uuid4().hex}_{safe_name}"

        try:
            upload_to_supabase(file_data, stored_name)

            with get_db() as db:
                db.execute("""
                    INSERT INTO notes
                    (title, subject, filename, user_id)
                    VALUES (?, ?, ?, ?)
                """, (
                    title,
                    subject,
                    stored_name,
                    current_user.id
                ))

        except requests.RequestException:
            app.logger.exception("Supabase upload failed")
            flash("File upload failed. Please try again.")
            return redirect(url_for("upload"))

        flash("Notes uploaded successfully!")
        return redirect(url_for("index"))

    return render_template("upload.html")
# Download notes
@app.route("/download/<int:note_id>")
@login_required
def download(note_id):

    with get_db() as db:
        note = db.execute(
            "SELECT * FROM notes WHERE id = ?",
            (note_id,)
        ).fetchone()

    if not note:
        abort(404)
    if "/" not in note["filename"]:
        return send_from_directory(
            UPLOAD_DIR,
            note["filename"],
            as_attachment=True
        )

    try:
        file_data = download_from_supabase(note["filename"])

        return send_file(
            BytesIO(file_data),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=Path(note["filename"]).name
        )

    except requests.RequestException:
        app.logger.exception("Supabase download failed")
        abort(502)

# My uploads
@app.route("/my-uploads")
@login_required
def my_uploads():

    with get_db() as db:
        notes = db.execute("""
            SELECT * FROM notes
            WHERE user_id = ?
            ORDER BY id DESC
        """, (current_user.id,)).fetchall()

    return render_template(
        "my_uploads.html",
        notes=notes
    )


# Delete notes
@app.route("/delete/<int:note_id>", methods=["POST"])
@login_required
def delete_note(note_id):

    with get_db() as db:
        note = db.execute("""
            SELECT * FROM notes
            WHERE id = ? AND user_id = ?
        """, (
            note_id,
            current_user.id
        )).fetchone()

    if not note:
        abort(404)

    filename = note["filename"]

    try:
        if "/" in filename:
            delete_from_supabase(filename)
        else:
            file_path = UPLOAD_DIR / filename
            if file_path.is_file():
                file_path.unlink()

        with get_db() as db:
            db.execute(
                "DELETE FROM notes WHERE id = ? AND user_id = ?",
                (note_id, current_user.id)
            )

    except requests.RequestException:
        app.logger.exception("Supabase delete failed")
        flash("File deletion failed. Please try again.")
        return redirect(url_for("my_uploads"))

    flash("Note deleted successfully.")
    return redirect(url_for("my_uploads"))


# AI Assistant - Ollama Local AI
@app.route("/ai-chat", methods=["GET", "POST"])
@login_required
def ai_chat():

    answer = None

    if request.method == "POST":

        question = request.form.get("question", "").strip()

        if not question:
            flash("Please enter a question.")

        elif len(question) > 2000:
            flash("Question is too long. Maximum 2000 characters.")

        else:
            try:
                response = None
                api_key = os.environ.get("GEMINI_API_KEY")

                if not api_key:
                    raise requests.RequestException(
                        "Gemini API key is missing."
                    )

                response = requests.post(
                    "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
                    headers={
                        "x-goog-api-key": api_key,
                        "Content-Type": "application/json"
                    },
                    json={
                        "contents": [{
                            "parts": [{
                                "text": (
                                    "Answer in clear, simple English.\n\n"
                                    + question
                                )
                            }]
                        }]
                    },
                    timeout=60
                )

                response.raise_for_status()

                answer = response.json()["candidates"][0]["content"]["parts"][0]["text"]

                # Save chat history for the logged-in user
                with get_db() as db:
                    db.execute(
                        """
                        INSERT INTO chat_history (user_id, question, answer)
                        VALUES (?, ?, ?)
                        """,
                        (current_user.id, question, answer)
                    )

            except requests.RequestException as e:
                print("Gemini API Error:", str(e))

                if response is not None:
                    print("Gemini Response:", response.status_code, response.text[:1000])

                flash("Gemini service is unavailable. Check Render logs.")

            except ValueError:
                flash("Invalid response received from AI service.")

    # Load the latest 50 chats for the logged-in user
    with get_db() as db:
        chat_history = db.execute(
            """
            SELECT id, question, answer, created_at
            FROM chat_history
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT 50
            """,
            (current_user.id,)
        ).fetchall()

    chat_history = list(reversed(chat_history))

    return render_template(
        "ai_chat.html",
        answer=answer,
        chat_history=chat_history
    )


# Delete one chat history entry
@app.route("/delete-chat/<int:chat_id>", methods=["POST"])
@login_required
def delete_chat(chat_id):

    with get_db() as db:
        db.execute(
            """
            DELETE FROM chat_history
            WHERE id = ? AND user_id = ?
            """,
            (chat_id, current_user.id)
        )

    flash("Chat deleted successfully.")
    return redirect(url_for("ai_chat"))


# Clear all chat history for the logged-in user
@app.route("/clear-chat-history", methods=["POST"])
@login_required
def clear_chat_history():

    with get_db() as db:
        db.execute(
            "DELETE FROM chat_history WHERE user_id = ?",
            (current_user.id,)
        )

    flash("All chat history cleared successfully.")
    return redirect(url_for("ai_chat"))


# AI Notes Generator
@app.route("/ai-notes", methods=["GET", "POST"])
@login_required
def ai_notes():

    notes = None

    if request.method == "POST":

        topic = request.form.get("topic", "").strip()

        if not topic:
            flash("Please enter a topic.")

        elif len(topic) > 500:
            flash("Topic is too long. Maximum 500 characters.")

        else:
            try:
                api_key = os.environ.get("GEMINI_API_KEY")

                if not api_key:
                    raise requests.RequestException(
                        "Gemini API key is missing."
                    )

                prompt = f"""
You are an expert BCA college teacher.

Create detailed, exam-oriented study notes on:
{topic}

Requirements:
1. Explain in both Kannada and English.
2. Start with a clear definition.
3. Explain concepts step by step.
4. Include important points and examples.
5. Include diagrams using simple text/ASCII where useful.
6. Include advantages and disadvantages where relevant.
7. Include practical applications.
8. Add important 2-mark, 5-mark and 10-mark exam questions.
9. Keep the explanation accurate and beginner-friendly.
10. Organize notes using clear headings.
"""

                response = requests.post(
                    "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
                    headers={
                        "x-goog-api-key": api_key,
                        "Content-Type": "application/json"
                    },
                    json={
                        "contents": [{
                            "parts": [{"text": prompt}]
                        }]
                    },
                    timeout=90
                )

                response.raise_for_status()

                data = response.json()
                notes = data["candidates"][0]["content"]["parts"][0]["text"]

            except requests.RequestException:
                app.logger.exception("AI Notes API request failed")
                flash("AI service is unavailable. Check Render logs.")

            except (ValueError, KeyError, IndexError, TypeError):
                app.logger.exception("Invalid AI Notes response")
                flash("AI returned an invalid response. Please try again.")

    return render_template(
        "ai_notes.html",
        notes=notes
    )


# Download AI Notes as PDF
@app.route("/download-notes-pdf", methods=["POST"])
@login_required
def download_notes_pdf():

    topic = request.form.get("topic", "").strip()
    notes = request.form.get("notes", "").strip()

    if not topic or not notes:
        flash("Notes or topic is missing.")
        return redirect(url_for("ai_notes"))

    if len(topic) > 500 or len(notes) > 100000:
        flash("PDF content is too large.")
        return redirect(url_for("ai_notes"))

    try:
        font_dir = BASE_DIR / "static" / "fonts"

        english_font_path = font_dir / "NotoSans-Regular.ttf"
        kannada_font_path = font_dir / "NotoSansKannada-Regular.ttf"

        if not english_font_path.is_file():
            raise FileNotFoundError("English font file is missing.")

        if not kannada_font_path.is_file():
            raise FileNotFoundError("Kannada font file is missing.")

        registered_fonts = pdfmetrics.getRegisteredFontNames()

        if "EnglishNotes" not in registered_fonts:
            pdfmetrics.registerFont(
                TTFont("EnglishNotes", str(english_font_path))
            )

        if "KannadaNotes" not in registered_fonts:
            pdfmetrics.registerFont(
                TTFont("KannadaNotes", str(kannada_font_path))
            )

        def mixed_font_markup(value):
            parts = []
            current_font = None
            current_text = []

            for character in value:
                font = (
                    "KannadaNotes"
                    if "\u0C80" <= character <= "\u0CFF"
                    else "EnglishNotes"
                )

                if current_font is not None and font != current_font:
                    parts.append(
                        f'<font name="{current_font}">'
                        f'{escape("".join(current_text))}</font>'
                    )
                    current_text = []

                current_font = font
                current_text.append(character)

            if current_text:
                parts.append(
                    f'<font name="{current_font}">'
                    f'{escape("".join(current_text))}</font>'
                )

            return "".join(parts)

        buffer = BytesIO()

        pdf = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            rightMargin=18 * mm,
            leftMargin=18 * mm,
            topMargin=20 * mm,
            bottomMargin=20 * mm
        )

        title_style = ParagraphStyle(
            "NotesTitle",
            fontName="EnglishNotes",
            fontSize=18,
            leading=24,
            alignment=TA_CENTER,
            spaceAfter=12
        )

        body_style = ParagraphStyle(
            "NotesBody",
            fontName="EnglishNotes",
            fontSize=10,
            leading=16,
            spaceAfter=4,
            wordWrap="CJK"
        )

        story = [
            Paragraph("College Notes - AI Study Notes", title_style),
            Paragraph(mixed_font_markup(topic), body_style),
            Spacer(1, 10)
        ]

        for line in notes.splitlines():
            if line.strip():
                story.append(
                    Paragraph(mixed_font_markup(line), body_style)
                )
            else:
                story.append(Spacer(1, 5))

        pdf.build(story)

        buffer.seek(0)

        filename = secure_filename(topic) or "study-notes"

        return send_file(
            buffer,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"{filename}.pdf"
        )

    except Exception:
        app.logger.exception("AI Notes PDF generation failed")
        flash("PDF generation failed. Please try again.")
        return redirect(url_for("ai_notes"))


# Logout
@app.route("/logout")
@login_required
def logout():

    logout_user()

    return redirect(url_for("index"))


# File too large error
@app.errorhandler(413)
def file_too_large(error):

    flash("File is too large. Maximum size is 10 MB.")

    return redirect(url_for("upload"))


# Initialize database
init_db()


# Run application
if __name__ == "__main__":
    app.run(debug=False)

