"""
Copy Detection Engine
─────────────────────
Downloads student submissions from Google Classroom, extracts text
(PDF / DOCX / images via OCR), and computes pairwise cosine similarity
using TF-IDF vectors to flag potential copying.
"""

import os
import re
import shutil
from pathlib import Path

import fitz                       # PyMuPDF
import pytesseract
from PIL import Image, ImageEnhance, ImageFilter
from docx import Document as DocxDocument
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from googleapiclient.discovery import build


# ═══════════════════════════════════════════════════════════════════════════════
#  Text extraction
# ═══════════════════════════════════════════════════════════════════════════════

def _preprocess_image_for_ocr(img: Image.Image) -> Image.Image:
    """
    Preprocess image to improve OCR accuracy, especially for handwriting.
    """
    # Convert to RGB if needed
    if img.mode != 'RGB':
        img = img.convert('RGB')
    
    # Resize if too small (helps with handwriting)
    width, height = img.size
    if width < 1500:
        scale = 1500 / width
        img = img.resize((int(width * scale), int(height * scale)), Image.Resampling.LANCZOS)
    
    # Convert to grayscale
    img = img.convert('L')
    
    # Increase contrast
    enhancer = ImageEnhance.Contrast(img)
    img = enhancer.enhance(2.0)
    
    # Sharpen the image
    img = img.filter(ImageFilter.SHARPEN)
    
    # Apply adaptive thresholding via simple binarization
    # This helps separate handwriting from background
    threshold = 140
    img = img.point(lambda p: 255 if p > threshold else 0)
    
    # Convert back to RGB for Tesseract
    img = img.convert('RGB')
    
    return img


def _ocr_with_tesseract(img: Image.Image, preprocess: bool = True) -> str:
    """
    Run Tesseract OCR with optimized settings for handwriting.
    """
    if preprocess:
        img = _preprocess_image_for_ocr(img)
    
    # Tesseract config for better handwriting recognition
    # --psm 6: Assume a single uniform block of text
    # --oem 3: Use LSTM neural network mode
    custom_config = r'--oem 3 --psm 6 -c preserve_interword_spaces=1'
    
    try:
        text = pytesseract.image_to_string(img, config=custom_config)
        return text
    except Exception as e:
        print(f"  ⚠ Tesseract OCR failed: {e}")
        return ""


def _ocr_with_google_vision(img: Image.Image) -> str:
    """
    Use Google Cloud Vision API for superior handwriting recognition.
    Uses service account JSON file for authentication.
    """
    import io
    
    # Path to service account JSON file
    credentials_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "still-function-374821-09cf417bcda8.json"
    )
    
    if not os.path.exists(credentials_path):
        print("  ⚠ Google Cloud Vision credentials not found")
        return ""
    
    try:
        from google.cloud import vision
        from google.oauth2 import service_account
        
        # Load credentials from service account JSON
        credentials = service_account.Credentials.from_service_account_file(
            credentials_path,
            scopes=['https://www.googleapis.com/auth/cloud-vision']
        )
        
        # Create Vision API client
        client = vision.ImageAnnotatorClient(credentials=credentials)
        
        # Convert PIL Image to bytes
        buffer = io.BytesIO()
        img.save(buffer, format='PNG')
        content = buffer.getvalue()
        
        # Create Vision API image object
        image = vision.Image(content=content)
        
        # Use DOCUMENT_TEXT_DETECTION for better handwriting recognition
        response = client.document_text_detection(image=image)
        
        if response.error.message:
            print(f"  ⚠ Vision API error: {response.error.message}")
            return ""
        
        if response.full_text_annotation:
            return response.full_text_annotation.text
        
        return ""
        
    except ImportError:
        print("  ⚠ google-cloud-vision not installed, using Tesseract fallback")
        return ""
    except Exception as e:
        print(f"  ⚠ Google Vision API failed: {e}")
        return ""


def extract_text_from_pdf(file_path: str) -> str:
    """Extract text from a PDF. Falls back to OCR if little text is found."""
    text = ""
    try:
        doc = fitz.open(file_path)
        for page in doc:
            text += page.get_text()
        doc.close()
    except Exception:
        pass

    # If the PDF is scanned / image-based, OCR it
    if len(text.strip()) < 50:
        text = _ocr_pdf(file_path)

    return _clean(text)


def _ocr_pdf(file_path: str) -> str:
    """OCR every page of a PDF as an image with enhanced processing."""
    text_parts = []
    try:
        doc = fitz.open(file_path)
        for page_num, page in enumerate(doc):
            # Higher DPI for better handwriting recognition
            pix = page.get_pixmap(dpi=300)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            
            # Try Google Vision first (better for handwriting), fallback to Tesseract
            page_text = _ocr_with_google_vision(img)
            if not page_text or len(page_text.strip()) < 10:
                page_text = _ocr_with_tesseract(img, preprocess=True)
            
            if page_text:
                text_parts.append(page_text)
                
        doc.close()
    except Exception as e:
        print(f"  ⚠ PDF OCR failed: {e}")
    return "\n".join(text_parts)


