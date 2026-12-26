"""Derive LLM use-case / modality from endpoint + model metadata (no prompt bodies)."""

import re

from psycopg import sql

# Stable labels used in Finance, Spend, and Calls filters.
USE_CASES = (
    "text_generation",
    "voice_call",
    "image_generation",
    "video_generation",
    "embedding",
    "other",
)

USE_CASE_LABELS = {
    "text_generation": "Text generation",
    "voice_call": "Voice / audio",
    "image_generation": "Image generation",
    "video_generation": "Video generation",
    "embedding": "Embeddings",
    "other": "Other",
}

# Postgres expression over requests rows. Keep in sync with classify_use_case().
USE_CASE_SQL = sql.SQL("""CASE
  WHEN endpoint ~* '/(audio|realtime|speech|tts)'
    OR coalesce(served_model, requested_model) ~* '(whisper|tts|gpt-4o-audio|gpt-4o-realtime|realtime|speech)'
    OR coalesce(served_model, requested_model) ~* '(^|[^a-z])audio([^a-z]|$)'
    THEN 'voice_call'
  WHEN endpoint ~* '/images'
    OR coalesce(served_model, requested_model) ~* '(dall-e|gpt-image|imagen|flux|stable-diffusion|firefly)'
    THEN 'image_generation'
  WHEN endpoint ~* '/videos'
    OR coalesce(served_model, requested_model) ~* '(sora|veo|runway|kling|luma)'
    THEN 'video_generation'
  WHEN endpoint ~* '/embeddings'
    OR coalesce(served_model, requested_model) ~* '(embedding|text-embedding|voyage)'
    THEN 'embedding'
  WHEN endpoint ~* '/(chat/completions|responses|messages)'
    OR coalesce(served_model, requested_model) IS NOT NULL
    THEN 'text_generation'
  ELSE 'other'
END""")


def classify_use_case(endpoint="", model=""):
    """Python mirror of USE_CASE_SQL for insights."""
    endpoint = (endpoint or "").lower()
    model = (model or "").lower()
    if re.search(r"/(audio|realtime|speech|tts)", endpoint) or re.search(
        r"(whisper|tts|gpt-4o-audio|gpt-4o-realtime|realtime|speech)", model,
    ) or re.search(r"(^|[^a-z])audio([^a-z]|$)", model):
        return "voice_call"
    if re.search(r"/images", endpoint) or re.search(
        r"(dall-e|gpt-image|imagen|flux|stable-diffusion|firefly)", model,
    ):
        return "image_generation"
    if re.search(r"/videos", endpoint) or re.search(r"(sora|veo|runway|kling|luma)", model):
        return "video_generation"
    if re.search(r"/embeddings", endpoint) or re.search(r"(embedding|text-embedding|voyage)", model):
        return "embedding"
    if re.search(r"/(chat/completions|responses|messages)", endpoint) or model:
        return "text_generation"
    return "other"
