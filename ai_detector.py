"""
AI Content Detection Engine
────────────────────────────
Two-stage pipeline:
  1. Extract important sections from the document using extractive summarization
  2. Pass up to 5 key chunks through the AI detector model
"""

import os
import re
import time
import math
from collections import Counter

import requests as req

# ═══════════════════════════════════════════════════════════════════════════════
#  HuggingFace Inference API
# ═══════════════════════════════════════════════════════════════════════════════

HF_MODEL = "Hello-SimpleAI/chatgpt-detector-roberta"
HF_API_URL = f"https://router.huggingface.co/hf-inference/models/{HF_MODEL}"

MAX_CHUNKS = 10          # analyse at most 5 chunks per document
CHUNK_WORDS = 120       # words per chunk (stays under 512 tokens)


# ═══════════════════════════════════════════════════════════════════════════════
#  Stage 1 — Extractive importance scoring
# ═══════════════════════════════════════════════════════════════════════════════

# Common filler / boilerplate words to deprioritise
_STOP_WORDS = set(
    "the a an is are was were be been being have has had do does did "
    "will would shall should may might can could of in to for on with "
    "at by from as into about between through this that these those it "
    "its i we you he she they me him her us them my our your his their "
    "and or but not no nor so yet also very much more most some any all".split()
)


def _split_sentences(text: str) -> list[str]:
    """Split text into sentences using basic rules."""
    # Split on period/question/exclamation followed by space + capital letter
    sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z])', text)
    # Also split on newlines that look like paragraph breaks
    result = []
    for s in sentences:
        parts = re.split(r'\n\s*\n', s)
        result.extend(parts)
    return [s.strip() for s in result if len(s.strip().split()) >= 5]


def _score_sentence(sentence: str, word_freq: dict, position: float,
                    total_sentences: int) -> float:
    """
    Score a sentence by importance using multiple signals:
      - Word frequency (TF): content-rich sentences score higher
      - Position bonus: intro and conclusion sentences get a boost
      - Length sweet spot: 10-40 word sentences score best
      - Content indicators: presence of claims, opinions, arguments
    """
    words = [w.lower() for w in re.findall(r'\w+', sentence)]
    if not words:
        return 0.0

    # 1. TF score: average frequency of non-stop words
    content_words = [w for w in words if w not in _STOP_WORDS]
    if content_words:
        tf_score = sum(word_freq.get(w, 0) for w in content_words) / len(content_words)
    else:
        tf_score = 0.0

    # 2. Position bonus (first 15% and last 15% of document)
    pos_bonus = 0.0
    if position < 0.15 or position > 0.85:
        pos_bonus = 1.5

    # 3. Length factor (sweet spot 10-40 words)
    length = len(words)
    if 10 <= length <= 40:
        len_factor = 1.0
    elif length < 10:
        len_factor = 0.4
    else:
        len_factor = 0.7

    # 4. Content indicators (claims, analysis, personal voice)
    indicators = ["therefore", "however", "although", "because", "conclude",
                  "suggest", "argue", "believe", "result", "significant",
                  "important", "demonstrate", "analysis", "finding", "evidence",
                  "propose", "hypothesis", "methodology", "furthermore"]
    indicator_bonus = sum(0.3 for w in words if w in indicators)

    return tf_score + pos_bonus + len_factor + min(indicator_bonus, 1.5)


def extract_important_sections(text: str, max_chunks: int = MAX_CHUNKS,
                                chunk_words: int = CHUNK_WORDS) -> list[str]:
    """
    Stage 1: Extract the most important sections of a document.
    Returns up to `max_chunks` text chunks, each ≤ chunk_words long.
    """
    if not text or len(text.split()) < 20:
        return [text] if text else []

    sentences = _split_sentences(text)
    if not sentences:
        return [text[:chunk_words * 6]]  # fallback: just take the start

    # Build word frequency map (for TF scoring)
    all_words = [w.lower() for w in re.findall(r'\w+', text) if w.lower() not in _STOP_WORDS]
    word_freq = Counter(all_words)
    max_freq = max(word_freq.values()) if word_freq else 1
    word_freq = {w: c / max_freq for w, c in word_freq.items()}

    # Score each sentence
    scored = []
    for i, sent in enumerate(sentences):
        position = i / max(len(sentences) - 1, 1)
        score = _score_sentence(sent, word_freq, position, len(sentences))
        scored.append((score, i, sent))  # keep original order index

    # Sort by score descending, then pick top sentences
    scored.sort(key=lambda x: x[0], reverse=True)

    # How many sentences can we fit in max_chunks * chunk_words?
    target_words = max_chunks * chunk_words
    selected = []
    current_words = 0

    for score, idx, sent in scored:
        sent_words = len(sent.split())
        if current_words + sent_words <= target_words:
            selected.append((idx, sent))
            current_words += sent_words
        if current_words >= target_words:
            break

    # Re-order selected sentences by their original document position
    selected.sort(key=lambda x: x[0])

    # Group selected sentences into chunks of chunk_words
    chunks = []
    current_chunk = []
    current_len = 0

    for _, sent in selected:
        sent_words = len(sent.split())
        if current_len + sent_words > chunk_words and current_chunk:
            chunks.append(" ".join(current_chunk))
            current_chunk = [sent]
            current_len = sent_words
        else:
            current_chunk.append(sent)
            current_len += sent_words

    if current_chunk:
        chunks.append(" ".join(current_chunk))

    return chunks[:max_chunks]