def extract_text_from_docx(file_path: str) -> str:
    """Extract text from a DOCX file."""
    try:
        doc = DocxDocument(file_path)
        return _clean("\n".join(p.text for p in doc.paragraphs))
    except Exception:
        return ""


def extract_text_from_image(file_path: str) -> str:
    """OCR an image file (jpg, png, etc.) with enhanced processing for handwriting."""
    try:
        img = Image.open(file_path)
        
        # Try Google Vision first (much better for handwriting)
        text = _ocr_with_google_vision(img)
        
        # Fallback to enhanced Tesseract
        if not text or len(text.strip()) < 10:
            text = _ocr_with_tesseract(img, preprocess=True)
        
        return _clean(text)
    except Exception as e:
        print(f"  ⚠ Image OCR failed: {e}")
        return ""


def extract_text(file_path: str) -> str:
    """Dispatch to the correct extractor based on file extension."""
    ext = Path(file_path).suffix.lower()
    if ext == ".pdf":
        return extract_text_from_pdf(file_path)
    elif ext in (".docx", ".doc"):
        return extract_text_from_docx(file_path)
    elif ext in (".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".webp"):
        return extract_text_from_image(file_path)
    else:
        # Try reading as plain text
        try:
            return _clean(Path(file_path).read_text(errors="ignore"))
        except Exception:
            return ""


def _clean(text: str) -> str:
    """Normalise whitespace."""
    return re.sub(r"\s+", " ", text).strip()


# ═══════════════════════════════════════════════════════════════════════════════
#  Downloading submissions from Google Classroom / Drive
# ═══════════════════════════════════════════════════════════════════════════════

def download_submissions(credentials, course_id: str, coursework_id: str):
    """
    Download all student submission attachments one-by-one.
    Uses direct HTTP requests with the OAuth bearer token instead of the
    Drive API client, so the Drive API does NOT need to be enabled.
    Returns: {user_id: {"name": str, "text": str, "files": [{path,name,url}]}}
    """
    import requests as req

    classroom = build("classroom", "v1", credentials=credentials)

    # Refresh token if needed
    if credentials.expired and credentials.refresh_token:
        from google.auth.transport.requests import Request
        credentials.refresh(Request())

    token = credentials.token

    # 1. Get student roster for name lookup
    students_map = {}
    try:
        resp = classroom.courses().students().list(
            courseId=course_id, pageSize=100
        ).execute()
        for s in resp.get("students", []):
            profile = s.get("profile", {})
            name_obj = profile.get("name", {})
            students_map[s.get("userId", "")] = name_obj.get("fullName", "Unknown")
    except Exception:
        pass

    # 2. List all submissions
    resp = classroom.courses().courseWork().studentSubmissions().list(
        courseId=course_id,
        courseWorkId=coursework_id,
        pageSize=100,
    ).execute()

    submissions = resp.get("studentSubmissions", [])

    # Save to static/uploads so files are web-accessible
    upload_dir = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "static", "uploads", f"copycheck_{coursework_id}"
    )
    # Create directory if it doesn't exist (don't delete existing files)
    os.makedirs(upload_dir, exist_ok=True)

    # Load cache
    try:
        from database import get_cached_submissions, upsert_submission
        cached_data = get_cached_submissions(course_id, coursework_id)
    except Exception:
        cached_data = {}

    results = {}

    for sub in submissions:
        user_id = sub.get("userId")
        sub_id = sub.get("id")
        if not user_id:
            continue
        
        student_name = students_map.get(user_id, f"Student_{user_id[:6]}")
        state = sub.get("state", "")

        # Only process turned-in or returned submissions
        if state not in ("TURNED_IN", "RETURNED", "RECLAIMED_BY_STUDENT"):
            continue
        
        # Check if cached AND files still exist on disk
        if sub_id in cached_data:
            cached_entry = cached_data[sub_id]
            files_exist = True
            
            # Verify cached files still exist on disk
            for f in cached_entry.get("files", []):
                file_path = f.get("path", "")
                if file_path and not os.path.exists(file_path):
                    files_exist = False
                    break
            
            if files_exist and cached_entry.get("text"):
                # print(f"  ⚡ Using cached data for {cached_entry['name']}")
                results[user_id] = cached_entry
                continue
            else:
                print(f"  🔄 Cache invalid for {student_name}, re-downloading...")
           
        print(f"  ⬇ Downloading for {student_name}...")

        attachments = sub.get("assignmentSubmission", {}).get("attachments", [])
        downloaded_files = []
        all_text = []

        for att in attachments:
            if "driveFile" in att:
                drive_file = att["driveFile"]
                file_id = drive_file.get("id", "")
                title = drive_file.get("title", "file")

                try:
                    file_path = _download_file_direct(
                        token, file_id, title, upload_dir, user_id
                    )
                    if file_path:
                        downloaded_files.append({
                            "path": file_path,
                            "name": title,
                            "url": "/static/uploads/copycheck_{}/{}".format(
                                coursework_id, os.path.basename(file_path)
                            ),
                        })
                        
                        text = extract_text(file_path)
                        if text:
                            all_text.append(text)
                except Exception as e:
                    print(f"  ⚠ Failed to download {title}: {e}")

        # Always add to results even if empty text, to prevent re-downloading
        full_text = "\n\n".join(all_text)
        
        submission_record = {
            "name": student_name,
            "text": full_text,
            "files": downloaded_files,
        }
        results[user_id] = submission_record

        # Update cache
        try:
            upsert_submission({
                "id": sub_id,
                "courseId": course_id,
                "courseWorkId": coursework_id,
                "userId": user_id,
                "name": student_name,
                "text": full_text,
                "files": downloaded_files
            })
        except Exception as e:
            print(f"  ⚠ Failed to cache {student_name}: {e}")

    return results


