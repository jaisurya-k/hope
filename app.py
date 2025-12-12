from flask import Flask, render_template, request, redirect, url_for, jsonify, session, send_from_directory
from werkzeug.security import generate_password_hash, check_password_hash
import psycopg2
import google.generativeai as genai
import time
import re
import threading
import smtplib
import random
import string
import json
import os
import logging
from email.message import EmailMessage
from datetime import datetime, timedelta
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')

# Configure Gemini API
GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY')
if GEMINI_API_KEY:
    genai.configure(api_key=GEMINI_API_KEY)
    model = genai.GenerativeModel('gemini-2.5-flash')
    study_model = genai.GenerativeModel('gemini-2.5-flash')
    logger.info("✓ Gemini AI configured successfully")
else:
    model = None
    study_model = None
    logger.warning("⚠️ GEMINI_API_KEY not found - AI features will be limited")

# Database Configuration
DATABASE_URL = os.environ.get('DATABASE_URL')
if DATABASE_URL:
    if DATABASE_URL.startswith("postgres://"):
        DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
    logger.info("✓ Using PostgreSQL database from DATABASE_URL")
else:
    DATABASE_URL = "postgresql://postgres:@jk3@localhost:5432/project"
    logger.info("⚠️ Using local database configuration")

# Email Configuration
SENDER_EMAIL = os.environ.get('MAIL_DEFAULT_SENDER', '')
SENDER_PASSWORD = os.environ.get('MAIL_PASSWORD', '')
SENDER_NAME = os.environ.get('MAIL_DEFAULT_SENDER_NAME', 'AI Work Sync')


# Database Functions
def get_db_connection():
    """Get database connection"""
    try:
        conn = psycopg2.connect(DATABASE_URL, sslmode='require')
        return conn
    except:
        try:
            conn = psycopg2.connect(DATABASE_URL)
            return conn
        except Exception as e:
            logger.error(f"Database connection error: {e}")
            raise


