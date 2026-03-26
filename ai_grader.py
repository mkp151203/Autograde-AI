"""
AI Grading Engine (Gemini-Powered)
──────────────────────────────────
Auto-grades student assignments using Google Gemini API.
Uses assignment context (title, description, answer key) to evaluate submissions.
"""

import os
import json
import time
import logging
import google.generativeai as genai

# Import robust extraction from copy_detector
try:
    from copy_detector import extract_text, download_submissions
except ImportError:
    from pypdf import PdfReader
    def extract_text(path):
        try:
            reader = PdfReader(path)
            return "\n".join([page.extract_text() for page in reader.pages if page.extract_text()])
        except:
            return ""

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Constants
GEMINI_MODEL = "gemini-3-flash-preview"


def extract_assignment_materials(credentials, materials: list) -> str:
    """
    Download and extract text from assignment materials (PDFs, docs attached to the assignment).
    
    Args:
        credentials: Google OAuth credentials
        materials: List of materials from courseWork (contains driveFile, link, etc.)
        
    Returns:
        Concatenated text from all extractable materials
    """
    import requests as req
    import tempfile
    import re
    
    if not materials:
        return ""
    
    # Refresh token if needed
    if credentials.expired and credentials.refresh_token:
        from google.auth.transport.requests import Request
        credentials.refresh(Request())
    
    token = credentials.token
    headers = {"Authorization": f"Bearer {token}"}
    
    all_text = []
    
    for material in materials:
        # Handle driveFile attachments
        if "driveFile" in material:
            drive_file = material["driveFile"].get("driveFile", {})
            file_id = drive_file.get("id", "")
            title = drive_file.get("title", "file")
            
            if not file_id:
                continue
            
            logger.info(f"  📄 Extracting text from assignment material: {title}")
            
            try:
                # Download the file
                api_url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
                resp = req.get(api_url, headers=headers, timeout=60)
                
                if resp.status_code == 200:
                    # Save to temp file
                    ext = os.path.splitext(title)[1].lower() or ".pdf"
                    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
                        tmp.write(resp.content)
                        tmp_path = tmp.name
                    
                    # Extract text
                    text = extract_text(tmp_path)
                    if text:
                        all_text.append(f"[{title}]\n{text}")
                    
                    # Clean up
                    try:
                        os.unlink(tmp_path)
                    except:
                        pass
                else:
                    logger.warning(f"  ⚠ Failed to download {title}: HTTP {resp.status_code}")
                    
            except Exception as e:
                logger.warning(f"  ⚠ Failed to extract {title}: {e}")
        
        # Handle YouTube videos (just note the link)
        elif "youtubeVideo" in material:
            video = material["youtubeVideo"]
            title = video.get("title", "Video")
            url = video.get("alternateLink", "")
            all_text.append(f"[YouTube Video: {title}] {url}")
        
        # Handle links
        elif "link" in material:
            link = material["link"]
            title = link.get("title", "Link")
            url = link.get("url", "")
            all_text.append(f"[Reference Link: {title}] {url}")
        
        # Handle forms
        elif "form" in material:
            form = material["form"]
            title = form.get("title", "Form")
            all_text.append(f"[Google Form: {title}]")
    
    return "\n\n".join(all_text)


