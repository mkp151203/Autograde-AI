"""
AI-Enhanced Curriculum Resource Generator (Gemini-Powered)
─────────────────────────────────────────────────────────────
1. Extracts text from curriculum PDF or accepts custom topic queries
2. Uses Google Gemini to generate comprehensive study resources with real URLs
3. Compiles a professional PDF study guide with embedded links
"""

import os
import time
import json
import logging
import re
from fpdf import FPDF
import google.generativeai as genai

# Import robust extraction from copy_detector
try:
    from copy_detector import extract_text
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


def generate_resources_from_query(query: str, api_key: str) -> dict:
    """
    Generate resources based on a custom topic query.
    Returns: JSON dict with course info and modules.
    """
    if not query:
        return {}

    try:
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel(GEMINI_MODEL)

        prompt = f"""
        Act as an expert educational resource curator.
        
        For the topic: "{query}"
        
        Find and recommend the BEST real educational resources.
        
        Output strictly valid JSON with this structure:
        {{
            "course_name": "Topic Title",
            "summary": "2-3 sentence overview of what will be covered.",
            "thumbnail": "A relevant emoji or suggest a topic keyword for image search",
            "modules": [
                {{
                    "title": "Module Name",
                    "description": "What this covers...",
                    "resources": [
                        {{
                            "type": "Video",
                            "title": "Descriptive Video Title",
                            "url": "https://www.youtube.com/results?search_query=topic+keywords",
                            "channel": "Recommended Channel Name"
                        }},
                        {{
                            "type": "Book",
                            "title": "Book Title",
                            "author": "Author Name",
                            "url": "https://www.google.com/search?q=book+title+author&tbm=bks"
                        }},
                        {{
                            "type": "Article",
                            "title": "Article Title",
                            "source": "Website Name",
                            "url": "https://..."
                        }},
                        {{
                            "type": "Course",
                            "title": "Course Title", 
                            "platform": "Coursera/Udemy/Khan Academy",
                            "url": "https://..."
                        }}
                    ]
                }}
            ]
        }}
        
        IMPORTANT:
        - Include 3-5 modules
        - Each module should have 3-5 diverse resources (mix of videos, books, articles, courses) covering most of subtopics
        - For YouTube videos: Use YouTube SEARCH URLs like https://www.youtube.com/results?search_query=topic+name (replace spaces with +)
        - For books: Use Google Books search URLs like https://www.google.com/search?q=book+title&tbm=bks
        - For courses: Use actual course platform URLs (Coursera, Khan Academy, edX, MIT OCW)
        - For articles: Use real article URLs from trusted sources (MDN, W3Schools, official docs, Wikipedia)
        """

        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = model.generate_content(prompt, generation_config={"response_mime_type": "application/json"})
                data = json.loads(response.text)
                
                if isinstance(data, list):
                    return {
                        "course_name": query,
                        "summary": f"Study guide for {query}",
                        "modules": data
                    }
                
                return data
            except Exception as e:
                if "429" in str(e) and attempt < max_retries - 1:
                    wait_time = (2 ** attempt) + 1
                    logger.warning(f"Rate limit hit. Retrying in {wait_time}s...")
                    time.sleep(wait_time)
                else:
                    raise e

    except Exception as e:
        logger.error(f"Gemini generation failed: {e}")
        return {}


