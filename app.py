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


@app.route("/api/reset-all", methods=["POST"])
@login_required
def api_reset_all():
    """Clear all cached data, grades, uploads, and database records."""
    import shutil
    import database
    
    try:
        # Clear database tables
        db_counts = database.reset_all_data()
        
        # Clear upload directories
        uploads_dir = os.path.join(os.path.dirname(__file__), 'static', 'uploads')
        files_deleted = 0
        
        if os.path.exists(uploads_dir):
            for item in os.listdir(uploads_dir):
                item_path = os.path.join(uploads_dir, item)
                try:
                    if os.path.isdir(item_path):
                        shutil.rmtree(item_path)
                        files_deleted += 1
                    elif os.path.isfile(item_path):
                        os.remove(item_path)
                        files_deleted += 1
                except Exception as e:
                    print(f"Error deleting {item_path}: {e}")
        
        return jsonify({
            "success": True,
            "message": "All data cleared successfully",
            "deleted": {
                "cached_submissions": db_counts.get('cached_submissions', 0),
                "ai_grades": db_counts.get('ai_grades', 0),
                "answer_keys": db_counts.get('answer_keys', 0),
                "saved_resources": db_counts.get('saved_resources', 0),
                "upload_folders": files_deleted
            }
        })
    except Exception as e:
        print(f"Error resetting data: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


# ─── App Routes (now using real Classroom data) ──────────────────────────────

@app.route("/dashboard")
@login_required
def dashboard():
    from classroom_service import build_classroom_service, get_courses, get_students
    import database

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
        conn = database.get_db_connection()
        cursor = conn.execute("SELECT COUNT(*) FROM ai_grades")
        ai_graded = cursor.fetchone()[0]
        conn.close()
    except Exception:
        pass

    # Get recent graded submissions from database
    recent_submissions = []
    try:
        recent_graded = database.get_recent_graded_submissions(limit=6)
        for sub in recent_graded:
            # Get initials for avatar
            name = sub["student_name"] or "Unknown"
            initials = ''.join([n[0].upper() for n in name.split()[:2]])
            recent_submissions.append({
                "student": {
                    "name": name,
                    "initials": initials,
                    "avatar": f"https://ui-avatars.com/api/?name={name.replace(' ', '+')}&background=6366f1&color=fff"
                },
                "assignment": sub["coursework_id"][:8] + "...",  # Will be replaced with actual title
                "ai_grade": sub["percentage"],
                "status": sub["status"]
            })
    except Exception:
        pass

    # Get top performers with actual avg grades from database
    top_performers = []
    try:
        top_performers = database.get_top_performers(limit=5)
    except Exception:
        pass
    
    # Get all students with their stats for the Students tab
    all_students_stats = []
    try:
        all_students_stats = database.get_all_student_stats()
    except Exception:
        pass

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
        students=all_students_stats,
        top_performers=top_performers,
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
    
    # Collect all submissions per student across assignments
    student_submissions = {s["id"]: [] for s in students}  # user_id -> list of assignment submissions
    
    # Calculate real average grade and enrich assignment data
    total_grades = []
    for assignment in assignments:
        # Get real submission counts
        try:
            submissions = get_submissions(service, course_id, assignment["id"], students_map)
            assignment["submissions_count"] = len([s for s in submissions if s.get("submitted_at")])
            
            # Track which students submitted this assignment
            for sub in submissions:
                if sub.get("submitted_at") and sub.get("user_id"):
                    if sub["user_id"] in student_submissions:
                        student_submissions[sub["user_id"]].append(assignment["id"])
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
    
    # Update student grades and submissions with real data from database
    for student in students:
        student_grades = []
        grade_history = []  # For trend calculation (oldest to newest)
        
        for assignment in assignments:
            grades = database.get_ai_grades(course_id, assignment["id"])
            if grades and student["id"] in grades:
                pct = grades[student["id"]].get("percentage", 0)
                student_grades.append(pct)
                grade_history.append(pct)
        
        # Set submission count
        student["submissions"] = len(student_submissions.get(student["id"], []))
        
        if student_grades:
            student["avg_grade"] = round(sum(student_grades) / len(student_grades), 1)
            
            # Calculate trend based on recent vs earlier grades
            if len(grade_history) >= 2:
                mid = len(grade_history) // 2
                early_avg = sum(grade_history[:mid]) / mid if mid > 0 else 0
                recent_avg = sum(grade_history[mid:]) / len(grade_history[mid:])
                
                if recent_avg > early_avg + 5:
                    student["trend"] = "up"
                elif recent_avg < early_avg - 5:
                    student["trend"] = "down"
                else:
                    student["trend"] = "stable"
    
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


@app.route("/assignment/<course_id>/<assignment_id>/ai-results")
@login_required
def assignment_ai_results(course_id, assignment_id):
    from classroom_service import build_classroom_service, get_courses, get_assignments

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

    start_grading = request.args.get("run", "0") == "1"

    return render_template(
        "ai_grading_results.html",
        user=user,
        course=course,
        courses=courses,
        assignment=assignment,
        start_grading=start_grading,
    )


@app.route("/submission/<submission_id>")
@app.route("/submission/<course_id>/<coursework_id>/<user_id>")
@login_required
def submission_view(submission_id=None, course_id=None, coursework_id=None, user_id=None):
    from classroom_service import build_classroom_service, get_courses, get_students, get_assignments, get_submissions
    import database
    
    # Debug logging
    print(f"[DEBUG] submission_view called with: submission_id={submission_id}, course_id={course_id}, coursework_id={coursework_id}, user_id={user_id}")
    
    credentials = _credentials_from_session()
    if not credentials:
        session.clear()
        return redirect(url_for("login"))
    
    service = build_classroom_service(credentials)
    user = session.get("user", {})
    courses = get_courses(service)
    
    # If only submission_id is provided (old route), return stub
    if not course_id or not coursework_id or not user_id:
        print(f"[DEBUG] Using stub - missing params: course_id={course_id}, coursework_id={coursework_id}, user_id={user_id}")
        stub_submission = {
            "id": submission_id or "",
            "student": {
                "name": "Student", 
                "initials": "S",
                "avg_grade": 0, 
                "submissions": 0,
            },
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
            courses=courses,
            assignment={"id": "", "title": "Assignment"},
            submission=stub_submission,
            resources=[],
        )
    
    # Get real course data
    course = None
    for c in courses:
        if c["id"] == course_id:
            course = c
            break
    
    if not course:
        course = {"id": course_id, "name": "Course", "color": "#6366f1"}
    
    # Get assignment data
    assignments = get_assignments(service, course_id)
    assignment = None
    for a in assignments:
        if a["id"] == coursework_id:
            assignment = a
            break
    
    if not assignment:
        assignment = {"id": coursework_id, "title": "Assignment"}
    
    # Get student data
    students = get_students(service, course_id)
    students_map = {s["id"]: s for s in students}
    student_info = students_map.get(user_id, {"id": user_id, "name": "Unknown Student"})
    
    # Get initials
    name = student_info.get("name", "Unknown")
    name_parts = name.split()
    initials = name_parts[0][0].upper() if name_parts else "?"
    if len(name_parts) > 1:
        initials += name_parts[1][0].upper()
    
    # Get submissions for this assignment
    submissions = get_submissions(service, course_id, coursework_id, students_map)
    submission_data = None
    for sub in submissions:
        if sub["student"]["id"] == user_id:
            submission_data = sub
            break
    
    # Get AI grade from database if available
    ai_grade_data = database.get_student_ai_grade(course_id, coursework_id, user_id)
    
    if submission_data:
        submission_data["student"]["initials"] = initials
        if ai_grade_data:
            submission_data["ai_grade"] = ai_grade_data.get("percentage")
            submission_data["grade"] = ai_grade_data.get("grade")
            submission_data["feedback"] = ai_grade_data.get("feedback", "")
            submission_data["plagiarism_score"] = ai_grade_data.get("plagiarism_score", 0)
            submission_data["ai_written_score"] = ai_grade_data.get("ai_score", 0)
            submission_data["similar_to"] = ai_grade_data.get("similar_to")
            submission_data["strengths"] = ai_grade_data.get("strengths", [])
            submission_data["improvements"] = ai_grade_data.get("improvements", [])
            
            # Update status based on flags
            if ai_grade_data.get("plagiarism_flag"):
                submission_data["status"] = "flagged"
            elif ai_grade_data.get("ai_flag"):
                submission_data["status"] = "ai_flagged"
            elif ai_grade_data.get("grade"):
                submission_data["status"] = "graded"
    else:
        # Create stub submission data
        submission_data = {
            "id": "",
            "student": {
                "id": user_id,
                "name": name,
                "initials": initials,
            },
            "file_type": "pdf",
            "submitted_at": "",
            "grade": ai_grade_data.get("grade") if ai_grade_data else None,
            "ai_grade": ai_grade_data.get("percentage") if ai_grade_data else None,
            "feedback": ai_grade_data.get("feedback", "") if ai_grade_data else "",
            "plagiarism_score": ai_grade_data.get("plagiarism_score", 0) if ai_grade_data else 0,
            "ai_written_score": ai_grade_data.get("ai_score", 0) if ai_grade_data else 0,
            "similar_to": ai_grade_data.get("similar_to") if ai_grade_data else None,
            "strengths": ai_grade_data.get("strengths", []) if ai_grade_data else [],
            "improvements": ai_grade_data.get("improvements", []) if ai_grade_data else [],
            "status": "pending",
        }
        if ai_grade_data:
            if ai_grade_data.get("plagiarism_flag"):
                submission_data["status"] = "flagged"
            elif ai_grade_data.get("ai_flag"):
                submission_data["status"] = "ai_flagged"
            elif ai_grade_data.get("grade"):
                submission_data["status"] = "graded"
    
    return render_template(
        "submission_view.html",
        user=user,
        course=course,
        courses=courses,
        assignment=assignment,
        submission=submission_data,
        resources=[],
    )


@app.route("/course/<course_id>/student/<user_id>")
@login_required
def student_view(course_id, user_id):
    from classroom_service import build_classroom_service, get_courses, get_students, get_assignments, get_submissions
    import database
    
    credentials = _credentials_from_session()
    if not credentials:
        session.clear()
        return redirect(url_for("login"))
        
    service = build_classroom_service(credentials)
    user = session["user"]
    courses = get_courses(service)
    
    # Get course details
    course = next((c for c in courses if c["id"] == course_id), None)
    if not course and courses:
        course = courses[0]
    elif not course:
         course = {"id": course_id, "name": "Course", "section": "", "color": "#6366f1"}
         
    # Get student info from Classroom
    students_list = get_students(service, course_id)
    students_map = {s["id"]: s for s in students_list}
    student = students_map.get(user_id, {"id": user_id, "name": "Unknown", "email": ""})
    
    # Get initials 
    name = student.get("name", "Unknown")
    name_parts = name.split()
    initials = name_parts[0][0].upper() if name_parts else "?"
    if len(name_parts) > 1:
        initials += name_parts[1][0].upper()
    student["initials"] = initials
    
    # Get all assignments for this course
    assignments = get_assignments(service, course_id)
    
    # Get student data from our database 
    student_db_data = database.get_student_details(user_id)
    
    # Process assignments and submissions together
    student_assignments = []
    
    # Default stats
    total_score = 0
    graded_count = 0
    plagiarism_flags = 0
    ai_flags = 0
    
    # Map coursework_id to database grades for easy lookup
    db_grades_map = {}
    if student_db_data and student_db_data.get("grades"):
        for g in student_db_data["grades"]:
            # Only consider grades for THIS course
            if g.get("course_id") == course_id:
                db_grades_map[g.get("coursework_id")] = g
                
                # Count flags
                if g.get("plagiarism_flag"):
                    plagiarism_flags += 1
                if g.get("ai_flag"):
                    ai_flags += 1
    
    # Retrieve actual submissions to determine submission status/date
    # To avoid many individual API calls, we could aggregate, but for one student it's okay to iterate
    for assignment in assignments:
        coursework_id = assignment["id"]
        
        assignment_data = {
            "id": coursework_id,
            "title": assignment.get("title", "Untitled"),
            "due": assignment.get("due", "No due date"),
            "submitted_at": "",
            "status": "pending",
            "grade": None,
            "percentage": None,
            "plagiarism_flag": False,
            "ai_flag": False
        }
        
        # Check specific submission first for submitted_at date via API
        try:
             # This gets all submissions for this coursework, though inefficient, better to just check DB first
             subs = get_submissions(service, course_id, coursework_id, students_map)
             for sub in subs:
                 if sub.get("student", {}).get("id") == user_id:
                     assignment_data["submitted_at"] = sub.get("submitted_at", "")
                     # If the API knows they submitted it, mark pending (not graded yet)
                     if assignment_data["submitted_at"]:
                          assignment_data["status"] = "pending"
                     break
        except Exception:
             pass
             
        # Override with our database records if graded
        if coursework_id in db_grades_map:
             db_grade = db_grades_map[coursework_id]
             assignment_data["grade"] = db_grade.get("grade")
             assignment_data["percentage"] = db_grade.get("percentage")
             assignment_data["plagiarism_flag"] = db_grade.get("plagiarism_flag", False)
             assignment_data["ai_flag"] = db_grade.get("ai_flag", False)
             
             if assignment_data["plagiarism_flag"] or assignment_data["ai_flag"]:
                assignment_data["status"] = "flagged"
             else:
                assignment_data["status"] = "graded"
                
             # Add to totals for average calculation
             if assignment_data["percentage"] is not None:
                 total_score += assignment_data["percentage"]
                 graded_count += 1
                 
             if not assignment_data["submitted_at"]:
                  # Fallback to graded_at if we don't have submitted_at
                  assignment_data["submitted_at"] = db_grade.get("graded_at", "")[:10]
                  
        student_assignments.append(assignment_data)
        
    # Calculate stats
    avg_grade = round(total_score / graded_count, 1) if graded_count > 0 else 0
    submissions_count = sum(1 for a in student_assignments if a.get("submitted_at"))
    
    student_stats = {
        "avg_grade": avg_grade,
        "submissions_count": submissions_count,
        "total_assignments": len(assignments),
        "plagiarism_flags": plagiarism_flags,
        "ai_flags": ai_flags,
        "trend": "stable" # simplification
    }

    return render_template(
        "student_view.html",
        user=user,
        course=course,
        courses=courses,
        student=student,
        student_stats=student_stats,
        student_assignments=student_assignments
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


@app.route("/api/ai-grade-stream")
@login_required
def api_ai_grade_stream():
    """SSE endpoint for real-time AI grading progress."""
    from flask import Response
    from ai_grader import grade_all_submissions, extract_assignment_materials
    from classroom_service import build_classroom_service, get_assignments
    from copy_detector import run_copy_check
    from ai_detector import run_ai_detection
    import database
    import queue
    import threading
    
    course_id = request.args.get("course_id", "")
    coursework_id = request.args.get("coursework_id", "")
    
    if not course_id or not coursework_id:
        def error_gen():
            yield f"data: {json.dumps({'type': 'error', 'message': 'course_id and coursework_id required'})}\n\n"
        return Response(error_gen(), mimetype='text/event-stream')
    
    gemini_key = os.getenv("GOOGLE_CLASSROOM_API_KEY")
    if not gemini_key:
        def error_gen():
            yield f"data: {json.dumps({'type': 'error', 'message': 'Gemini API Key not configured'})}\n\n"
        return Response(error_gen(), mimetype='text/event-stream')
    
    credentials = _credentials_from_session()
    if not credentials:
        def error_gen():
            yield f"data: {json.dumps({'type': 'error', 'message': 'Authentication expired'})}\n\n"
        return Response(error_gen(), mimetype='text/event-stream')
    
    # Use a queue for thread-safe message passing
    log_queue = queue.Queue()
    
    def add_log(message, log_type="info", progress=None):
        log_queue.put({"message": message, "type": log_type, "progress": progress})
    
    def run_grading():
        try:
            service = build_classroom_service(credentials)
            assignments = get_assignments(service, course_id)
            assignment = next((a for a in assignments if a["id"] == coursework_id), None)
            
            if not assignment:
                log_queue.put({"type": "error", "message": "Assignment not found", "done": True})
                return
            
            assignment_title = assignment.get("title", "Assignment")
            assignment_description = assignment.get("description", "")
            max_points = assignment.get("maxPoints", 100) or 100
            materials = assignment.get("materials", [])
            
            add_log(f"Processing assignment: {assignment_title}", "info", 2)
            
            assignment_materials_text = ""
            if materials:
                add_log(f"Extracting text from {len(materials)} attached material(s)...", "info", 3)
                assignment_materials_text = extract_assignment_materials(credentials, materials)
                if assignment_materials_text:
                    add_log(f"Extracted {len(assignment_materials_text)} chars from materials", "success", 4)
            
            answer_key_data = database.get_answer_key(course_id, coursework_id)
            answer_key = answer_key_data["answer_key_text"] if answer_key_data else None
            
            if answer_key:
                add_log("Answer key found, using for grading reference", "success", 5)
            
            add_log("Starting AI grading...", "info", 6)
            
            results, stats = grade_all_submissions(
                credentials=credentials,
                course_id=course_id,
                coursework_id=coursework_id,
                assignment_title=assignment_title,
                assignment_description=assignment_description,
                answer_key=answer_key,
                assignment_materials_text=assignment_materials_text,
                max_points=max_points,
                api_key=gemini_key,
                progress_callback=add_log
            )
            
            add_log(f"Graded {len(results)} submissions", "success", 85)
            
            # Initialize flags
            for result in results:
                result["plagiarism_score"] = 0
                result["plagiarism_flag"] = False
                result["similar_to"] = ""
                result["ai_score"] = 0
                result["ai_flag"] = False
            
            # Plagiarism check
            add_log("Running plagiarism check...", "info", 86)
            try:
                plag_results, plag_stats, _ = run_copy_check(credentials, course_id, coursework_id, threshold=0.3)
                plagiarism_map = {}
                for pair in plag_results:
                    id_a = pair.get("id_a")
                    id_b = pair.get("id_b")
                    similarity = pair.get("similarity", 0)
                    if id_a not in plagiarism_map or similarity > plagiarism_map[id_a]["score"]:
                        plagiarism_map[id_a] = {"score": similarity, "similar_to": pair.get("student_b", "")}
                    if id_b not in plagiarism_map or similarity > plagiarism_map[id_b]["score"]:
                        plagiarism_map[id_b] = {"score": similarity, "similar_to": pair.get("student_a", "")}
                
                for result in results:
                    user_plag = plagiarism_map.get(result["user_id"])
                    if user_plag:
                        plag_score = user_plag["score"]
                        result["plagiarism_score"] = plag_score
                        result["plagiarism_flag"] = plag_score >= 40
                        if result["plagiarism_flag"]:
                            result["similar_to"] = user_plag["similar_to"]
                
                add_log(f"✓ Plagiarism check complete - {plag_stats.get('flagged_pairs', 0)} pairs flagged", "success", 90)
            except Exception as plag_e:
                add_log(f"⚠ Plagiarism check failed: {str(plag_e)[:50]}", "warning", 90)
            
            # AI detection
            add_log("Running AI content detection...", "info", 91)
            try:
                hf_token = os.getenv("HF_API_TOKEN", "")
                if hf_token:
                    ai_results_list, ai_stats = run_ai_detection(credentials, course_id, coursework_id, hf_token)
                    if ai_results_list:
                        ai_map = {r.get("user_id"): r for r in ai_results_list}
                        for result in results:
                            user_ai = ai_map.get(result["user_id"], {})
                            ai_score = user_ai.get("ai_score", 0)
                            result["ai_score"] = ai_score
                            result["ai_flag"] = ai_score >= 50
                        add_log(f"✓ AI detection complete - {ai_stats.get('flagged', 0)} flagged", "success", 95)
                else:
                    add_log("⚠ AI detection skipped - HF_API_TOKEN not configured", "warning", 95)
            except Exception as ai_e:
                add_log(f"⚠ AI detection failed: {str(ai_e)[:50]}", "warning", 95)
            
            # Save grades
            add_log("Saving grades to database...", "info", 96)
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
                    "ai_flag": result.get("ai_flag", False),
                    "similar_to": result.get("similar_to", "")
                })
            
            add_log("✓ All grades saved successfully!", "success", 100)
            
            # Send final results
            log_queue.put({
                "type": "complete",
                "results": results,
                "stats": stats,
                "assignment": {
                    "title": assignment_title,
                    "max_points": max_points,
                    "has_answer_key": answer_key is not None
                },
                "done": True
            })
            
        except Exception as e:
            import traceback
            traceback.print_exc()
            log_queue.put({"type": "error", "message": str(e), "done": True})
    
    def generate():
        # Start grading in background thread
        thread = threading.Thread(target=run_grading)
        thread.start()
        
        while True:
            try:
                msg = log_queue.get(timeout=120)  # 2 minute timeout
                yield f"data: {json.dumps(msg)}\n\n"
                if msg.get("done"):
                    break
            except queue.Empty:
                yield f"data: {json.dumps({'type': 'error', 'message': 'Timeout waiting for grading', 'done': True})}\n\n"
                break
        
        thread.join(timeout=5)
    
    return Response(generate(), mimetype='text/event-stream', headers={
        'Cache-Control': 'no-cache',
        'X-Accel-Buffering': 'no'
    })