def grade_single_submission(
    submission_text: str,
    assignment_title: str,
    assignment_description: str,
    answer_key: str = None,
    max_points: int = 100,
    api_key: str = None
) -> dict:
    """
    Grade a single submission using Gemini AI.
    
    Args:
        submission_text: The extracted text from the student's submission
        assignment_title: Title of the assignment
        assignment_description: Description/instructions of the assignment
        answer_key: Optional answer key text for reference
        max_points: Maximum points for the assignment (default 100)
        api_key: Gemini API key
        
    Returns:
        dict with 'grade', 'feedback', 'strengths', 'improvements', 'confidence'
    """
    if not submission_text or len(submission_text.strip()) < 10:
        return {
            "grade": 0,
            "feedback": "Submission appears to be empty or too short to evaluate.",
            "strengths": [],
            "improvements": ["Submit complete work"],
            "confidence": 0.0
        }
    
    if not api_key:
        raise ValueError("Gemini API key is required")
    
    try:
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel(GEMINI_MODEL)
        
        # Build the grading context
        context_parts = [
            f"Assignment Title: {assignment_title}",
            f"Assignment Description: {assignment_description}" if assignment_description else "",
        ]
        
        if answer_key:
            context_parts.append(f"\nAnswer Key/Rubric:\n{answer_key[:8000]}")
        
        context = "\n".join(filter(None, context_parts))
        
        # Truncate submission if too long
        truncated_submission = submission_text[:15000]
        
        prompt = f"""
You are an expert academic grader. Grade the following student submission based on the assignment context provided.

ASSIGNMENT CONTEXT:
{context}

STUDENT SUBMISSION:
{truncated_submission}

Evaluate the submission thoroughly and provide a grade out of {max_points} points.

Output strictly valid JSON with this structure:
{{
    "grade": <number from 0 to {max_points}>,
    "feedback": "<2-4 sentence overall feedback>",
    "strengths": ["<strength 1>", "<strength 2>"],
    "improvements": ["<improvement 1>", "<improvement 2>"],
    "confidence": <number from 0.0 to 1.0 indicating grading confidence>
}}

Grading Guidelines:
- 90-100%: Excellent - Exceeds expectations, comprehensive understanding
- 80-89%: Good - Meets all requirements, minor issues
- 70-79%: Satisfactory - Meets most requirements, some gaps
- 60-69%: Needs Improvement - Partial understanding, significant gaps
- Below 60%: Insufficient - Does not meet minimum requirements

Be fair, constructive, and specific in your feedback.
"""

        # Retry logic for rate limits
        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = model.generate_content(
                    prompt,
                    generation_config={"response_mime_type": "application/json"}
                )
                
                result = json.loads(response.text)
                
                # Validate and sanitize the response
                grade = min(max(int(result.get("grade", 0)), 0), max_points)
                
                return {
                    "grade": grade,
                    "feedback": result.get("feedback", "No feedback generated."),
                    "strengths": result.get("strengths", [])[:5],
                    "improvements": result.get("improvements", [])[:5],
                    "confidence": min(max(float(result.get("confidence", 0.5)), 0.0), 1.0)
                }
                
            except Exception as e:
                if "429" in str(e) and attempt < max_retries - 1:
                    wait_time = (2 ** attempt) + 1
                    logger.warning(f"Rate limit hit. Retrying in {wait_time}s...")
                    time.sleep(wait_time)
                else:
                    raise e
                    
    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse Gemini response: {e}")
        return {
            "grade": 0,
            "feedback": "Error: Could not parse AI response.",
            "strengths": [],
            "improvements": [],
            "confidence": 0.0
        }
    except Exception as e:
        logger.error(f"Grading failed: {e}")
        return {
            "grade": 0,
            "feedback": f"Error during grading: {str(e)}",
            "strengths": [],
            "improvements": [],
            "confidence": 0.0
        }


