# 🎓 AI Classroom Assistant

A comprehensive, AI-powered toolkit designed to help educators manage assessments, detect academic dishonesty, and generate personalized study resources. This application integrates deeply with **Google Classroom** to streamline the workflow for teachers and students.

## 🚀 Key Features

### 1. 🕵️‍♂️ Intelligent Copy Detection (Anti-Plagiarism)
Detects potential copying between student submissions by analyzing text similarity.

*   **How it works:**
    *   **Data Ingestion:** Automatically downloads all student submissions (PDFs, DOCX, Images) from a Google Classroom assignment.
    *   **Robust Extraction:** Uses `PyMuPDF (fitz)` for digital PDFs and `Tesseract OCR` for scanned documents or images, ensuring even screenshots can be analyzed.
    *   **Analysis:** Converts text into **TF-IDF vectors** (Term Frequency-Inverse Document Frequency) using unigrams, bigrams, and trigrams.
    *   **Comparison:** Calculates the **Cosine Similarity** between every pair of submissions. Pairs with similarity > 30% are flagged for review.
    *   **Privacy:** All processing happens locally; student data is not sent to external AI services for this check.

### 2. 🤖 AI Content Detection
Heuristic-based analysis to flag potentially AI-generated essays.

*   **Technique:**
    *   Analyzes text for statistical anomalies often found in LLM output (e.g., lack of burstiness, highly consistent perplexity - *implementation details based on `ai_detector.py`*).
    *   Provides a probability score and highlights suspicious segments.

### 3. 📝 AI Auto-Grading
Automatically grades student submissions using Google Gemini AI and provides constructive feedback.

*   **How it works:**
    *   **Text Extraction:** Submissions (PDF, DOCX, images) are converted to text using the same robust extraction pipeline as the Copy Detector.
    *   **Contextual Analysis:** Uses **Google Gemini 3 Flash Preview** to analyze submissions against:
        *   Assignment title and description
        *   Optional Answer Key/Rubric (uploaded by teacher)
    *   **Scoring:** Generates a grade (0 to max points) based on:
        *   Content accuracy and completeness
        *   Adherence to assignment requirements
        *   Critical thinking and analysis quality
    *   **Detailed Feedback:** Provides:
        *   Overall feedback summary
        *   Specific strengths identified
        *   Areas for improvement
        *   Confidence score for the AI grade
    *   **Storage:** Grades are cached in SQLite for quick retrieval
    *   **Teacher Control:** Teachers can review AI grades in a modal interface and override if needed

*   **API Endpoints:**
    *   `POST /api/upload-answer-key` - Upload answer key for an assignment
    *   `POST /api/ai-grade` - Grade all submissions for an assignment
    *   `GET /api/get-grades/:courseId/:courseworkId` - Retrieve cached grades

### 4. 📚 AI Study Guide Generator
Automatically creates high-quality, curriclum-aligned study guides from a simple syllabus PDF.

*   **Workflow:**
    *   **Upload:** Teacher or student uploads a course syllabus PDF.
    *   **Extraction:** Text is extracted using the robust engine from the Copy Detector.
    *   **Generative AI:** The text is sent to **Google Gemini 3.0 Flash** with a strictly engineered prompt to act as a curriculum expert.
    *   **Structured Output:** Gemini generates a JSON object containing:
        *   Course Summary
        *   5-7 Key Modules
        *   Curated Resources (Books, Videos, Articles)
        *   Practice Questions
    *   **Compilation:** The JSON is rendered into a professional, download-ready PDF using `FPDF`.

### 4. 🏫 Google Classroom Integration: 
Seamlessly connects with your Google Classroom courses.

*   **OAuth 2.0:** Securely authenticates users using Google Sign-In.
*   **API Usage:** Fetches course lists, rosters, and assignment submissions directly from Google's servers.

---

## 🛠️ Technical Architecture

### Backend
*   **Framework:** Flask (Python)
*   **AI Engine:** Google Generative AI (`google-generativeai` SDK)
*   **Vector Analysis:** `scikit-learn` (TF-IDF, Cosine Similarity)
*   **PDF Processing:** `PyMuPDF`, `pypdf`, `FPDF`
*   **OCR:** `pytesseract` (wrapper for Google Tesseract-OCR)
*   **Database:** SQLite (`submissions.db`) for caching metadata.

### Frontend
*   **Templates:** Jinja2 (Serverside rendering)
*   **Styling:** Custom CSS design system (Dark/Light mode capable).
*   **Interactivity:** Vanilla JavaScript for file uploads, progress bars, and dynamic updates.

## 📦 Setup & Installation

1.  **Prerequisites:**
    *   Python 3.10+
    *   Tesseract OCR installed (`sudo apt install tesseract-ocr` or equivalent)
    *   Google Cloud Project with Classroom & Drive APIs enabled.

2.  **Environment Variables (`.env`):**
    ```bash
    GOOGLE_CLIENT_ID=...           # OAuth Client ID
    GOOGLE_CLIENT_SECRET=...       # OAuth Client Secret
    GOOGLE_REDIRECT_URI=...        # OAuth Callback URL
    GOOGLE_CLASSROOM_API_KEY=...   # Google Gemini API Key (for AI Grading & Study Guide)
    HF_API_TOKEN=...               # HuggingFace API Token (for AI Content Detection)
    FLASK_SECRET_KEY=...           # Flask session secret
    ```

3.  **Run:**
    ```bash
    pip install -r requirements.txt
    python app.py
    ```
    Access at `http://localhost:5000`

---

## 🔍 Detailed Technique: Copy Detection Pipeline

```mermaid
graph TD
    A[Download Submission] --> B{File Type?}
    B -->|PDF| C[PyMuPDF Extract]
    B -->|Image/Scan| D[Tesseract OCR]
    B -->|DOCX| E[python-docx]
    C --> F[Normalize Text]
    D --> F
    E --> F
    F --> G[TF-IDF Vectorizer]
    G --> H[Cosine Similarity Matrix]
    H --> I[Flag Pairs > 30%]
```

## 🧠 Detailed Technique: Resource Generation

1.  **Prompt Engineering:** We use a "Role-Playing" system prompt (*"Act as a curriculum expert..."*) combined with "Few-Shot" formatting instructions to force Gemini to output strictly valid JSON.
2.  **Fallback Logic:**
    *   **Primary:** Try to parse Gemini output as JSON object.
    *   **Secondary:** If Gemini returns a JSON List (common hallucination), automatically wrap it in a parent dictionary.
    *   **Rate Limits:** Exponential backoff retry logic handles API quotas (429 errors).