# ═══════════════════════════════════════════════════════════════════════════════
#  Stage 2 — AI detection via HuggingFace API
# ═══════════════════════════════════════════════════════════════════════════════

def detect_ai_text(text: str, hf_token: str) -> dict:
    """
    Full two-stage pipeline:
      1. Extract important sections
      2. Run AI detection on up to 5 chunks
    """
    if not text or len(text.split()) < 10:
        return {
            "ai_score": 0.0,
            "verdict": "Too Short",
            "chunks_analyzed": 0,
            "chunk_scores": [],
        }

    # Stage 1: Extract important sections
    chunks = extract_important_sections(text, max_chunks=MAX_CHUNKS,
                                         chunk_words=CHUNK_WORDS)
    print(f"    📋 Extracted {len(chunks)} important chunks from {len(text.split())} words")

    # Stage 2: Run AI detection
    chunk_scores = []
    for chunk in chunks:
        score = _query_model(chunk, hf_token)
        if score is not None:
            chunk_scores.append(score)

    if not chunk_scores:
        return {
            "ai_score": 0.0,
            "verdict": "Error",
            "chunks_analyzed": 0,
            "chunk_scores": [],
        }

    avg_score = sum(chunk_scores) / len(chunk_scores)
    max_score = max(chunk_scores)

    # If any chunk scores ≥85%, boost the overall score and override verdict
    if max_score >= 85:
        ai_score = max_score * 0.6 + avg_score * 0.4  # weighted toward max
        verdict = "Likely AI"
    elif avg_score >= 70:
        ai_score = avg_score
        verdict = "Likely AI"
    elif avg_score >= 40:
        ai_score = avg_score
        verdict = "Possibly AI"
    else:
        ai_score = avg_score
        verdict = "Likely Human"

    return {
        "ai_score": round(ai_score, 1),
        "verdict": verdict,
        "chunks_analyzed": len(chunk_scores),
        "chunk_scores": [round(s, 1) for s in chunk_scores],
    }


def _query_model(text: str, hf_token: str, retries: int = 3) -> float | None:
    """
    Send a single text chunk to the HuggingFace Inference API.
    Returns AI probability as 0-100, or None on failure.
    """
    headers = {"Authorization": f"Bearer {hf_token}"}
    payload = {
        "inputs": text,
        "parameters": {"truncation": True},
    }

    for attempt in range(retries):
        try:
            resp = req.post(HF_API_URL, headers=headers, json=payload, timeout=60)

            if resp.status_code == 503:
                wait = resp.json().get("estimated_time", 20)
                print(f"    ⏳ Model loading, waiting {wait:.0f}s...")
                time.sleep(min(wait, 30))
                continue

            if resp.status_code == 429:
                print("    ⏳ Rate limited, waiting 5s...")
                time.sleep(5)
                continue

            if resp.status_code != 200:
                print(f"    ⚠ HF API error ({resp.status_code}): {resp.text[:200]}")
                return None

            result = resp.json()
            return _parse_score(result)

        except Exception as e:
            print(f"    ⚠ HF request failed: {e}")
            if attempt < retries - 1:
                time.sleep(2)

    return None


def _parse_score(result) -> float:
    """
    Parse the classification output from HuggingFace.
    Returns AI probability as 0-100.
    """
    try:
        # Result: [[{"label": "ChatGPT", "score": 0.75}, {"label": "Human", "score": 0.25}]]
        if isinstance(result, list) and len(result) > 0:
            classifications = result[0] if isinstance(result[0], list) else result

            for item in classifications:
                label = item.get("label", "").lower()
                score = item.get("score", 0.0)

                if label in ("ai", "chatgpt", "machine", "generated",
                             "ai-generated", "label_1", "fake", "1"):
                    return score * 100

            # If no AI label found, return complement of human score
            for item in classifications:
                label = item.get("label", "").lower()
                score = item.get("score", 0.0)
                if label in ("human", "real", "human-written",
                             "label_0", "0"):
                    return (1 - score) * 100

        return 0.0
    except Exception:
        return 0.0


# ═══════════════════════════════════════════════════════════════════════════════
#  Main orchestrator
# ═══════════════════════════════════════════════════════════════════════════════

def run_ai_detection(credentials, course_id: str, coursework_id: str,
                     hf_token: str):
    """
    Full pipeline: download submissions → extract important text → detect AI.
    Returns (results_list, stats_dict).
    """
    from copy_detector import download_submissions

    submissions_data = download_submissions(credentials, course_id, coursework_id)

    results = []
    flagged = 0

    for uid, data in submissions_data.items():
        text = data.get("text", "")
        name = data.get("name", "Unknown")
        files = data.get("files", [])

        print(f"  🔍 Analyzing {name}...")
        detection = detect_ai_text(text, hf_token)

        if detection["ai_score"] >= 40:
            flagged += 1

        results.append({
            "user_id": uid,
            "name": name,
            "ai_score": detection["ai_score"],
            "verdict": detection["verdict"],
            "chunks_analyzed": detection["chunks_analyzed"],
            "chunk_scores": detection["chunk_scores"],
            "text_preview": text[:800] if text else "",
            "text_full": text,
            "files": files,
        })

    results.sort(key=lambda r: r["ai_score"], reverse=True)

    stats = {
        "total_submissions": len(submissions_data),
        "processed": len(results),
        "flagged": flagged,
    }

    return results, stats