def grade_all_submissions(
    credentials,
    course_id: str,
    coursework_id: str,
    assignment_title: str,
    assignment_description: str,
    answer_key: str = None,
    assignment_materials_text: str = None,
    max_points: int = 100,
    api_key: str = None,
    progress_callback=None
) -> tuple:
    """
    Grade all submissions for an assignment.
    
    Args:
        credentials: Google OAuth credentials
        course_id: Google Classroom course ID
        coursework_id: Google Classroom assignment ID
        assignment_title: Title of the assignment
        assignment_description: Description of the assignment
        answer_key: Optional answer key text
        assignment_materials_text: Extracted text from assignment attachments (PDFs, etc.)
        max_points: Maximum points for the assignment
        api_key: Gemini API key
        progress_callback: Optional callback function(message, type, progress_percent)
        
    Returns:
        tuple: (results_list, stats_dict)
        - results_list: List of dicts with student info and grades
        - stats_dict: Statistics about the grading
    """
    def log(msg, msg_type="info", progress=None):
        logger.info(f"  {msg}")
        if progress_callback:
            progress_callback(msg, msg_type, progress)
    
    if not api_key:
        raise ValueError("Gemini API key is required")
    
    # Combine assignment description with materials text
    full_description = assignment_description or ""
    if assignment_materials_text:
        full_description += f"\n\n--- Assignment Materials/Instructions ---\n{assignment_materials_text}"
    
    # Step 1: Download and extract text from all submissions
    log(f"Downloading submissions from Google Classroom...", "info", 5)
    logger.info(f"Downloading submissions for course={course_id}, assignment={coursework_id}")
    submissions_data = download_submissions(credentials, course_id, coursework_id)
    
    results = []
    grades = []
    errors = 0
    
    total_submissions = len(submissions_data)
    log(f"Found {total_submissions} submissions to grade", "success", 10)
    logger.info(f"Grading {total_submissions} submissions with parallel processing...")
    
    import concurrent.futures
    
    def _process_single(idx, user_id, data):
        student_name = data.get("name", "Unknown")
        submission_text = data.get("text", "")
        files = data.get("files", [])
        
        progress_pct = 10 + int((idx / max(total_submissions, 1)) * 75)
        log(f"[{idx+1}/{total_submissions}] Grading {student_name}...", "info", progress_pct)
        logger.info(f"  [{idx+1}/{total_submissions}] Grading {student_name}...")
        
        try:
            grade_result = grade_single_submission(
                submission_text=submission_text,
                assignment_title=assignment_title,
                assignment_description=full_description,
                answer_key=answer_key,
                max_points=max_points,
                api_key=api_key
            )
            
            result_entry = {
                "user_id": user_id,
                "name": student_name,
                "grade": grade_result["grade"],
                "max_points": max_points,
                "percentage": round((grade_result["grade"] / max_points) * 100, 1) if max_points > 0 else 0,
                "feedback": grade_result["feedback"],
                "strengths": grade_result["strengths"],
                "improvements": grade_result["improvements"],
                "confidence": grade_result["confidence"],
                "text_preview": submission_text[:300] if submission_text else "",
                "files": files
            }
            
            grade_pct = result_entry["percentage"]
            log(f"✓ {student_name}: {grade_result['grade']}/{max_points} ({grade_pct}%)", "success", progress_pct + 1)
            
            return True, result_entry, grade_result["grade"], submission_text
        except Exception as e:
            logger.error(f"Failed to grade {student_name}: {e}")
            log(f"✗ Error grading {student_name}: {str(e)[:50]}", "error", progress_pct + 1)
            
            result_entry = {
                "user_id": user_id,
                "name": student_name,
                "grade": 0,
                "max_points": max_points,
                "percentage": 0,
                "feedback": f"Error: {str(e)}",
                "strengths": [],
                "improvements": [],
                "confidence": 0.0,
                "text_preview": "",
                "files": files,
                "error": True
            }
            return False, result_entry, 0, ""

    # Step 2: Grade each submission concurrently
    # max_workers=5 is a safe limit to avoid instant 429 Too Many Requests from Gemini API
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
        futures = {
            executor.submit(_process_single, idx, user_id, data): user_id
            for idx, (user_id, data) in enumerate(submissions_data.items())
        }
        
        for future in concurrent.futures.as_completed(futures):
            success, result_entry, grade, submission_text = future.result()
            results.append(result_entry)
            
            if success:
                if grade > 0 or submission_text:
                    grades.append(grade)
            else:
                errors += 1
    
    # Calculate statistics
    stats = {
        "total_submissions": total_submissions,
        "graded": len(grades),
        "errors": errors,
        "avg_grade": round(sum(grades) / len(grades), 1) if grades else 0,
        "max_grade": max(grades) if grades else 0,
        "min_grade": min(grades) if grades else 0,
        "pass_rate": round(len([g for g in grades if g >= (max_points * 0.6)]) / len(grades) * 100, 1) if grades else 0
    }
    
    # Sort results by grade (highest first)
    results.sort(key=lambda x: x.get("grade", 0), reverse=True)
    
    return results, stats


def extract_answer_key(file_path: str) -> str:
    """
    Extract text from an answer key file.
    Supports PDF, DOCX, images, and text files.
    """
    return extract_text(file_path)
