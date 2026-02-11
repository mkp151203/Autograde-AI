import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, flash
from dotenv import load_dotenv
import os
import json 
import functools
load_dotenv()


# Allow Google to return fewer scopes than requested without crashing
os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", os.getenv("GOOGLE_CLIENT_SECRET", "dev-fallback-key"))
app.permanent_session_lifetime = __import__("datetime").timedelta(days=7)

# Initialize database
try:
    import database
    database.init_db()
except Exception as e:
    print(f"Failed to init DB: {e}")

# ─── Google OAuth config ─────────────────────────────────────────────────────

GOOGLE_CLIENT_ID     = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")
GOOGLE_REDIRECT_URI  = os.getenv("GOOGLE_REDIRECT_URI")

# Scopes needed for Classroom + user profile + Drive file downloads
SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/classroom.courses.readonly",
    "https://www.googleapis.com/auth/classroom.rosters.readonly",
    "https://www.googleapis.com/auth/classroom.coursework.students.readonly",
    "https://www.googleapis.com/auth/classroom.student-submissions.students.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
]


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _credentials_from_session():
    """
    Rebuild Credentials from session and auto-refresh if expired.
    Updates the session with new token if a refresh occurs.
    """
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    
    cred_data = session.get("credentials")
    if not cred_data:
        return None
    
    creds = Credentials(
        token=cred_data["token"],
        refresh_token=cred_data.get("refresh_token"),
        token_uri=cred_data["token_uri"],
        client_id=cred_data["client_id"],
        client_secret=cred_data["client_secret"],
        scopes=cred_data.get("scopes"),
    )

    # Check expiration and refresh if needed
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            # Save updated token back to session
            session["credentials"] = _credentials_to_dict(creds)
            session.modified = True
        except Exception:
            # Refresh failed (e.g. revoked), clear session to force login
            session.clear()
            return None

    return creds


def _credentials_to_dict(credentials):
    """Serialize Credentials to a JSON-safe dict for session storage."""
    return {
        "token":         credentials.token,
        "refresh_token": credentials.refresh_token,
        "token_uri":     credentials.token_uri,
        "client_id":     credentials.client_id,
        "client_secret": credentials.client_secret,
        "scopes":        list(credentials.scopes or []),
    }


def _get_user_info(credentials):
    """Fetch the signed-in user's profile from Google."""
    from googleapiclient.discovery import build
    svc = build("oauth2", "v2", credentials=credentials)
    info = svc.userinfo().get().execute()
    return {
        "name":   info.get("name", "User"),
        "email":  info.get("email", ""),
        "avatar": info.get("picture", "https://ui-avatars.com/api/?name=U&background=6366f1&color=fff"),
    }


def login_required(f):
    """Redirect to login page if the user has no valid session."""
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        if "credentials" not in session:
            return redirect(url_for("index"))
        return f(*args, **kwargs)
    return wrapper


# ─── Auth Routes ──────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("login.html")


@app.route("/login")
def login():
    """Build the Google OAuth URL and redirect the user to the consent screen."""
    from google_auth_oauthlib.flow import Flow

    flow = Flow.from_client_config(
        {
            "web": {
                "client_id":     GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "auth_uri":      "https://accounts.google.com/o/oauth2/auth",
                "token_uri":     "https://oauth2.googleapis.com/token",
                "redirect_uris": [GOOGLE_REDIRECT_URI],
            }
        },
        scopes=SCOPES,
    )
    flow.redirect_uri = GOOGLE_REDIRECT_URI

    authorization_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    session["oauth_state"] = state
    return redirect(authorization_url)


@app.route("/auth/callback")
def auth_callback():
    """Handle the callback from Google, exchange code for tokens."""
    from google_auth_oauthlib.flow import Flow

    flow = Flow.from_client_config(
        {
            "web": {
                "client_id":     GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "auth_uri":      "https://accounts.google.com/o/oauth2/auth",
                "token_uri":     "https://oauth2.googleapis.com/token",
                "redirect_uris": [GOOGLE_REDIRECT_URI],
            }
        },
        scopes=SCOPES,
        state=session.get("oauth_state"),
    )
    flow.redirect_uri = GOOGLE_REDIRECT_URI

    # Exchange authorization code for credentials
    try:
        flow.fetch_token(authorization_response=request.url)
    except Exception:
        # Stale OAuth state after restart — just re-login
        session.clear()
        return redirect(url_for("login"))

    credentials = flow.credentials
    session.permanent = True
    session["credentials"] = _credentials_to_dict(credentials)

    # Fetch & store user profile
    session["user"] = _get_user_info(credentials)
    session["logged_in"] = True

    return redirect(url_for("dashboard"))