def create_tables():
    """Create necessary tables"""
    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        # Create users table
        cur.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                username VARCHAR(100) NOT NULL,
                email VARCHAR(100) UNIQUE NOT NULL,
                password VARCHAR(100) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_login TIMESTAMP,
                is_active BOOLEAN DEFAULT TRUE
            )
        ''')

        # Create task_details table
        cur.execute('''
            CREATE TABLE IF NOT EXISTS task_details (
                id SERIAL PRIMARY KEY,
                user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                task TEXT NOT NULL,
                description TEXT,
                due_date TEXT NOT NULL,
                remind_time TEXT NOT NULL,
                email TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                status VARCHAR(20) DEFAULT 'pending',
                category VARCHAR(50),
                priority INTEGER DEFAULT 2,
                is_archived BOOLEAN DEFAULT FALSE
            )
        ''')

        conn.commit()
        logger.info("✓ Tables created/verified successfully")

    except Exception as e:
        logger.error(f"Error creating tables: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            cur.close()
            conn.close()


# Simple error handler that doesn't require error.html
@app.errorhandler(404)
def not_found_error(error):
    return """
    <!DOCTYPE html>
    <html>
    <head>
        <title>404 - Page Not Found</title>
        <style>
            body { font-family: Arial, sans-serif; text-align: center; padding: 50px; }
            h1 { color: #ff6b6b; }
            a { color: #4a6fa5; text-decoration: none; }
        </style>
    </head>
    <body>
        <h1>404 - Page Not Found</h1>
        <p>The page you're looking for doesn't exist.</p>
        <p><a href="/">Go to Homepage</a></p>
    </body>
    </html>
    """, 404


@app.errorhandler(500)
def internal_error(error):
    return """
    <!DOCTYPE html>
    <html>
    <head>
        <title>500 - Internal Server Error</title>
        <style>
            body { font-family: Arial, sans-serif; text-align: center; padding: 50px; }
            h1 { color: #ff6b6b; }
            a { color: #4a6fa5; text-decoration: none; }
        </style>
    </head>
    <body>
        <h1>500 - Internal Server Error</h1>
        <p>Something went wrong on our server.</p>
        <p><a href="/">Go to Homepage</a></p>
    </body>
    </html>
    """, 500


# Add favicon route to avoid 404 errors
@app.route('/favicon.ico')
def favicon():
    return '', 204  # No Content


# Utility Functions
def extract_line_count(user_input):
    match = re.search(r"(\d+)\s*lines?", user_input, re.IGNORECASE)
    return int(match.group(1)) if match else 5


def analyze_description(description):
    """Analyze task description"""
    description = description.lower()
    category = "general"
    priority = 2

    work_keywords = {'work', 'meeting', 'project', 'deadline', 'client', 'business', 'office'}
    personal_keywords = {'personal', 'family', 'vacation', 'home', 'friend', 'social'}
    health_keywords = {'health', 'doctor', 'exercise', 'medical', 'appointment', 'hospital', 'fitness'}
    urgent_keywords = {'urgent', 'asap', 'important', 'critical', 'emergency', 'immediate'}

    for word in description.split():
        if any(keyword in word for keyword in work_keywords):
            category = "work"
        elif any(keyword in word for keyword in personal_keywords):
            category = "personal"
        elif any(keyword in word for keyword in health_keywords):
            category = "health"
        if any(keyword in word for keyword in urgent_keywords):
            priority = 1

    date_rules = {'work': 2, 'health': 1, 'personal': 3, 'general': 4}
    suggested_date = datetime.now() + timedelta(days=date_rules[category])

    recommendations = {
        'work': [
            "Schedule focused work sessions",
            "Break into subtasks with deadlines",
            "Set clear objectives"
        ],
        'health': [
            "Set multiple reminders",
            "Track progress daily",
            "Consult professionals if needed"
        ],
        'personal': [
            "Allocate specific time slots",
            "Balance with commitments",
            "Set realistic expectations"
        ],
        'general': [
            "Review task details regularly",
            "Set intermediate checkpoints"
        ]
    }.get(category, [])

    if priority == 1:
        recommendations.insert(0, "⚠️ HIGH PRIORITY: Handle this first")

    return {
        'category': category,
        'suggested_date': suggested_date.strftime("%Y-%m-%d"),
        'priority': priority,
        'priority_text': 'High' if priority == 1 else 'Medium' if priority == 2 else 'Low',
        'recommendations': recommendations
    }


def send_email(receiver, task):
    """Send email reminder"""
    if not SENDER_EMAIL or not SENDER_PASSWORD:
        logger.warning("Email credentials not configured")
        return False

    msg = EmailMessage()
    msg['Subject'] = f'📅 Task Reminder: {task}'
    msg['From'] = f'{SENDER_NAME} <{SENDER_EMAIL}>'
    msg['To'] = receiver
    msg.set_content(f'''
    🔔 Task Reminder

    Task: {task}
    Time: {datetime.now().strftime("%Y-%m-%d %I:%M %p")}

    This is an automated reminder.

    Best regards,
    AI Work Sync Team
    ''')

    try:
        with smtplib.SMTP_SSL('smtp.gmail.com', 465) as smtp:
            smtp.login(SENDER_EMAIL, SENDER_PASSWORD)
            smtp.send_message(msg)
            logger.info(f"✓ Email sent to {receiver}")
            return True
    except Exception as e:
        logger.error(f"✗ Email failed: {str(e)}")
        return False


def check_reminders():
    """Background thread to check reminders"""
    logger.info("✓ Reminder checker started")
    while True:
        try:
            now = datetime.now().strftime("%Y-%m-%d %I:%M %p")
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute("""
                SELECT * FROM task_details 
                WHERE remind_time = %s 
                AND status != 'reminded' 
                AND is_archived = FALSE
            """, (now,))
            tasks = cur.fetchall()

            for task in tasks:
                task_id, user_id, task_name, description, due_date, remind_time, email, created_at, status, category, priority, is_archived = task
                email_sent = send_email(email, task_name)
                if email_sent:
                    cur.execute("UPDATE task_details SET status = 'reminded' WHERE id = %s", (task_id,))
                    conn.commit()
                    logger.info(f"✓ Task {task_id} marked as reminded")

            conn.close()
        except Exception as e:
            logger.error(f"✗ Reminder check error: {str(e)}")
        time.sleep(60)


def generate_meeting_id(length=8):
    """Generate random meeting ID"""
    characters = string.ascii_letters + string.digits
    return ''.join(random.choices(characters, k=length))


def generate_study_content(topic):
    """Generate study content using AI"""
    if not study_model:
        return json.dumps({
            "introduction": {
                "overview": f"Learn about {topic} with this study plan.",
                "key_points": ["Start with basics", "Practice regularly", "Apply knowledge"]
            },
            "plan": {
                "timeline": "2-4 weeks",
                "steps": [
                    {
                        "title": "Introduction to Concepts",
                        "description": "Understand fundamental concepts.",
                        "duration": "3-5 hours",
                        "resources": ["Online tutorials", "Documentation"],
                        "tip": "Take notes as you learn"
                    }
                ]
            }
        })

    prompt = f"""For the topic "{topic}", generate a study plan in JSON format."""

    try:
        response = study_model.generate_content(prompt)
        return json.dumps({
            "introduction": {
                "overview": f"Learn about {topic} with this study plan.",
                "key_points": ["Start with basics", "Practice regularly", "Apply knowledge"]
            },
            "plan": {
                "timeline": "2-4 weeks",
                "steps": [
                    {
                        "title": "Introduction to Concepts",
                        "description": "Understand fundamental concepts.",
                        "duration": "3-5 hours",
                        "resources": ["Online tutorials", "Documentation"],
                        "tip": "Take notes as you learn"
                    }
                ]
            }
        })
    except:
        return json.dumps({
            "introduction": {
                "overview": f"Explore {topic} through this learning path.",
                "key_points": ["Build foundational knowledge", "Practice with examples"]
            },
            "plan": {
                "timeline": "3-4 weeks",
                "steps": [
                    {
                        "title": "Foundation Building",
                        "description": "Learn core concepts",
                        "duration": "5-7 hours",
                        "resources": ["Documentation", "Tutorials"],
                        "tip": "Create flashcards"
                    }
                ]
            }
        })


def ask_gemini(query, num_lines=5):
    """Ask Gemini AI"""
    if not model:
        return "AI features currently unavailable."

    system_prompt = "You are an expert productivity assistant. Provide concise, actionable advice."

    try:
        response = model.generate_content([system_prompt, query]).text
        cleaned_response = response.replace("**", "").strip()
        sentences = cleaned_response.split('. ')
        limited_response = '. '.join(sentences[:num_lines]).strip()

        if not limited_response.endswith('.'):
            limited_response += '.'

        return limited_response
    except:
        return "I'm having trouble generating a response."


# Routes
@app.route("/")
def home():
    return render_template("ho.html")


@app.route('/study')
def study_home():
    return render_template('sm.html')


@app.route('/promo')
def promo_page():
    return render_template('promo.html')


@app.route('/music')
def music_page():
    return render_template('a.html')


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "").strip()

        if not email or not password:
            return render_template("lo.html", message="Please fill all fields!")

        conn = None
        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute("SELECT id, password, username FROM users WHERE email = %s", (email,))
            user = cur.fetchone()

            if user and check_password_hash(user[1], password):
                session['user_id'] = user[0]
                session['username'] = user[2]
                cur.execute("UPDATE users SET last_login = CURRENT_TIMESTAMP WHERE id = %s", (user[0],))
                conn.commit()
                return redirect(url_for("dashboard"))

            return render_template("lo.html", message="Invalid email or password!")
        except Exception as e:
            logger.error(f"Login error: {str(e)}")
            return render_template("lo.html", message="An error occurred.")
        finally:
            if conn:
                cur.close()
                conn.close()

    return render_template("lo.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "").strip()

        if not username or not email or not password:
            return render_template("re.html", message="Please fill all fields!")

        if len(password) < 6:
            return render_template("re.html", message="Password must be at least 6 characters!")

        hashed_password = generate_password_hash(password)
        conn = None

        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO users (username, email, password) VALUES (%s, %s, %s) RETURNING id",
                (username, email, hashed_password))
            user_id = cur.fetchone()[0]
            conn.commit()

            session['user_id'] = user_id
            session['username'] = username
            return redirect(url_for("dashboard"))

        except psycopg2.IntegrityError:
            return render_template("re.html", message="Email already exists!")
        except Exception as e:
            logger.error(f"Registration error: {str(e)}")
            return render_template("re.html", message="An error occurred.")
        finally:
            if conn:
                cur.close()
                conn.close()

    return render_template("re.html")


@app.route("/dashboard")
def dashboard():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        cur.execute("SELECT username, email, created_at FROM users WHERE id = %s", (session['user_id'],))
        user = cur.fetchone()

        if not user:
            session.clear()
            return redirect(url_for('login'))

        username, email, created_at = user

        cur.execute("""
            SELECT COUNT(*) as total_tasks,
                   SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) as pending_tasks
            FROM task_details WHERE user_id = %s AND is_archived = FALSE
        """, (session['user_id'],))
        stats = cur.fetchone()

        cur.execute("""
            SELECT task, due_date, status, priority
            FROM task_details WHERE user_id = %s AND is_archived = FALSE AND due_date >= %s
            ORDER BY due_date ASC LIMIT 5
        """, (session['user_id'], datetime.now().strftime("%Y-%m-%d")))
        upcoming_tasks = cur.fetchall()

        task_count = stats[0] if stats else 0
        pending_count = stats[1] if stats else 0

        return render_template(
            "dash.html",
            username=username,
            email=email,
            task_count=task_count,
            pending_count=pending_count,
            upcoming_tasks=upcoming_tasks,
            created_at=created_at
        )
    except Exception as e:
        logger.error(f"Dashboard error: {str(e)}")
        return render_template("dash.html",
                               username=session.get('username', 'User'),
                               task_count=0,
                               pending_count=0,
                               upcoming_tasks=[])
    finally:
        if conn:
            cur.close()
            conn.close()


@app.route("/chat")
def chat():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    return render_template("i.html")


@app.route("/ask", methods=["POST"])
def ask():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    user_input = request.json.get("message", "").strip()
    if not user_input:
        return jsonify({"response": "Please enter a message!"})

    try:
        num_lines = extract_line_count(user_input)
        gemini_response = ask_gemini(user_input, num_lines)
        return jsonify({"response": gemini_response})
    except Exception as e:
        logger.error(f"Chat error: {str(e)}")
        return jsonify({"error": "An error occurred."}), 500


@app.route('/time')
def time_management():
    return send_from_directory('templates', 'time.html')


@app.route('/analyze', methods=['POST'])
def analyze_task():
    try:
        data = request.get_json()
        description = data.get('description', '')
        analysis = analyze_description(description)
        return jsonify(analysis)
    except:
        return jsonify({'error': 'Failed to analyze task'}), 500


@app.route('/add', methods=['POST'])
def add_task():
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401

    try:
        data = request.form
        user_id = session['user_id']

        required_fields = ['task', 'due_date', 'reminder_date', 'reminder_time', 'email']
        for field in required_fields:
            if not data.get(field):
                return jsonify({'error': f'Missing field: {field}'}), 400

        remind_datetime = datetime.strptime(
            f"{data['reminder_date']} {data['reminder_time']}",
            "%Y-%m-%d %H:%M"
        ).strftime("%Y-%m-%d %I:%M %p")

        description = data.get('description', '')
        analysis = analyze_description(description)

        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('''
            INSERT INTO task_details 
            (user_id, task, description, due_date, remind_time, email, category, priority)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
        ''', (
            user_id,
            data['task'],
            description,
            data['due_date'],
            remind_datetime,
            data['email'],
            analysis['category'],
            analysis['priority']
        ))

        task_id = cur.fetchone()[0]
        conn.commit()

        return jsonify({
            'status': 'success',
            'task_id': task_id,
            'analysis': analysis
        })
    except ValueError:
        return jsonify({'error': 'Invalid date format.'}), 400
    except Exception as e:
        logger.error(f"Add task error: {str(e)}")
        return jsonify({'error': 'Failed to add task'}), 500
    finally:
        if 'conn' in locals():
            conn.close()


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for('home'))


@app.route("/delete_task", methods=["POST"])
def delete_task():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    task_id = request.form.get('task_id')
    if not task_id:
        return redirect(url_for('view_tasks'))

    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('UPDATE task_details SET is_archived = TRUE WHERE id = %s AND user_id = %s',
                    (task_id, session['user_id']))
        conn.commit()
    except Exception as e:
        logger.error(f"Delete task error: {str(e)}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            cur.close()
            conn.close()

    return redirect(url_for('view_tasks'))


@app.route("/view_tasks")
def view_tasks():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        cur.execute('''
            SELECT id, task, description, 
                   TO_CHAR(TO_DATE(due_date, 'YYYY-MM-DD'), 'DD Mon YYYY') as formatted_date,
                   TO_CHAR(TO_TIMESTAMP(remind_time, 'YYYY-MM-DD HH:MI PM'), 'DD Mon YYYY HH12:MI PM') as formatted_reminder,
                   status, category, priority
            FROM task_details WHERE user_id = %s AND is_archived = FALSE
            ORDER BY priority, TO_DATE(due_date, 'YYYY-MM-DD') ASC
        ''', (session['user_id'],))

        tasks = cur.fetchall()
        task_count = len(tasks)

        return render_template("tasks.html",
                               tasks=tasks,
                               task_count=task_count,
                               username=session.get('username', 'User'))
    except Exception as e:
        logger.error(f"View tasks error: {str(e)}")
        return render_template("tasks.html",
                               tasks=[],
                               task_count=0,
                               username=session.get('username', 'User'))
    finally:
        if conn:
            cur.close()
            conn.close()


@app.route('/calendar')
def calendar():
    return render_template('uu.html')


@app.route('/submit-plan', methods=['POST'])
def submit_plan():
    try:
        data = request.get_json()
        date = data.get('date', '').strip()
        plan = data.get('plan', '').strip()
        time = data.get('time', '').strip()
        email = data.get('email', '').strip()

        if not date or not plan:
            return jsonify({"message": "Date and plan required!"})

        if 'user_id' in session:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute('''
                INSERT INTO task_details (user_id, task, due_date, remind_time, email, category)
                VALUES (%s, %s, %s, %s, %s, %s)
            ''', (
                session['user_id'],
                f"Calendar: {plan}",
                date,
                f"{date} {time}" if time else f"{date} 09:00 AM",
                email if email else session.get('email', ''),
                'calendar'
            ))
            conn.commit()
            cur.close()
            conn.close()

        if email:
            try:
                msg = EmailMessage()
                msg['Subject'] = f"📅 New Plan on {date}"
                msg['From'] = f'{SENDER_NAME} <{SENDER_EMAIL}>'
                msg['To'] = email
                msg.set_content(f"""Hi,

New plan scheduled:
📅 Date: {date}
⏰ Time: {time if time else 'All day'}
📋 Plan: {plan}

Regards,
AI Work Sync""")

                with smtplib.SMTP_SSL('smtp.gmail.com', 465) as smtp:
                    smtp.login(SENDER_EMAIL, SENDER_PASSWORD)
                    smtp.send_message(msg)

                return jsonify({"message": "Plan submitted and email sent!"})
            except:
                return jsonify({"message": "Plan submitted, email failed."})

        return jsonify({"message": "Plan submitted!"})

    except Exception as e:
        logger.error(f"Submit plan error: {str(e)}")
        return jsonify({"message": "Failed."}), 500


@app.route('/schedules')
def schedules_home():
    return render_template('schedules.html')


@app.route('/create_meeting')
def create_meeting():
    room_id = generate_meeting_id()
    return redirect(url_for('meeting_room', room_id=room_id))


@app.route('/meet/<room_id>')
def meeting_room(room_id):
    return render_template('meeting.html', room_id=room_id)


@app.route('/quiz')
def quizer():
    return render_template('quiz.html')


@app.route('/goal')
def goaler():
    return render_template('goal.html')


@app.route('/generate', methods=['POST'])
def generate_study_plan():
    topic = request.json.get('topic', '').strip()

    if not topic:
        return jsonify({"error": "Please enter a topic"}), 400

    try:
        content = generate_study_content(topic)
        data = json.loads(content)
        return jsonify(data)
    except:
        return jsonify({"error": "Failed to generate"}), 500


@app.route('/health')
def health_check():
    try:
        conn = get_db_connection()
        db_status = "connected"
        conn.close()
    except:
        db_status = "disconnected"

    return jsonify({
        "status": "healthy",
        "database": db_status,
        "ai_service": "available" if model else "unavailable"
    })


# Initialize app
def initialize_app():
    logger.info("🚀 Starting AI Work Sync...")
    create_tables()

    # Start reminder thread
    try:
        thread = threading.Thread(target=check_reminders, daemon=True)
        thread.start()
        logger.info("✓ Reminder thread started")
    except:
        logger.warning("⚠️ Could not start reminder thread")

    logger.info("✓ Application ready")


# Initialize on startup
initialize_app()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    debug = os.environ.get('FLASK_DEBUG', 'false').lower() == 'true'

    logger.info(f"🚀 Server starting on port {port}")
    app.run(host='0.0.0.0', port=port, debug=debug)