@app.route("/api/ai-grade", methods=["POST"])
@login_required
def api_ai_grade():
    """AI Grade all submissions for an assignment with background plagiarism/AI detection."""
    from ai_grader import grade_all_submissions, extract_assignment_materials
    from classroom_service import build_classroom_service, get_assignments
    from copy_detector import run_copy_check
    from ai_detector import run_ai_detection
    import database
    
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
    
    def add_log(message, log_type="info", progress=None):
        logs.append({"message": message, "type": log_type, "progress": progress})
    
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
        
        add_log(f"Processing assignment: {assignment_title}", "info", 2)
        
        # Extract text from assignment materials (PDFs, docs attached to the assignment)
        assignment_materials_text = ""
        if materials:
            add_log(f"Extracting text from {len(materials)} attached material(s)...", "info", 3)
            assignment_materials_text = extract_assignment_materials(credentials, materials)
            if assignment_materials_text:
                add_log(f"Extracted {len(assignment_materials_text)} chars from materials", "success", 4)
        
        # Get answer key if available
        answer_key_data = database.get_answer_key(course_id, coursework_id)
        answer_key = answer_key_data["answer_key_text"] if answer_key_data else None
        
        if answer_key:
            add_log("Answer key found, using for grading reference", "success", 5)
        
        add_log("Starting AI grading...", "info", 6)
        
        # Run grading with progress callback
        results, stats = grade_all_submissions(
            credentials=credentials,
            course_id=course_id,
            coursework_id=coursework_id,
            assignment_title=assignment_title,
            assignment_description=assignment_description,
            answer_key=answer_key,
            assignment_materials_text=assignment_materials_text,
            max_points=max_points,
            api_key=gemini_key,
            progress_callback=add_log
        )
        
        add_log(f"Graded {len(results)} submissions", "success", 85)
        
        # Run plagiarism and AI detection in background
        add_log("Running plagiarism check...", "info", 86)
        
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
            
            add_log(f"✓ Plagiarism check complete - {plag_stats.get('flagged_pairs', 0)} pairs flagged", "success", 90)
        except Exception as plag_e:
            add_log(f"⚠ Plagiarism check failed: {str(plag_e)[:50]}", "warning", 90)
        
        # AI content detection
        add_log("Running AI content detection...", "info", 91)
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
                    
                    add_log(f"✓ AI detection complete - {ai_stats.get('flagged', 0)} flagged", "success", 95)
            else:
                add_log("⚠ AI detection skipped - HF_API_TOKEN not configured", "warning", 95)
        except Exception as ai_e:
            add_log(f"⚠ AI detection failed: {str(ai_e)[:50]}", "warning", 95)
        
        # Save grades to database
        add_log("Saving grades to database...", "info", 96)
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
                "ai_flag": result.get("ai_flag", False),
                "similar_to": result.get("similar_to", "")
            })
        
        add_log("✓ All grades saved successfully!", "success", 100)
        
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
            user_id = grade_data.get("user_id")
            if not user_id:
                continue
            existing = database.get_student_ai_grade(course_id, coursework_id, user_id) if user_id else None

            database.upsert_ai_grade({
                "course_id": course_id,
                "coursework_id": coursework_id,
                "user_id": user_id,
                "student_name": grade_data.get("name"),
                "grade": grade_data.get("grade"),
                "max_points": grade_data.get("max_points", 100),
                "percentage": grade_data.get("percentage"),
                "feedback": grade_data.get("feedback", existing.get("feedback", "") if existing else ""),
                "strengths": grade_data.get("strengths", existing.get("strengths", "") if existing else ""),
                "improvements": grade_data.get("improvements", existing.get("improvements", "") if existing else ""),
                "confidence": grade_data.get("confidence", existing.get("confidence", 1.0) if existing else 1.0),
                "plagiarism_score": grade_data.get("plagiarism_score", existing.get("plagiarism_score", 0) if existing else 0),
                "ai_score": grade_data.get("ai_score", existing.get("ai_score", 0) if existing else 0),
                "plagiarism_flag": grade_data.get("plagiarism_flag", existing.get("plagiarism_flag", False) if existing else False),
                "ai_flag": grade_data.get("ai_flag", existing.get("ai_flag", False) if existing else False),
                "similar_to": grade_data.get("similar_to", existing.get("similar_to", "") if existing else "")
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

            # Keep display stable in UI
            grades_list.sort(key=lambda g: (g.get("student_name") or "").lower())
            
            # Calculate stats
            grade_values = [g["grade"] for g in grades_list if g.get("grade")]
            graded_timestamps = [g.get("graded_at") for g in grades_list if g.get("graded_at")]
            stats = {
                "total": len(grades_list),
                "avg_grade": round(sum(grade_values) / len(grade_values), 1) if grade_values else 0,
                "max_grade": max(grade_values) if grade_values else 0,
                "min_grade": min(grade_values) if grade_values else 0,
                "last_graded_at": max(graded_timestamps) if graded_timestamps else None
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


# ─── New API Routes: Chatbot ───────────────────────────────────────────────────

@app.route("/api/chat", methods=["POST"])
@login_required
def api_chat():
    import google.generativeai as genai
    from classroom_service import build_classroom_service, get_courses, get_students
    import database
    
    data = request.json
    if not data:
         data = {}
         
    user_message = data.get("message")
    course_context = data.get("course_id") # Optional context about where the user is
    
    if not user_message:
        return jsonify({"error": "Message is required"}), 400
        
    api_key = os.getenv("GOOGLE_CLASSROOM_API_KEY") # This is actually Gemini API key based on .env configuration
    if not api_key:
         return jsonify({"error": "Gemini API key missing. Please configure GOOGLE_CLASSROOM_API_KEY in .env."}), 500
         
    # Setup LLM
    try:
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel("gemini-3-flash-preview")
    except Exception as e:
        return jsonify({"error": f"Failed to initialize Gemini: {str(e)}"}), 500
    
    # Gather System Context
    credentials = _credentials_from_session()
    service = build_classroom_service(credentials) if credentials else None
    
    context_str = "You are an AI Classroom Assistant helping a teacher analyze their class data.\n"
    
    if service:
        try:
             # Basic course list
             courses = get_courses(service)
             context_str += f"\nThe teacher has {len(courses)} active courses:\n"
             for c in courses[:5]: # Limit to avoid massive context
                 context_str += f"- {c.get('name')} (ID: {c.get('id')})\n"
                 
             if course_context:
                 # Focus on the specific course
                 course = next((c for c in courses if str(c.get('id', '')) == str(course_context)), None)
                 if course:
                     context_str += f"\nCurrently focusing on course: {course.get('name')}\n"
                     
                 # Get students for this course
                 students = get_students(service, course_context)
                 context_str += f"There are {len(students)} students in this course. Here is a snapshot of some students:\n"
                 
                 # Fetch DB performance for this course
                 all_db_stats = database.get_all_student_stats()
                 
                 # Merge stats with names
                 db_stats_map = {str(s["user_id"]): s for s in all_db_stats}
                 for i, student in enumerate(students[:40]): # safe limit up to 40
                     sid = str(student.get("id"))
                     stats = db_stats_map.get(sid, {})
                     avg_grade = stats.get("avg_grade", "N/A")
                     subs = stats.get("total_submissions", 0)
                     plag = stats.get("plagiarism_flags", 0)
                     ai = stats.get("ai_flags", 0)
                     context_str += f"- {student.get('name')}: Avg {avg_grade}%, {subs} submissions, {plag} copy flags, {ai} AI flags.\n"
             else:
                 # No specific course provided, give a global student snapshot from the DB
                 context_str += "\nHere is a global snapshot of all students across all tracked courses:\n"
                 all_student_stats = database.get_all_student_stats()
                 for s in all_student_stats[:100]: # up to 100 students
                     context_str += f"- {s.get('name')}: Avg {s.get('avg_grade')}%, {s.get('total_submissions')} submissions, {s.get('plagiarism_flags')} copy flags, {s.get('ai_flags')} AI flags.\n"
                     
             # --- DYNAMIC STUDENT CONTEXT INJECTION ---
             # See if the user asked about a specific student by name
             import re
             msg_words = set(re.findall(r'\b\w+\b', user_message.lower()))
             
             # Fallback to check all students if we didn't already query them
             if course_context:
                 all_student_stats = database.get_all_student_stats()
                 
             mentioned_uids = set()
             for s in all_student_stats:
                 s_name = s.get("name", "").lower()
                 if not s_name or s_name == "unknown":
                     continue
                 if s_name in user_message.lower():
                     mentioned_uids.add(s["user_id"])
                 else:
                     first_name = s_name.split()[0]
                     if first_name in msg_words and len(first_name) > 2:
                         mentioned_uids.add(s["user_id"])
                         
             if mentioned_uids:
                 context_str += "\n\nDETAILED CONTEXT FOR MENTIONED STUDENTS:\n"
                 for uid in mentioned_uids:
                     details = database.get_student_details(uid)
                     if details:
                         context_str += f"\n--- {details.get('name')} ---\n"
                         context_str += f"Overall Avg: {details.get('avg_grade', 'N/A')}%, Total Assignments: {details.get('total_submissions', 0)}\n"
                         context_str += "Recent Grades:\n"
                         for g in details.get("grades", [])[:5]:
                             pct = g.get('percentage')
                             score = f"{pct}%" if pct is not None else "N/A"
                             context_str += f"  - Score: {score}, Plagiarism: {g.get('plagiarism_score', 0)}%, AI: {g.get('ai_score', 0)}%, Feedback: {g.get('feedback', 'None')}\n"
             # ----------------------------------------
             
        except Exception as e:
             context_str += "\n(Failed to retrieve full classroom context)\n"
             print("Context Error:", e) # Log the exact exception for debugging!
             
    prompt = f"""
{context_str}

Please answer the teacher's question using the context provided above. 
Your tone should be helpful, encouraging, and professional.
If they ask about a specific student and you see their data in the context, give a helpful summary.
Keep your answer concise and format it cleanly in Markdown. Do not expose internal IDs unless asked.

Teacher's Question: {user_message}
"""
    
    try:
        response = model.generate_content(prompt)
        return jsonify({"response": response.text})
    except Exception as e:
        print(f"Chat error: {e}")
        return jsonify({"error": "Failed to get response from AI."}), 500


# ─── Allow OAuth over HTTP in development ────────────────────────────────────

if __name__ == "__main__":
    os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"   # allow http://localhost
    app.run(debug=True, port=5000)
