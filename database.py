"""
Database Caching Layer
───────────────────────
Handles SQLite storage for student submissions, grades, and answer keys.
"""

import sqlite3
import json
import os
from datetime import datetime

DB_FILE = "submissions.db"


def get_db_connection():
    """Create a database connection and return it."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row  # Access columns by name
    return conn


def init_db():
    """Initialize all database tables if they don't exist."""
    conn = get_db_connection()
    try:
        # Cached submissions table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cached_submissions (
                submission_id TEXT PRIMARY KEY,
                course_id TEXT NOT NULL,
                coursework_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                student_name TEXT,
                extracted_text TEXT,
                file_metadata TEXT,
                fetched_at TEXT
            )
        """)
        
        # AI Grades table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ai_grades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id TEXT NOT NULL,
                coursework_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                student_name TEXT,
                grade REAL,
                max_points REAL DEFAULT 100,
                percentage REAL,
                feedback TEXT,
                strengths TEXT,
                improvements TEXT,
                confidence REAL,
                plagiarism_score REAL DEFAULT 0,
                ai_score REAL DEFAULT 0,
                plagiarism_flag INTEGER DEFAULT 0,
                ai_flag INTEGER DEFAULT 0,
                similar_to TEXT,
                graded_at TEXT,
                UNIQUE(course_id, coursework_id, user_id)
            )
        """)
        
        # Add new columns if they don't exist (for existing databases)
        try:
            conn.execute("ALTER TABLE ai_grades ADD COLUMN plagiarism_score REAL DEFAULT 0")
        except: pass
        try:
            conn.execute("ALTER TABLE ai_grades ADD COLUMN ai_score REAL DEFAULT 0")
        except: pass
        try:
            conn.execute("ALTER TABLE ai_grades ADD COLUMN plagiarism_flag INTEGER DEFAULT 0")
        except: pass
        try:
            conn.execute("ALTER TABLE ai_grades ADD COLUMN ai_flag INTEGER DEFAULT 0")
        except: pass
        try:
            conn.execute("ALTER TABLE ai_grades ADD COLUMN similar_to TEXT")
        except: pass
        
        # Answer Keys table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS answer_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id TEXT NOT NULL,
                coursework_id TEXT NOT NULL,
                answer_key_text TEXT,
                file_path TEXT,
                uploaded_at TEXT,
                UNIQUE(course_id, coursework_id)
            )
        """)
        
        # Saved Resources table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS saved_resources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id TEXT,
                course_name TEXT,
                title TEXT NOT NULL,
                resource_type TEXT,
                description TEXT,
                url TEXT,
                thumbnail_url TEXT,
                author TEXT,
                source TEXT,
                modules_json TEXT,
                pdf_path TEXT,
                created_at TEXT,
                query TEXT
            )
        """)
        
        conn.commit()
    finally:
        conn.close()


def get_cached_submissions(course_id: str, coursework_id: str) -> dict:
    """
    Retrieve all cached submissions for a specific assignment.
    Returns: {submission_id: {text, name, files, ...}}
    """
    conn = get_db_connection()
    try:
        cursor = conn.execute("""
            SELECT * FROM cached_submissions
            WHERE course_id = ? AND coursework_id = ?
        """, (course_id, coursework_id))
        
        results = {}
        for row in cursor.fetchall():
            results[row["submission_id"]] = {
                "text": row["extracted_text"],
                "name": row["student_name"],
                "files": json.loads(row["file_metadata"]) if row["file_metadata"] else [],
                "cached": True
            }
        return results
    finally:
        conn.close()


