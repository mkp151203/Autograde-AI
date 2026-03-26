"""
Google Classroom API helper — maps raw API data to the dict shapes
the Jinja2 templates already expect.
"""

from googleapiclient.discovery import build


# ═══════════════════════════════════════════════════════════════════════════════
#  Service builder
# ═══════════════════════════════════════════════════════════════════════════════

def build_classroom_service(credentials):
    """Build an authorized Classroom API service object."""
    return build("classroom", "v1", credentials=credentials)


# ═══════════════════════════════════════════════════════════════════════════════
#  Colour palette – assigned round-robin to courses
# ═══════════════════════════════════════════════════════════════════════════════

COURSE_COLORS = [
    "#6366f1", "#06b6d4", "#f59e0b", "#10b981",
    "#ec4899", "#8b5cf6", "#ef4444", "#14b8a6",
]


# ═══════════════════════════════════════════════════════════════════════════════
#  Courses
# ═══════════════════════════════════════════════════════════════════════════════

def get_courses(service):
    """Return list of courses shaped for the templates."""
    results = service.courses().list(
        pageSize=20,
        courseStates=["ACTIVE"],
    ).execute()

    raw_courses = results.get("courses", [])
    courses = []

    for idx, c in enumerate(raw_courses):
        # Fetch quick counts (best-effort)
        student_count = _count_students(service, c["id"])
        assignment_count = _count_assignments(service, c["id"])

        courses.append({
            "id":               c["id"],
            "name":             c.get("name", "Untitled Course"),
            "section":          c.get("section", c.get("descriptionHeading", "")),
            "students":         student_count,
            "assignments":      assignment_count,
            "pending_reviews":  0,          # Classroom API has no direct "pending" concept
            "color":            COURSE_COLORS[idx % len(COURSE_COLORS)],
            "enrollmentCode":   c.get("enrollmentCode", ""),
        })

    return courses


# ═══════════════════════════════════════════════════════════════════════════════
#  Students
# ═══════════════════════════════════════════════════════════════════════════════

def get_students(service, course_id):
    """Return the student roster for a course."""
    results = service.courses().students().list(
        courseId=course_id,
        pageSize=100,
    ).execute()

    raw = results.get("students", [])
    students = []

    for s in raw:
        profile = s.get("profile", {})
        name_obj = profile.get("name", {})
        full_name = name_obj.get("fullName", "Unknown")
        email = profile.get("emailAddress", "")
        photo = profile.get("photoUrl", "")
        # Google sometimes returns protocol-relative URLs
        if photo and photo.startswith("//"):
            photo = "https:" + photo

        students.append({
            "id":          s.get("userId", ""),
            "name":        full_name,
            "email":       email,
            "avatar":      photo or f"https://ui-avatars.com/api/?name={full_name.replace(' ', '+')}&background=6366f1&color=fff",
            "avg_grade":   0,
            "submissions": 0,
            "trend":       "stable",
        })

    return students


# ═══════════════════════════════════════════════════════════════════════════════
#  Assignments (CourseWork)
# ═══════════════════════════════════════════════════════════════════════════════

def get_assignments(service, course_id):
    """Return courseWork items shaped as assignment dicts."""
    results = service.courses().courseWork().list(
        courseId=course_id,
        pageSize=50,
        orderBy="dueDate desc",
    ).execute()

    raw = results.get("courseWork", [])
    assignments = []

    for a in raw:
        due = _format_due_date(a.get("dueDate"))
        total_students = _count_students(service, course_id)

        assignments.append({
            "id":                a["id"],
            "title":             a.get("title", "Untitled"),
            "due":               due,
            "submissions_count": 0,
            "total_students":    total_students,
            "graded":            0,
            "type":              _guess_type(a),
            "status":            _assignment_status(a),
            "maxPoints":         a.get("maxPoints", 0),
            "description":       a.get("description", ""),
            "materials":         a.get("materials", []),  # Include attached materials
        })

    return assignments


# ═══════════════════════════════════════════════════════════════════════════════
#  Submissions
# ═══════════════════════════════════════════════════════════════════════════════

def get_submissions(service, course_id, coursework_id, students_map=None):
    """
    Return student submissions for a specific courseWork item.
    `students_map` is an optional {userId: student_dict} for enrichment.
    """
    results = service.courses().courseWork().studentSubmissions().list(
        courseId=course_id,
        courseWorkId=coursework_id,
        pageSize=100,
    ).execute()

    raw = results.get("studentSubmissions", [])
    submissions = []

    for sub in raw:
        user_id = sub.get("userId", "")
        student = (students_map or {}).get(user_id, {
            "name": "Unknown Student",
            "email": "",
            "avatar": "https://ui-avatars.com/api/?name=U&background=6366f1&color=fff",
        })
        # Ensure student always has id (in case it was missing from map)
        student = dict(student)  # Make a copy
        student["id"] = user_id  # Always set id from submission userId

        grade = sub.get("assignedGrade")
        state = sub.get("state", "")

        submissions.append({
            "id":              sub.get("id", ""),
            "student":         student,
            "assignment":      "",  # caller fills this in
            "file_type":       _submission_file_type(sub),
            "submitted_at":    sub.get("updateTime", "")[:10],
            "grade":           grade,
            "ai_grade":        None,
            "feedback":        "",
            "plagiarism_score": 0,
            "ai_written_score": 0,
            "similar_to":      None,
            "status":          _submission_status(state, grade),
        })

    return submissions


# ═══════════════════════════════════════════════════════════════════════════════
#  Private helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _count_students(service, course_id):
    try:
        resp = service.courses().students().list(
            courseId=course_id, pageSize=0,
        ).execute()
        return len(resp.get("students", []))
    except Exception:
        return 0


def _count_assignments(service, course_id):
    try:
        resp = service.courses().courseWork().list(
            courseId=course_id, pageSize=0,
        ).execute()
        return len(resp.get("courseWork", []))
    except Exception:
        return 0


def _format_due_date(due_date_obj):
    """Convert Classroom dueDate {year, month, day} to readable string."""
    if not due_date_obj:
        return "No due date"
    try:
        import datetime
        d = datetime.date(
            due_date_obj["year"],
            due_date_obj["month"],
            due_date_obj["day"],
        )
        return d.strftime("%b %d, %Y")
    except (KeyError, ValueError):
        return "No due date"


def _guess_type(coursework):
    """Best-effort file type from courseWork metadata."""
    materials = coursework.get("materials", [])
    for m in materials:
        if "driveFile" in m:
            mime = m["driveFile"].get("driveFile", {}).get("mimeType", "")
            if "pdf" in mime:
                return "pdf"
            if "document" in mime:
                return "doc"
    work_type = coursework.get("workType", "")
    if work_type == "SHORT_ANSWER_QUESTION":
        return "doc"
    return "pdf"


def _assignment_status(coursework):
    state = coursework.get("state", "")
    if state == "PUBLISHED":
        return "active"
    if state == "DRAFT":
        return "draft"
    return "completed"


def _submission_status(state, grade):
    if grade is not None:
        return "graded"
    if state in ("TURNED_IN", "RETURNED"):
        return "pending"
    if state == "NEW":
        return "pending"
    return "pending"


def _submission_file_type(submission):
    attachments = submission.get("assignmentSubmission", {}).get("attachments", [])
    for att in attachments:
        if "driveFile" in att:
            title = att["driveFile"].get("title", "")
            if title.endswith(".pdf"):
                return "pdf"
            if title.endswith(".doc") or title.endswith(".docx"):
                return "doc"
    return "pdf"