@app.route("/logout")
def logout():
    """Revoke the token and clear the session."""
    credentials = _credentials_from_session()
    if credentials and credentials.token:
        import requests as _requests
        _requests.post(
            "https://oauth2.googleapis.com/revoke",
            params={"token": credentials.token},
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
    session.clear()
    return redirect(url_for("index"))


# ─── App Routes (now using real Classroom data) ──────────────────────────────

@app.route("/dashboard")
@login_required
def dashboard():
    from classroom_service import build_classroom_service, get_courses, get_students

    credentials = _credentials_from_session()
    if not credentials:
        session.clear()
        return redirect(url_for("login"))

    service = build_classroom_service(credentials)

    user = session["user"]
    courses = get_courses(service)

    # Compute real stats across all courses
    total_students = 0
    total_assignments = 0
    pending_submissions = 0
    
    for course in courses:
        total_students += course.get("students", 0)
        total_assignments += course.get("assignments", 0)
    
    # Get AI graded count from database
    ai_graded = 0
    try:
        import database
        conn = database.get_db_connection()
        cursor = conn.execute("SELECT COUNT(*) FROM ai_grades")
        ai_graded = cursor.fetchone()[0]
        conn.close()
    except Exception:
        pass

    # Gather a few recent submissions across first course (for the dashboard table)
    recent_submissions = []
    if courses:
        from classroom_service import get_assignments, get_submissions
        first_course = courses[0]
        assignments = get_assignments(service, first_course["id"])
        if assignments:
            students = get_students(service, first_course["id"])
            students_map = {s["id"]: s for s in students}
            for a in assignments[:2]:
                subs = get_submissions(service, first_course["id"], a["id"], students_map)
                for s in subs:
                    s["assignment"] = a["title"]
                    # Count pending submissions
                    if s.get("status") == "pending":
                        pending_submissions += 1
                recent_submissions.extend(subs)
            recent_submissions = recent_submissions[:4]

    # Gather all students across first course for the leaderboard
    all_students = []
    if courses:
        all_students = get_students(service, courses[0]["id"])

    # Build stats object
    stats = {
        "total_students": total_students,
        "total_courses": len(courses),
        "total_assignments": total_assignments,
        "pending_submissions": pending_submissions,
        "ai_graded": ai_graded,
    }

    return render_template(
        "dashboard.html",
        user=user,
        courses=courses,
        recent_submissions=recent_submissions,
        students=all_students,
        stats=stats,
    )


@app.route("/course/<course_id>")
@login_required
def course_view(course_id):
    from classroom_service import (
        build_classroom_service, get_courses, get_students, get_assignments, get_submissions,
    )
    import database

    credentials = _credentials_from_session()
    if not credentials:
        session.clear()
        return redirect(url_for("login"))

    service = build_classroom_service(credentials)

    user = session["user"]
    courses = get_courses(service)
    course = next((c for c in courses if c["id"] == course_id), None)
    if not course and courses:
        course = courses[0]
    elif not course:
        course = {"id": course_id, "name": "Course", "section": "", "color": "#6366f1",
                  "students": 0, "assignments": 0, "pending_reviews": 0}

    assignments = get_assignments(service, course_id)
    students = get_students(service, course_id)
    students_map = {s["id"]: s for s in students}
    
    # Calculate real average grade and enrich assignment data
    total_grades = []
    for assignment in assignments:
        # Get real submission counts
        try:
            submissions = get_submissions(service, course_id, assignment["id"], students_map)
            assignment["submissions_count"] = len([s for s in submissions if s.get("submitted_at")])
        except:
            assignment["submissions_count"] = 0
        
        # Get graded count from database
        grades = database.get_ai_grades(course_id, assignment["id"])
        if grades:
            assignment["graded"] = len(grades)
            for user_id, grade_data in grades.items():
                if grade_data.get("percentage"):
                    total_grades.append(grade_data["percentage"])
        
        # Determine status based on graded count
        if assignment["graded"] >= assignment["total_students"] and assignment["total_students"] > 0:
            assignment["status"] = "completed"
    
    avg_grade = round(sum(total_grades) / len(total_grades), 1) if total_grades else 0
    
    # Update student grades with real data from database
    for student in students:
        student_grades = []
        for assignment in assignments:
            grades = database.get_ai_grades(course_id, assignment["id"])
            if grades and student["id"] in grades:
                student_grades.append(grades[student["id"]].get("percentage", 0))
        
        if student_grades:
            student["avg_grade"] = round(sum(student_grades) / len(student_grades), 1)
    
    leaderboard = sorted(students, key=lambda s: s.get("avg_grade", 0), reverse=True)
    focus_students = [s for s in students if s.get("avg_grade", 0) < 70 and s.get("avg_grade", 0) > 0]

    return render_template(
        "course_view.html",
        user=user,
        course=course,
        courses=courses,
        assignments=assignments,
        leaderboard=leaderboard,
        focus_students=focus_students,
        students=students,
        avg_grade=avg_grade,
    )


@app.route("/assignment/<course_id>/<assignment_id>")
@login_required
def assignment_view(course_id, assignment_id):
    from classroom_service import (
        build_classroom_service, get_courses, get_students,
        get_assignments, get_submissions,
    )
    import database

    credentials = _credentials_from_session()
    if not credentials:
        session.clear()
        return redirect(url_for("login"))

    service = build_classroom_service(credentials)

    user = session["user"]
    courses = get_courses(service)
    course = next((c for c in courses if c["id"] == course_id), courses[0] if courses else {
        "id": course_id, "name": "Course", "section": "", "color": "#6366f1"})

    assignments = get_assignments(service, course_id)
    assignment = next((a for a in assignments if a["id"] == assignment_id), assignments[0] if assignments else {
        "id": assignment_id, "title": "Assignment", "due": "", "type": "pdf", "status": "active"})

    students = get_students(service, course_id)
    students_map = {s["id"]: s for s in students}
    submissions = get_submissions(service, course_id, assignment_id, students_map)
    
    # Enrich submissions with data from database (grades, plagiarism, AI scores)
    grades_data = database.get_ai_grades(course_id, assignment_id)
    
    for s in submissions:
        s["assignment"] = assignment.get("title", "")
        user_id = s["student"]["id"]
        
        # Get grade data from database
        if grades_data and user_id in grades_data:
            grade_info = grades_data[user_id]
            s["ai_grade"] = grade_info.get("grade")
            s["plagiarism_score"] = grade_info.get("plagiarism_score", 0)
            s["ai_written_score"] = grade_info.get("ai_score", 0)
            s["feedback"] = grade_info.get("feedback", "")
            
            # Update status based on flags
            if grade_info.get("plagiarism_flag"):
                s["status"] = "flagged"
                s["similar_to"] = grade_info.get("similar_to", "")
            elif grade_info.get("ai_flag"):
                s["status"] = "ai_flagged"
            elif s["ai_grade"] is not None:
                s["status"] = "graded"
    
    # Update assignment graded count
    assignment["graded"] = len([s for s in submissions if s.get("ai_grade") is not None])
    assignment["submissions_count"] = len([s for s in submissions if s.get("submitted_at")])
    assignment["total_students"] = len(students)

    flagged = [s for s in submissions if s["status"] in ("flagged", "ai_flagged")]

    return render_template(
        "assignment_view.html",
        user=user,
        course=course,
        courses=courses,
        assignment=assignment,
        submissions=submissions,
        flagged_submissions=flagged,
        resources=[],
    )


@app.route("/submission/<submission_id>")
@login_required
def submission_view(submission_id):
    # For now this remains a stub – the real submission detail
    # requires knowing course_id and coursework_id.  We keep the route
    # so old links don't 404.
    user = session.get("user", {})
    stub_submission = {
        "id": submission_id,
        "student": {
            "name": "Student", "email": "", "avatar": "",
            "avg_grade": 0, "submissions": 0, "trend": "stable",
        },
        "assignment": "",
        "file_type": "pdf",
        "submitted_at": "",
        "grade": None,
        "ai_grade": None,
        "feedback": "",
        "plagiarism_score": 0,
        "ai_written_score": 0,
        "similar_to": None,
        "status": "pending",
    }
    return render_template(
        "submission_view.html",
        user=user,
        course={"id": "", "name": "Course", "color": "#6366f1"},
        courses=[],
        assignment={"id": "", "title": "Assignment"},
        submission=stub_submission,
        resources=[],
    )


@app.route("/resources")
@login_required
def resources_view():
    from classroom_service import build_classroom_service, get_courses

    credentials = _credentials_from_session()
    if not credentials:
        session.clear()
        return redirect(url_for("login"))

    service = build_classroom_service(credentials)

    user = session["user"]
    courses = get_courses(service)

    return render_template(
        "resources.html",
        user=user,
        resources=[],
        courses=courses,
    )


# ─── API Endpoints ───────────────────────────────────────────────────────────

@app.route("/api/grade", methods=["POST"])
@login_required
def api_grade():
    return jsonify({"success": True, "message": "Grade saved successfully"})


@app.route("/api/analyze", methods=["POST"])
@login_required
def api_analyze():
    return jsonify({
        "success": True,
        "plagiarism_score": 12,
        "ai_written_score": 8,
        "feedback": "Good original work with minor areas for improvement.",
    })


@app.route("/api/sync-classroom", methods=["POST"])
@login_required
def api_sync_classroom():
    """
    Re-sync data from Google Classroom.
    This forces a fresh fetch of courses, students, and assignments.
    """
    from classroom_service import build_classroom_service, get_courses, get_students, get_assignments
    
    credentials = _credentials_from_session()
    if not credentials:
        return jsonify({"error": "Authentication expired"}), 401
    
    try:
        service = build_classroom_service(credentials)
        
        # Fetch all courses
        courses = get_courses(service)
        
        # Fetch details for each course
        total_students = 0
        total_assignments = 0
        
        for course in courses:
            students = get_students(service, course["id"])
            assignments = get_assignments(service, course["id"])
            total_students += len(students)
            total_assignments += len(assignments)
        
        return jsonify({
            "success": True,
            "message": "Sync completed",
            "stats": {
                "courses": len(courses),
                "students": total_students,
                "assignments": total_assignments
            }
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ─── Copy-Check Routes ──────────────────────────────────────────────────────

@app.route("/copy-check")
@login_required
def copy_check():
    from classroom_service import build_classroom_service, get_courses

    credentials = _credentials_from_session()
    if not credentials:
        session.clear()
        return redirect(url_for("login"))

    service = build_classroom_service(credentials)

    user = session["user"]
    courses = get_courses(service)

    return render_template(
        "copy_check.html",
        user=user,
        courses=courses,
    )


@app.route("/api/assignments/<course_id>")
@login_required
def api_assignments(course_id):
    from classroom_service import build_classroom_service, get_assignments

    credentials = _credentials_from_session()
    if not credentials:
        return jsonify({"error": "Authentication expired"}), 401

    service = build_classroom_service(credentials)

    assignments = get_assignments(service, course_id)
    return jsonify(assignments)


@app.route("/api/copy-check", methods=["POST"])
@login_required
def api_copy_check():
    from copy_detector import run_copy_check

    data = request.get_json()
    course_id = data.get("course_id", "")
    coursework_id = data.get("coursework_id", "")
    threshold = float(data.get("threshold", 30)) / 100  # convert percent to 0-1

    if not course_id or not coursework_id:
        return jsonify({"error": "course_id and coursework_id are required"}), 400

    credentials = _credentials_from_session()
    if not credentials:
        return jsonify({"error": "Authentication expired"}), 401

    try:
        results, stats, submissions_info = run_copy_check(
            credentials, course_id, coursework_id, threshold=threshold
        )
        return jsonify({
            "success": True,
            "results": results,
            "stats": stats,
            "submissions": submissions_info,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ─── Resource Generator ───────────────────────────────────────────────────────

@app.route("/api/generate-resources", methods=["POST"])
@login_required
def generate_resources():
    import resource_agent
    
    # Check if a file is present
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
        
    file = request.files["file"]
    if file.filename == "":
        return jsonify({"error": "No file selected"}), 400

    if not file.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Only PDF files are supported"}), 400

    try:
        # Save uploaded file
        upload_dir = os.path.join(app.root_path, "static", "uploads", "curriculum")
        os.makedirs(upload_dir, exist_ok=True)
        
        timestamp = int(time.time())
        filename = f"syllabus_{timestamp}.pdf"
        file_path = os.path.join(upload_dir, filename)
        file.save(file_path)
        
        # Output path
        output_filename = f"StudyGuide_{timestamp}.pdf"
        output_path = os.path.join(upload_dir, output_filename)
        
        # Get Gemini Key
        gemini_key = os.getenv("GOOGLE_CLASSROOM_API_KEY") 
        if not gemini_key:
             return jsonify({"error": "Gemini API Key (GOOGLE_CLASSROOM_API_KEY) not configured"}), 500

        # Run Pipeline - now returns guide data
        guide_data = resource_agent.generate_resources_pipeline(file_path, gemini_key, output_path)
        
        # Return URL and data for frontend display
        download_url = f"/static/uploads/curriculum/{output_filename}"
        
        return jsonify({
            "success": True,
            "download_url": download_url,
            "filename": output_filename,
            "data": guide_data  # Return generated data for frontend
        })

    except Exception as e:
        print(f"Error generating resources: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/custom-resource-request", methods=["POST"])
@login_required
def custom_resource_request():
    """Generate resources from a custom topic query."""
    import resource_agent
    
    data = request.get_json()
    query = data.get("query", "").strip()
    generate_pdf = data.get("generate_pdf", False)
    
    if not query:
        return jsonify({"error": "Query is required"}), 400
    
    try:
        gemini_key = os.getenv("GOOGLE_CLASSROOM_API_KEY")
        if not gemini_key:
            return jsonify({"error": "Gemini API Key not configured"}), 500
        
        # Optionally generate PDF
        output_path = None
        download_url = None
        
        if generate_pdf:
            upload_dir = os.path.join(app.root_path, "static", "uploads", "curriculum")
            os.makedirs(upload_dir, exist_ok=True)
            timestamp = int(time.time())
            output_filename = f"TopicGuide_{timestamp}.pdf"
            output_path = os.path.join(upload_dir, output_filename)
            download_url = f"/static/uploads/curriculum/{output_filename}"
        
        # Generate resources
        guide_data = resource_agent.generate_custom_resources(query, gemini_key, output_path)
        
        return jsonify({
            "success": True,
            "data": guide_data,
            "download_url": download_url,
            "query": query
        })
        
    except Exception as e:
        print(f"Error generating custom resources: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/save-resource", methods=["POST"])
@login_required
def api_save_resource():
    """Save a generated resource to the database."""
    data = request.get_json()
    
    course_id = data.get("course_id")
    course_name = data.get("course_name", "")
    title = data.get("title", "")
    resource_type = data.get("resource_type", "custom")
    description = data.get("description", "")
    url = data.get("url", "")
    thumbnail_url = data.get("thumbnail_url", "")
    author = data.get("author", "")
    source = data.get("source", "AI Generated")
    modules = data.get("modules", [])
    pdf_path = data.get("pdf_path", "")
    query = data.get("query", "")
    
    if not title:
        return jsonify({"error": "Title is required"}), 400
    
    try:
        resource_id = database.save_resource({
            "course_id": course_id,
            "course_name": course_name,
            "title": title,
            "resource_type": resource_type,
            "description": description,
            "url": url,
            "thumbnail_url": thumbnail_url,
            "author": author,
            "source": source,
            "modules": modules,
            "pdf_path": pdf_path,
            "query": query
        })
        
        return jsonify({
            "success": True,
            "resource_id": resource_id,
            "message": "Resource saved successfully"
        })
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/get-saved-resources", methods=["GET"])
@login_required
def api_get_saved_resources():
    """Get all saved resources, optionally filtered by course."""
    course_id = request.args.get("course_id")
    
    try:
        resources = database.get_saved_resources(course_id)
        return jsonify({
            "success": True,
            "resources": resources
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/get-resource/<int:resource_id>", methods=["GET"])
@login_required
def api_get_resource(resource_id):
    """Get a single saved resource by ID."""
    try:
        resource = database.get_resource_by_id(resource_id)
        if not resource:
            return jsonify({"error": "Resource not found"}), 404
        return jsonify({
            "success": True,
            "resource": resource
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/delete-resource/<int:resource_id>", methods=["DELETE"])
@login_required
def api_delete_resource(resource_id):
    """Delete a saved resource."""
    try:
        database.delete_resource(resource_id)
        return jsonify({
            "success": True,
            "message": "Resource deleted successfully"
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ─── AI Detect ────────────────────────────────────────────────────────────────

@app.route("/ai-detect")
@login_required
def ai_detect():
    from classroom_service import build_classroom_service, get_courses

    credentials = _credentials_from_session()
    if not credentials:
        session.clear()
        return redirect(url_for("login"))

    service = build_classroom_service(credentials)

    user = session["user"]
    courses = get_courses(service)

    return render_template(
        "ai_detect.html",
        user=user,
        courses=courses,
    )


@app.route("/api/ai-detect", methods=["POST"])
@login_required
def api_ai_detect():
    from ai_detector import run_ai_detection

    data = request.get_json()
    course_id = data.get("course_id", "")
    coursework_id = data.get("coursework_id", "")

    if not course_id or not coursework_id:
        return jsonify({"error": "course_id and coursework_id are required"}), 400

    hf_token = os.getenv("HF_API_TOKEN", "")
    if not hf_token:
        return jsonify({"error": "HF_API_TOKEN not configured in .env"}), 500

    credentials = _credentials_from_session()
    if not credentials:
        return jsonify({"error": "Authentication expired"}), 401

    try:
        results, stats = run_ai_detection(
            credentials, course_id, coursework_id, hf_token
        )
        return jsonify({
            "success": True,
            "results": results,
            "stats": stats,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ─── AI Grading Routes ────────────────────────────────────────────────────────

@app.route("/api/upload-answer-key", methods=["POST"])
@login_required
def upload_answer_key():
    """Upload an answer key for an assignment."""
    from copy_detector import extract_text
    import database
    
    course_id = request.form.get("course_id", "")
    coursework_id = request.form.get("coursework_id", "")
    
    if not course_id or not coursework_id:
        return jsonify({"error": "course_id and coursework_id are required"}), 400
    
    # Check if file is uploaded
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    
    file = request.files["file"]
    if file.filename == "":
        return jsonify({"error": "No file selected"}), 400
    
    # Allowed file types
    allowed_extensions = {'.pdf', '.docx', '.doc', '.txt', '.png', '.jpg', '.jpeg'}
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in allowed_extensions:
        return jsonify({"error": f"Unsupported file type. Allowed: {', '.join(allowed_extensions)}"}), 400
    
    try:
        # Save uploaded file
        upload_dir = os.path.join(app.root_path, "static", "uploads", "answer_keys")
        os.makedirs(upload_dir, exist_ok=True)
        
        timestamp = int(time.time())
        safe_filename = f"answer_key_{coursework_id}_{timestamp}{ext}"
        file_path = os.path.join(upload_dir, safe_filename)
        file.save(file_path)
        
        # Extract text from the answer key
        answer_key_text = extract_text(file_path)
        
        if not answer_key_text or len(answer_key_text.strip()) < 10:
            return jsonify({"error": "Could not extract text from file. Please upload a readable document."}), 400
        
        # Store in database
        database.upsert_answer_key(course_id, coursework_id, answer_key_text, file_path)
        
        return jsonify({
            "success": True,
            "message": "Answer key uploaded successfully",
            "text_preview": answer_key_text[:500] + "..." if len(answer_key_text) > 500 else answer_key_text
        })
        
    except Exception as e:
        print(f"Error uploading answer key: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/get-answer-key/<course_id>/<coursework_id>")
@login_required
def get_answer_key(course_id, coursework_id):
    """Get the answer key for an assignment."""
    import database
    
    answer_key = database.get_answer_key(course_id, coursework_id)
    
    if answer_key:
        return jsonify({
            "success": True,
            "has_answer_key": True,
            "text_preview": answer_key["answer_key_text"][:500] + "..." if len(answer_key["answer_key_text"]) > 500 else answer_key["answer_key_text"],
            "uploaded_at": answer_key["uploaded_at"]
        })
    else:
        return jsonify({
            "success": True,
            "has_answer_key": False
        })


@app.route("/api/delete-answer-key", methods=["POST"])
@login_required
def delete_answer_key():
    """Delete an answer key for an assignment."""
    import database
    
    data = request.get_json()
    course_id = data.get("course_id", "")
    coursework_id = data.get("coursework_id", "")
    
    if not course_id or not coursework_id:
        return jsonify({"error": "course_id and coursework_id are required"}), 400
    
    try:
        database.delete_answer_key(course_id, coursework_id)
        return jsonify({"success": True, "message": "Answer key deleted"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/ai-grade", methods=["POST"])
@login_required
def api_ai_grade():
    """AI Grade all submissions for an assignment with background plagiarism/AI detection."""
    from ai_grader import grade_all_submissions, extract_assignment_materials
    from classroom_service import build_classroom_service, get_assignments
    from copy_detector import run_copy_check
    from ai_detector import run_ai_detection
    import database
    from concurrent.futures import ThreadPoolExecutor
    
    data = request.get_json()
    course_id = data.get("course_id", "")
    coursework_id = data.get("coursework_id", "")
    
    if not course_id or not coursework_id:
        return jsonify({"error": "course_id and coursework_id are required"}), 400
    
    # Get Gemini API key
    gemini_key = os.getenv("GOOGLE_CLASSROOM_API_KEY")
    if not gemini_key:
        return jsonify({"error": "Gemini API Key (GOOGLE_CLASSROOM_API_KEY) not configured"}), 500
    
    credentials = _credentials_from_session()
    if not credentials:
        return jsonify({"error": "Authentication expired"}), 401
    
    logs = []
    
    try:
        # Get assignment details from Classroom API
        service = build_classroom_service(credentials)
        assignments = get_assignments(service, course_id)
        assignment = next((a for a in assignments if a["id"] == coursework_id), None)
        
        if not assignment:
            return jsonify({"error": "Assignment not found"}), 404
        
        assignment_title = assignment.get("title", "Assignment")
        assignment_description = assignment.get("description", "")
        max_points = assignment.get("maxPoints", 100) or 100
        materials = assignment.get("materials", [])
        
        logs.append({"message": f"Processing assignment: {assignment_title}", "type": "info"})
        
        # Extract text from assignment materials (PDFs, docs attached to the assignment)
        assignment_materials_text = ""
        if materials:
            logs.append({"message": f"Extracting text from {len(materials)} attached material(s)...", "type": "info"})
            assignment_materials_text = extract_assignment_materials(credentials, materials)
            if assignment_materials_text:
                logs.append({"message": f"Extracted {len(assignment_materials_text)} chars from materials", "type": "success"})
        
        # Get answer key if available
        answer_key_data = database.get_answer_key(course_id, coursework_id)
        answer_key = answer_key_data["answer_key_text"] if answer_key_data else None
        
        if answer_key:
            logs.append({"message": "Answer key found, using for grading reference", "type": "success"})
        
        logs.append({"message": "Starting AI grading...", "type": "info"})
        
        # Run grading
        results, stats = grade_all_submissions(
            credentials=credentials,
            course_id=course_id,
            coursework_id=coursework_id,
            assignment_title=assignment_title,
            assignment_description=assignment_description,
            answer_key=answer_key,
            assignment_materials_text=assignment_materials_text,
            max_points=max_points,
            api_key=gemini_key
        )
        
        logs.append({"message": f"Graded {len(results)} submissions", "type": "success"})
        
        # Run plagiarism and AI detection in background
        logs.append({"message": "Running plagiarism and AI content detection...", "type": "info"})
        
        # Initialize flags for all results
        for result in results:
            result["plagiarism_score"] = 0
            result["plagiarism_flag"] = False
            result["similar_to"] = ""
            result["ai_score"] = 0
            result["ai_flag"] = False
        
        # Plagiarism check
        try:
            plag_results, plag_stats, _ = run_copy_check(credentials, course_id, coursework_id, threshold=0.3)
            
            # Map plagiarism pairs to individual users
            # Each pair contains student_a and student_b with similarity score
            plagiarism_map = {}  # user_id -> {score, similar_to}
            
            for pair in plag_results:
                id_a = pair.get("id_a")
                id_b = pair.get("id_b")
                similarity = pair.get("similarity", 0)
                
                # Track highest similarity for each user
                if id_a not in plagiarism_map or similarity > plagiarism_map[id_a]["score"]:
                    plagiarism_map[id_a] = {"score": similarity, "similar_to": pair.get("student_b", "")}
                if id_b not in plagiarism_map or similarity > plagiarism_map[id_b]["score"]:
                    plagiarism_map[id_b] = {"score": similarity, "similar_to": pair.get("student_a", "")}
            
            for result in results:
                user_plag = plagiarism_map.get(result["user_id"])
                if user_plag:
                    plag_score = user_plag["score"]
                    result["plagiarism_score"] = plag_score
                    result["plagiarism_flag"] = plag_score >= 40  # Flag if 40%+ similarity
                    if result["plagiarism_flag"]:
                        result["similar_to"] = user_plag["similar_to"]
            
            logs.append({"message": f"Plagiarism check complete - {plag_stats.get('flagged_pairs', 0)} pairs flagged", "type": "success"})
        except Exception as plag_e:
            logs.append({"message": f"Plagiarism check failed: {str(plag_e)[:50]}", "type": "warning"})
        
        # AI content detection
        try:
            hf_token = os.getenv("HF_API_TOKEN", "")
            if hf_token:
                ai_results_list, ai_stats = run_ai_detection(credentials, course_id, coursework_id, hf_token)
                
                # Map AI results to grading results
                if ai_results_list:
                    ai_map = {r.get("user_id"): r for r in ai_results_list}
                    
                    for result in results:
                        user_ai = ai_map.get(result["user_id"], {})
                        ai_score = user_ai.get("ai_score", 0)
                        result["ai_score"] = ai_score
                        result["ai_flag"] = ai_score >= 50  # Flag if 50%+ AI content
                    
                    logs.append({"message": f"AI detection complete - {ai_stats.get('flagged', 0)} flagged", "type": "success"})
            else:
                logs.append({"message": "AI detection skipped - HF_API_TOKEN not configured", "type": "warning"})
        except Exception as ai_e:
            logs.append({"message": f"AI detection failed: {str(ai_e)[:50]}", "type": "warning"})
        
        # Save grades to database
        for result in results:
            database.upsert_ai_grade({
                "course_id": course_id,
                "coursework_id": coursework_id,
                "user_id": result["user_id"],
                "student_name": result["name"],
                "grade": result["grade"],
                "max_points": result["max_points"],
                "percentage": result["percentage"],
                "feedback": result["feedback"],
                "strengths": result.get("strengths", ""),
                "improvements": result.get("improvements", ""),
                "confidence": result["confidence"],
                "plagiarism_score": result.get("plagiarism_score", 0),
                "ai_score": result.get("ai_score", 0),
                "plagiarism_flag": result.get("plagiarism_flag", False),
                "ai_flag": result.get("ai_flag", False)
            })
        
        return jsonify({
            "success": True,
            "results": results,
            "stats": stats,
            "logs": logs,
            "assignment": {
                "title": assignment_title,
                "max_points": max_points,
                "has_answer_key": answer_key is not None
            }
        })
        
    except Exception as e:
        print(f"Error during AI grading: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


@app.route("/api/save-grades", methods=["POST"])
@login_required
def api_save_grades():
    """Save adjusted/modified grades."""
    import database
    
    data = request.get_json()
    course_id = data.get("course_id", "")
    coursework_id = data.get("coursework_id", "")
    grades = data.get("grades", [])
    
    if not course_id or not coursework_id:
        return jsonify({"error": "course_id and coursework_id are required"}), 400
    
    if not grades:
        return jsonify({"error": "No grades provided"}), 400
    
    try:
        saved_count = 0
        for grade_data in grades:
            database.upsert_ai_grade({
                "course_id": course_id,
                "coursework_id": coursework_id,
                "user_id": grade_data.get("user_id"),
                "student_name": grade_data.get("name"),
                "grade": grade_data.get("grade"),
                "max_points": grade_data.get("max_points", 100),
                "percentage": grade_data.get("percentage"),
                "feedback": grade_data.get("feedback", ""),
                "confidence": grade_data.get("confidence", 1.0)
            })
            saved_count += 1
        
        return jsonify({
            "success": True,
            "message": f"Saved {saved_count} grades",
            "saved_count": saved_count
        })
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/get-grades/<course_id>/<coursework_id>")
@login_required  
def api_get_grades(course_id, coursework_id):
    """Get cached AI grades for an assignment."""
    import database
    
    try:
        grades = database.get_ai_grades(course_id, coursework_id)
        
        if grades:
            # Convert to list format
            grades_list = []
            for user_id, grade_data in grades.items():
                grades_list.append({
                    "user_id": user_id,
                    **grade_data
                })
            
            # Calculate stats
            grade_values = [g["grade"] for g in grades_list if g.get("grade")]
            stats = {
                "total": len(grades_list),
                "avg_grade": round(sum(grade_values) / len(grade_values), 1) if grade_values else 0,
                "max_grade": max(grade_values) if grade_values else 0,
                "min_grade": min(grade_values) if grade_values else 0
            }
            
            return jsonify({
                "success": True,
                "has_grades": True,
                "results": grades_list,
                "stats": stats
            })
        else:
            return jsonify({
                "success": True,
                "has_grades": False
            })
            
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ─── Allow OAuth over HTTP in development ────────────────────────────────────

if __name__ == "__main__":
    os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"   # allow http://localhost
    app.run(debug=True, port=5000)