def upsert_submission(data: dict):
    """
    Insert or update a submission record in the cache.
    data dict must contain:
      - id (submission_id)
      - courseId
      - courseWorkId
      - userId
      - name
      - text
      - files (list of dicts)
    """
    conn = get_db_connection()
    try:
        conn.execute("""
            INSERT INTO cached_submissions (
                submission_id, course_id, coursework_id, user_id, 
                student_name, extracted_text, file_metadata, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(submission_id) DO UPDATE SET
                student_name = excluded.student_name,
                extracted_text = excluded.extracted_text,
                file_metadata = excluded.file_metadata,
                fetched_at = excluded.fetched_at
        """, (
            data["id"],
            data["courseId"],
            data["courseWorkId"],
            data["userId"],
            data.get("name", "Unknown"),
            data.get("text", ""),
            json.dumps(data.get("files", [])),
            datetime.utcnow().isoformat()
        ))
        conn.commit()
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  AI Grades Functions
# ═══════════════════════════════════════════════════════════════════════════════

def upsert_ai_grade(data: dict):
    """
    Insert or update an AI grade record.
    data dict must contain:
      - course_id
      - coursework_id
      - user_id
      - student_name
      - grade
      - max_points
      - percentage
      - feedback
      - strengths (list)
      - improvements (list)
      - confidence
      - plagiarism_score (optional)
      - ai_score (optional)
      - plagiarism_flag (optional)
      - ai_flag (optional)
    """
    conn = get_db_connection()
    try:
        conn.execute("""
            INSERT INTO ai_grades (
                course_id, coursework_id, user_id, student_name,
                grade, max_points, percentage, feedback,
                strengths, improvements, confidence,
                plagiarism_score, ai_score, plagiarism_flag, ai_flag, similar_to,
                graded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(course_id, coursework_id, user_id) DO UPDATE SET
                student_name = excluded.student_name,
                grade = excluded.grade,
                max_points = excluded.max_points,
                percentage = excluded.percentage,
                feedback = excluded.feedback,
                strengths = excluded.strengths,
                improvements = excluded.improvements,
                confidence = excluded.confidence,
                plagiarism_score = excluded.plagiarism_score,
                ai_score = excluded.ai_score,
                plagiarism_flag = excluded.plagiarism_flag,
                ai_flag = excluded.ai_flag,
                similar_to = excluded.similar_to,
                graded_at = excluded.graded_at
        """, (
            data["course_id"],
            data["coursework_id"],
            data["user_id"],
            data.get("student_name", "Unknown"),
            data.get("grade", 0),
            data.get("max_points", 100),
            data.get("percentage", 0),
            data.get("feedback", ""),
            json.dumps(data.get("strengths", [])) if isinstance(data.get("strengths"), list) else data.get("strengths", ""),
            json.dumps(data.get("improvements", [])) if isinstance(data.get("improvements"), list) else data.get("improvements", ""),
            data.get("confidence", 0),
            data.get("plagiarism_score", 0),
            data.get("ai_score", 0),
            1 if data.get("plagiarism_flag") else 0,
            1 if data.get("ai_flag") else 0,
            data.get("similar_to", ""),
            datetime.utcnow().isoformat()
        ))
        conn.commit()
    finally:
        conn.close()


def get_ai_grades(course_id: str, coursework_id: str) -> dict:
    """
    Retrieve all AI grades for a specific assignment.
    Returns: {user_id: {grade, feedback, ...}}
    """
    conn = get_db_connection()
    try:
        cursor = conn.execute("""
            SELECT * FROM ai_grades
            WHERE course_id = ? AND coursework_id = ?
        """, (course_id, coursework_id))
        
        results = {}
        for row in cursor.fetchall():
            # Safely parse strengths/improvements
            try:
                strengths = json.loads(row["strengths"]) if row["strengths"] else []
            except:
                strengths = row["strengths"] if row["strengths"] else ""
            try:
                improvements = json.loads(row["improvements"]) if row["improvements"] else []
            except:
                improvements = row["improvements"] if row["improvements"] else ""
            
            results[row["user_id"]] = {
                "grade": row["grade"],
                "max_points": row["max_points"],
                "percentage": row["percentage"],
                "feedback": row["feedback"],
                "strengths": strengths,
                "improvements": improvements,
                "confidence": row["confidence"],
                "plagiarism_score": row["plagiarism_score"] if "plagiarism_score" in row.keys() else 0,
                "ai_score": row["ai_score"] if "ai_score" in row.keys() else 0,
                "plagiarism_flag": bool(row["plagiarism_flag"]) if "plagiarism_flag" in row.keys() else False,
                "ai_flag": bool(row["ai_flag"]) if "ai_flag" in row.keys() else False,
                "similar_to": row["similar_to"] if "similar_to" in row.keys() else "",
                "graded_at": row["graded_at"]
            }
        return results
    finally:
        conn.close()


