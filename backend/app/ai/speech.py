"""Speech-to-text and text-to-speech via Sarvam AI (Indian languages + Hinglish).

NOTE: endpoint paths, field names and model ids follow Sarvam's public REST API
as of writing; confirm them against https://docs.sarvam.ai before going live,
and adjust SARVAM_* settings rather than code where possible.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import httpx

from app.config import get_settings

SUPPORTED_LANGUAGES = {"en-IN", "hi-IN", "ta-IN", "te-IN", "kn-IN", "ml-IN", "bn-IN", "mr-IN"}


@dataclass
class Transcript:
    text: str
    language: str  # BCP-47, e.g. hi-IN


class SpeechProvider(Protocol):
    def transcribe(self, audio: bytes, filename: str, language_hint: str | None) -> Transcript: ...
    def synthesize(self, text: str, language: str) -> str: ...  # base64 WAV


class SarvamSpeech:
    def __init__(self, api_key: str, base_url: str, stt_model: str, tts_model: str,
                 client: httpx.Client | None = None) -> None:
        self._headers = {"api-subscription-key": api_key}
        self._base = base_url.rstrip("/")
        self._stt_model = stt_model
        self._tts_model = tts_model
        self._http = client or httpx.Client(timeout=20)

    def transcribe(self, audio: bytes, filename: str, language_hint: str | None) -> Transcript:
        data = {"model": self._stt_model,
                "language_code": language_hint if language_hint in SUPPORTED_LANGUAGES else "unknown"}
        r = self._http.post(f"{self._base}/speech-to-text", headers=self._headers,
                            data=data, files={"file": (filename, audio)})
        r.raise_for_status()
        body = r.json()
        lang = body.get("language_code") or language_hint or "en-IN"
        return Transcript(body.get("transcript", "").strip(), lang)

    def synthesize(self, text: str, language: str) -> str:
        target = language if language in SUPPORTED_LANGUAGES else "en-IN"
        r = self._http.post(f"{self._base}/text-to-speech", headers=self._headers,
                            json={"text": text, "target_language_code": target,
                                  "model": self._tts_model})
        r.raise_for_status()
        audios = r.json().get("audios") or [""]
        return audios[0]


def get_speech_provider() -> SpeechProvider | None:
    s = get_settings()
    if not s.sarvam_api_key:
        return None
    return SarvamSpeech(s.sarvam_api_key, s.sarvam_base_url, s.sarvam_stt_model, s.sarvam_tts_model)