def _download_file_direct(token: str, file_id: str, title: str,
                          dest_dir: str, user_id: str) -> str | None:
    """
    Download a single file using the Drive API with a bearer token.
    Requires the Drive API to be enabled in the Cloud Console.
    """
    import requests as req

    headers = {"Authorization": f"Bearer {token}"}
    safe_name = re.sub(r'[^\w\-.]', '_', title)
    file_path = os.path.join(dest_dir, f"{user_id}_{safe_name}")

    # Ensure the file has an extension
    if not Path(file_path).suffix:
        file_path += ".pdf"

    # Download via googleapis (requires Drive API enabled)
    api_url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
    resp = req.get(api_url, headers=headers)

    if resp.status_code == 200:
        with open(file_path, "wb") as f:
            f.write(resp.content)
        return file_path

    print(f"    Download failed (HTTP {resp.status_code}): {resp.text[:200]}")
    return None


# ═══════════════════════════════════════════════════════════════════════════════
#  Cosine similarity
# ═══════════════════════════════════════════════════════════════════════════════

def compute_similarity(submissions_data: dict, threshold: float = 0.3):
    """
    Compute pairwise cosine similarity using TF-IDF.

    Args:
        submissions_data: {user_id: {"name": str, "text": str, ...}}
        threshold: minimum similarity score to include in results

    Returns:
        List of dicts sorted by similarity (highest first):
        [{"student_a": name, "student_b": name,
          "id_a": uid, "id_b": uid,
          "similarity": float(0-100), "text_a": str, "text_b": str}, ...]
    """
    if len(submissions_data) < 2:
        return []

    user_ids = list(submissions_data.keys())
    texts = [submissions_data[uid]["text"] for uid in user_ids]
    names = [submissions_data[uid]["name"] for uid in user_ids]

    # TF-IDF vectorisation
    vectorizer = TfidfVectorizer(
        stop_words="english",
        max_features=5000,
        ngram_range=(1, 3),  # unigrams + bigrams + trigrams for semantic coverage
    )

    try:
        tfidf_matrix = vectorizer.fit_transform(texts)
    except ValueError:
        # All documents are empty after stop word removal
        return []

    # Pairwise cosine similarity
    sim_matrix = cosine_similarity(tfidf_matrix)

    # Extract pairs above threshold
    results = []
    for i in range(len(user_ids)):
        for j in range(i + 1, len(user_ids)):
            score = float(sim_matrix[i][j])
            if score >= threshold:
                results.append({
                    "student_a": names[i],
                    "student_b": names[j],
                    "id_a": user_ids[i],
                    "id_b": user_ids[j],
                    "similarity": round(score * 100, 1),
                    "text_a_preview": texts[i][:500],
                    "text_b_preview": texts[j][:500],
                })

    results.sort(key=lambda r: r["similarity"], reverse=True)
    return results


# ═══════════════════════════════════════════════════════════════════════════════
#  Main orchestrator
# ═══════════════════════════════════════════════════════════════════════════════

def run_copy_check(credentials, course_id: str, coursework_id: str,
                   threshold: float = 0.3):
    """
    Full pipeline: download → extract text → compute similarity.
    Returns (results_list, stats_dict, submissions_info).
    """
    # Step 1: Download & extract
    submissions_data = download_submissions(credentials, course_id, coursework_id)

    stats = {
        "total_submissions": len(submissions_data),
        "processed": len([v for v in submissions_data.values() if v["text"]]),
        "empty": len([v for v in submissions_data.values() if not v["text"]]),
    }

    # Step 2: Compute similarity
    results = compute_similarity(submissions_data, threshold=threshold)

    stats["pairs_checked"] = (
        stats["total_submissions"] * (stats["total_submissions"] - 1) // 2
    )
    stats["flagged_pairs"] = len(results)

    # Step 3: Build per-student info for the viewer
    submissions_info = []
    for uid, data in submissions_data.items():
        submissions_info.append({
            "user_id": uid,
            "name": data["name"],
            "text": data["text"],
            "files": data["files"],
        })
    submissions_info.sort(key=lambda s: s["name"])

    return results, stats, submissions_info