def get_student_ai_grade(course_id: str, coursework_id: str, user_id: str) -> dict:
    """Get AI grade for a specific student submission."""
    conn = get_db_connection()
    try:
        cursor = conn.execute("""
            SELECT * FROM ai_grades
            WHERE course_id = ? AND coursework_id = ? AND user_id = ?
        """, (course_id, coursework_id, user_id))
        
        row = cursor.fetchone()
        if row:
            # Safely parse strengths/improvements
            try:
                strengths = json.loads(row["strengths"]) if row["strengths"] else []
            except:
                strengths = row["strengths"] if row["strengths"] else ""
            try:
                improvements = json.loads(row["improvements"]) if row["improvements"] else []
            except:
                improvements = row["improvements"] if row["improvements"] else ""
            
            return {
                "grade": row["grade"],
                "max_points": row["max_points"],
                "percentage": row["percentage"],
                "feedback": row["feedback"],
                "strengths": strengths,
                "improvements": improvements,
                "confidence": row["confidence"],
                "plagiarism_score": row["plagiarism_score"] if "plagiarism_score" in row.keys() else 0,
                "ai_score": row["ai_score"] if "ai_score" in row.keys() else 0,
                "plagiarism_flag": bool(row["plagiarism_flag"]) if "plagiarism_flag" in row.keys() else False,
                "ai_flag": bool(row["ai_flag"]) if "ai_flag" in row.keys() else False,
                "similar_to": row["similar_to"] if "similar_to" in row.keys() else "",
                "graded_at": row["graded_at"]
            }
        return None
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  Answer Keys Functions
# ═══════════════════════════════════════════════════════════════════════════════

def upsert_answer_key(course_id: str, coursework_id: str, answer_key_text: str, file_path: str = None):
    """
    Insert or update an answer key for an assignment.
    """
    conn = get_db_connection()
    try:
        conn.execute("""
            INSERT INTO answer_keys (
                course_id, coursework_id, answer_key_text, file_path, uploaded_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(course_id, coursework_id) DO UPDATE SET
                answer_key_text = excluded.answer_key_text,
                file_path = excluded.file_path,
                uploaded_at = excluded.uploaded_at
        """, (
            course_id,
            coursework_id,
            answer_key_text,
            file_path,
            datetime.utcnow().isoformat()
        ))
        conn.commit()
    finally:
        conn.close()


def get_answer_key(course_id: str, coursework_id: str) -> dict:
    """
    Get the answer key for an assignment.
    Returns: {answer_key_text, file_path, uploaded_at} or None
    """
    conn = get_db_connection()
    try:
        cursor = conn.execute("""
            SELECT * FROM answer_keys
            WHERE course_id = ? AND coursework_id = ?
        """, (course_id, coursework_id))
        
        row = cursor.fetchone()
        if row:
            return {
                "answer_key_text": row["answer_key_text"],
                "file_path": row["file_path"],
                "uploaded_at": row["uploaded_at"]
            }
        return None
    finally:
        conn.close()


def delete_answer_key(course_id: str, coursework_id: str):
    """Delete an answer key for an assignment."""
    conn = get_db_connection()
    try:
        conn.execute("""
            DELETE FROM answer_keys WHERE course_id = ? AND coursework_id = ?
        """, (course_id, coursework_id))
        conn.commit()
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  Saved Resources Functions
# ═══════════════════════════════════════════════════════════════════════════════