def generate_study_guide_content_with_gemini(text: str, api_key: str) -> dict:
    """
    Use Gemini to generate study guide content from syllabus text.
    Returns: JSON dict with 'course_name', 'summary', and 'modules' list.
    """
    if not text:
        return {}

    try:
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel(GEMINI_MODEL)
        
        truncated_text = text[:30000]

        prompt = f"""
        Act as an expert curriculum designer and resource curator.
        
        Analyze this syllabus and create a comprehensive study guide with educational resources.
        
        Output strictly valid JSON with this structure:
        {{
            "course_name": "Inferred Course Title",
            "summary": "Brief 2-3 sentence overview of the course scope.",
            "thumbnail": "A relevant emoji representing the subject",
            "modules": [
                {{
                    "title": "Module 1: Name",
                    "description": "What this module covers...",
                    "resources": [
                        {{
                            "type": "Video",
                            "title": "Descriptive Video Title",
                            "url": "https://www.youtube.com/results?search_query=topic+keywords",
                            "channel": "Recommended Channel Name"
                        }},
                        {{
                            "type": "Book",
                            "title": "Book Title",
                            "author": "Author Name",
                            "url": "https://www.google.com/search?q=book+title+author&tbm=bks"
                        }},
                        {{
                            "type": "Article",
                            "title": "Article Title",
                            "source": "Website",
                            "url": "https://..."
                        }},
                        {{
                            "type": "Course",
                            "title": "Course Title",
                            "platform": "Platform Name",
                            "url": "https://..."
                        }}
                    ]
                }}
            ]
        }}
        
        Select all critical modules based on the syllabus.
        cover all subtopics mentioned in the syllabus, ensuring a comprehensive guide.
        
        IMPORTANT for URLs:
        - For YouTube videos: Use YouTube SEARCH URLs like https://www.youtube.com/results?search_query=topic+name (replace spaces with +)
        - For books: Use Google Books search URLs like https://www.google.com/search?q=book+title&tbm=bks
        - For courses: Use actual course platform URLs (Coursera, Khan Academy, edX, MIT OCW)
        - For articles: Use real article URLs from trusted sources
        
        SYLLABUS TEXT:
        {truncated_text}
        """

        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = model.generate_content(prompt, generation_config={"response_mime_type": "application/json"})
                logger.info(f"Gemini Response: {response.text[:200]}...")
                
                data = json.loads(response.text)
                
                if isinstance(data, list):
                    logger.warning("Gemini returned a LIST. Wrapping in dict.")
                    return {
                        "course_name": "Study Guide (Auto-Generated)",
                        "summary": "Generated study guide from syllabus modules.",
                        "modules": data
                    }
                
                return data
            except Exception as e:
                if "429" in str(e) and attempt < max_retries - 1:
                    wait_time = (2 ** attempt) + 1
                    logger.warning(f"Rate limit hit. Retrying in {wait_time}s...")
                    time.sleep(wait_time)
                else:
                    raise e

    except Exception as e:
        logger.error(f"Gemini generation failed: {e}")
        return {}


class EnhancedPDF(FPDF):
    """Enhanced PDF with clickable links and better formatting."""
    
    def __init__(self):
        super().__init__()
        self.set_auto_page_break(auto=True, margin=15)
    
    def safe_text(self, text):
        if not text:
            return ""
        return str(text).encode('latin-1', 'replace').decode('latin-1')

    def header(self):
        self.set_font('Arial', 'B', 14)
        self.set_text_color(99, 102, 241)  # Indigo
        self.cell(0, 10, self.safe_text('AI-Generated Study Guide'), 0, 1, 'C')
        self.set_draw_color(99, 102, 241)
        self.line(10, 18, 200, 18)
        self.ln(5)

    def footer(self):
        self.set_y(-15)
        self.set_font('Arial', 'I', 8)
        self.set_text_color(128, 128, 128)
        self.cell(0, 10, self.safe_text(f'Page {self.page_no()}/{{nb}} | Generated by AI Classroom'), 0, 0, 'C')
    
    def add_link_cell(self, text, url, font_size=10):
        """Add a clickable link."""
        self.set_font('Arial', 'U', font_size)
        self.set_text_color(37, 99, 235)  # Blue
        if url:
            self.cell(0, 6, self.safe_text(text), 0, 1, link=url)
        else:
            self.set_font('Arial', '', font_size)
            self.set_text_color(0, 0, 0)
            self.cell(0, 6, self.safe_text(text), 0, 1)
        self.set_text_color(0, 0, 0)