def save_resource(data: dict) -> int:
    """
    Save a resource to the database.
    Returns the ID of the saved resource.
    """
    conn = get_db_connection()
    try:
        cursor = conn.execute("""
            INSERT INTO saved_resources (
                course_id, course_name, title, resource_type, description,
                url, thumbnail_url, author, source, modules_json, pdf_path,
                created_at, query
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            data.get("course_id"),
            data.get("course_name"),
            data.get("title", "Untitled Resource"),
            data.get("resource_type", "guide"),
            data.get("description", ""),
            data.get("url", ""),
            data.get("thumbnail_url", ""),
            data.get("author", ""),
            data.get("source", "AI Generated"),
            json.dumps(data.get("modules", [])),
            data.get("pdf_path", ""),
            datetime.utcnow().isoformat(),
            data.get("query", "")
        ))
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def get_saved_resources(course_id: str = None) -> list:
    """
    Get saved resources, optionally filtered by course.
    Returns: list of resource dicts
    """
    conn = get_db_connection()
    try:
        if course_id:
            cursor = conn.execute("""
                SELECT * FROM saved_resources
                WHERE course_id = ?
                ORDER BY created_at DESC
            """, (course_id,))
        else:
            cursor = conn.execute("""
                SELECT * FROM saved_resources
                ORDER BY created_at DESC
            """)
        
        results = []
        for row in cursor.fetchall():
            results.append({
                "id": row["id"],
                "course_id": row["course_id"],
                "course_name": row["course_name"],
                "title": row["title"],
                "resource_type": row["resource_type"],
                "description": row["description"],
                "url": row["url"],
                "thumbnail_url": row["thumbnail_url"],
                "author": row["author"],
                "source": row["source"],
                "modules": json.loads(row["modules_json"]) if row["modules_json"] else [],
                "pdf_path": row["pdf_path"],
                "created_at": row["created_at"],
                "query": row["query"]
            })
        return results
    finally:
        conn.close()


def get_resource_by_id(resource_id: int) -> dict:
    """Get a single resource by ID."""
    conn = get_db_connection()
    try:
        cursor = conn.execute("""
            SELECT * FROM saved_resources WHERE id = ?
        """, (resource_id,))
        
        row = cursor.fetchone()
        if row:
            return {
                "id": row["id"],
                "course_id": row["course_id"],
                "course_name": row["course_name"],
                "title": row["title"],
                "resource_type": row["resource_type"],
                "description": row["description"],
                "url": row["url"],
                "thumbnail_url": row["thumbnail_url"],
                "author": row["author"],
                "source": row["source"],
                "modules": json.loads(row["modules_json"]) if row["modules_json"] else [],
                "pdf_path": row["pdf_path"],
                "created_at": row["created_at"],
                "query": row["query"]
            }
        return None
    finally:
        conn.close()


def delete_resource(resource_id: int):
    """Delete a saved resource."""
    conn = get_db_connection()
    try:
        conn.execute("""
            DELETE FROM saved_resources WHERE id = ?
        """, (resource_id,))
        conn.commit()
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  Student Statistics Functions
# ═══════════════════════════════════════════════════════════════════════════════

def get_all_student_stats() -> list:
    """
    Get aggregated statistics for all students across all courses.
    Returns list of dicts with avg_grade, total_submissions, etc.
    """
    conn = get_db_connection()
    try:
        cursor = conn.execute("""
            SELECT 
                user_id,
                student_name,
                COUNT(*) as total_submissions,
                AVG(percentage) as avg_grade,
                SUM(CASE WHEN plagiarism_flag = 1 THEN 1 ELSE 0 END) as plagiarism_flags,
                SUM(CASE WHEN ai_flag = 1 THEN 1 ELSE 0 END) as ai_flags,
                MAX(graded_at) as last_submission
            FROM ai_grades
            GROUP BY user_id
            ORDER BY avg_grade DESC
        """)
        
        results = []
        for row in cursor.fetchall():
            results.append({
                "user_id": row["user_id"],
                "name": row["student_name"] or "Unknown",
                "total_submissions": row["total_submissions"],
                "avg_grade": round(row["avg_grade"], 1) if row["avg_grade"] else 0,
                "plagiarism_flags": row["plagiarism_flags"] or 0,
                "ai_flags": row["ai_flags"] or 0,
                "last_submission": row["last_submission"]
            })
        return results
    finally:
        conn.close()


def get_student_details(user_id: str) -> dict:
    """
    Get detailed stats for a specific student across all assignments.
    """
    conn = get_db_connection()
    try:
        cursor = conn.execute("""
            SELECT 
                user_id,
                student_name,
                course_id,
                coursework_id,
                grade,
                percentage,
                feedback,
                plagiarism_score,
                ai_score,
                plagiarism_flag,
                ai_flag,
                graded_at
            FROM ai_grades
            WHERE user_id = ?
            ORDER BY graded_at DESC
        """, (user_id,))
        
        grades = []
        student_name = "Unknown"
        for row in cursor.fetchall():
            student_name = row["student_name"] or student_name
            grades.append({
                "course_id": row["course_id"],
                "coursework_id": row["coursework_id"],
                "grade": row["grade"],
                "percentage": row["percentage"],
                "feedback": row["feedback"],
                "plagiarism_score": row["plagiarism_score"],
                "ai_score": row["ai_score"],
                "plagiarism_flag": bool(row["plagiarism_flag"]),
                "ai_flag": bool(row["ai_flag"]),
                "graded_at": row["graded_at"]
            })
        
        if not grades:
            return None
        
        return {
            "user_id": user_id,
            "name": student_name,
            "grades": grades,
            "avg_grade": round(sum(g["percentage"] for g in grades) / len(grades), 1),
            "total_submissions": len(grades)
        }
    finally:
        conn.close()


def get_top_performers(limit: int = 5) -> list:
    """Get top performing students by average grade."""
    conn = get_db_connection()
    try:
        cursor = conn.execute("""
            SELECT 
                user_id,
                student_name,
                COUNT(*) as total_submissions,
                AVG(percentage) as avg_grade
            FROM ai_grades
            GROUP BY user_id
            HAVING total_submissions >= 1
            ORDER BY avg_grade DESC
            LIMIT ?
        """, (limit,))
        
        results = []
        for row in cursor.fetchall():
            results.append({
                "user_id": row["user_id"],
                "name": row["student_name"] or "Unknown",
                "total_submissions": row["total_submissions"],
                "avg_grade": round(row["avg_grade"], 1) if row["avg_grade"] else 0
            })
        return results
    finally:
        conn.close()


def get_recent_graded_submissions(limit: int = 10) -> list:
    """Get recently graded submissions for dashboard display."""
    conn = get_db_connection()
    try:
        cursor = conn.execute("""
            SELECT 
                user_id,
                student_name,
                course_id,
                coursework_id,
                grade,
                percentage,
                plagiarism_flag,
                ai_flag,
                graded_at
            FROM ai_grades
            ORDER BY graded_at DESC
            LIMIT ?
        """, (limit,))
        
        results = []
        for row in cursor.fetchall():
            status = "graded"
            if row["plagiarism_flag"]:
                status = "flagged"
            elif row["ai_flag"]:
                status = "ai_flagged"
            
            results.append({
                "user_id": row["user_id"],
                "student_name": row["student_name"],
                "course_id": row["course_id"],
                "coursework_id": row["coursework_id"],
                "grade": row["grade"],
                "percentage": row["percentage"],
                "status": status,
                "graded_at": row["graded_at"]
            })
        return results
    finally:
        conn.close()


def reset_all_data():
    """
    Clear all data from all tables in the database.
    Returns count of deleted records per table.
    """
    conn = get_db_connection()
    try:
        counts = {}
        
        # Get counts before deletion
        for table in ['cached_submissions', 'ai_grades', 'answer_keys', 'saved_resources']:
            cursor = conn.execute(f"SELECT COUNT(*) as cnt FROM {table}")
            counts[table] = cursor.fetchone()['cnt']
        
        # Delete all data from tables
        conn.execute("DELETE FROM cached_submissions")
        conn.execute("DELETE FROM ai_grades")
        conn.execute("DELETE FROM answer_keys")
        conn.execute("DELETE FROM saved_resources")
        
        conn.commit()
        return counts
    finally:
        conn.close()