def generate_pdf_guide(data: dict, output_path: str):
    """Generate a professional PDF study guide with clickable links."""
    if not isinstance(data, dict):
        if isinstance(data, list):
            data = {"course_name": "Study Guide", "modules": data}
        else:
            logger.error(f"Invalid data format: {type(data)}")
            return

    pdf = EnhancedPDF()
    pdf.alias_nb_pages()
    pdf.add_page()
    
    st = pdf.safe_text
    
    # Course Title
    pdf.set_font("Arial", "B", 24)
    pdf.set_text_color(17, 24, 39)
    pdf.multi_cell(0, 12, st(data.get("course_name", "Study Guide")), align='C')
    pdf.ln(3)
    
    # Summary
    pdf.set_font("Arial", "I", 11)
    pdf.set_text_color(107, 114, 128)
    pdf.multi_cell(0, 7, st(data.get("summary", "")), align='C')
    pdf.ln(10)
    
    # Table of Contents
    pdf.set_font("Arial", "B", 14)
    pdf.set_text_color(17, 24, 39)
    pdf.cell(0, 10, "Table of Contents", 0, 1)
    pdf.set_font("Arial", "", 10)
    pdf.set_text_color(75, 85, 99)
    
    modules = data.get("modules", [])
    for i, mod in enumerate(modules, 1):
        pdf.cell(0, 6, st(f"  {i}. {mod.get('title', 'Module')}"), 0, 1)
    pdf.ln(10)
    
    # Modules
    for mod_idx, mod in enumerate(modules, 1):
        # Module Header
        pdf.set_fill_color(243, 244, 246)
        pdf.set_font("Arial", "B", 14)
        pdf.set_text_color(17, 24, 39)
        pdf.cell(0, 10, st(f"{mod_idx}. {mod.get('title', 'Module')}"), 0, 1, fill=True)
        pdf.ln(2)
        
        # Description
        pdf.set_font("Arial", "", 10)
        pdf.set_text_color(55, 65, 81)
        pdf.multi_cell(0, 6, st(mod.get("description", "")))
        pdf.ln(4)
        
        # Resources Section
        resources = mod.get("resources", [])
        if resources:
            pdf.set_font("Arial", "B", 11)
            pdf.set_text_color(16, 185, 129)  # Green
            pdf.cell(0, 8, "Recommended Resources:", 0, 1)
            pdf.ln(2)
            
            for res in resources:
                rtype = res.get("type", "Resource")
                title = res.get("title", "")
                url = res.get("url", "")
                meta = res.get("author") or res.get("channel") or res.get("platform") or res.get("source") or ""
                
                # Resource type icon
                icon = {"Video": "[VIDEO]", "Book": "[BOOK]", "Article": "[ARTICLE]", "Course": "[COURSE]"}.get(rtype, "[*]")
                
                pdf.set_font("Arial", "B", 10)
                pdf.set_text_color(99, 102, 241)
                pdf.cell(18, 6, st(icon), 0, 0)
                
                # Title with link
                if url:
                    pdf.set_font("Arial", "U", 10)
                    pdf.set_text_color(37, 99, 235)
                    pdf.cell(0, 6, st(title), 0, 1, link=url)
                else:
                    pdf.set_font("Arial", "", 10)
                    pdf.set_text_color(0, 0, 0)
                    pdf.cell(0, 6, st(title), 0, 1)
                
                # Meta info
                if meta:
                    pdf.set_font("Arial", "I", 9)
                    pdf.set_text_color(107, 114, 128)
                    pdf.cell(18, 5, "", 0, 0)
                    pdf.cell(0, 5, st(f"by {meta}"), 0, 1)
                
                pdf.ln(1)
            
            pdf.ln(3)
        
        # Separator
        pdf.set_draw_color(229, 231, 235)
        pdf.line(10, pdf.get_y(), 200, pdf.get_y())
        pdf.ln(8)

    try:
        pdf.output(output_path)
        logger.info(f"PDF generated: {output_path}")
    except Exception as e:
        logger.error(f"PDF generation failed: {e}")
        raise e


def generate_resources_pipeline(pdf_path: str, api_key: str, output_path: str) -> dict:
    """
    Full pipeline: PDF -> Gemini -> PDF.
    Returns the generated data for frontend display.
    """
    logger.info(f"Starting pipeline for {pdf_path}")
    
    # 1. Extract text
    text = extract_text(pdf_path)
    if not text:
        logger.error("Empty text extracted")
        raise ValueError("Could not extract text from PDF")

    # 2. Generate content with Gemini
    logger.info("Generating content with Gemini...")
    guide_data = generate_study_guide_content_with_gemini(text, api_key)
    
    if not guide_data:
        raise ValueError("Gemini failed to generate content")

    # 3. Generate PDF
    logger.info("Generating PDF...")
    generate_pdf_guide(guide_data, output_path)
    
    return guide_data


def generate_custom_resources(query: str, api_key: str, output_path: str = None) -> dict:
    """
    Generate resources from a custom query.
    Optionally generates a PDF if output_path is provided.
    Returns the generated data.
    """
    logger.info(f"Generating resources for query: {query}")
    
    # Generate content
    guide_data = generate_resources_from_query(query, api_key)
    
    if not guide_data:
        raise ValueError("Failed to generate resources")
    
    # Optionally generate PDF
    if output_path:
        generate_pdf_guide(guide_data, output_path)
    
    return guide_data
