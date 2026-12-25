import base64
import io
import json
import logging
import re
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

import requests

try:
    import msgpack
except ImportError:
    msgpack = None

from config import (
    FISH_AUDIO_API_KEY,
    FISH_AUDIO_TTS_URL,
    FISH_AUDIO_MODEL,
    NORDROUTER_API_KEY,
    STT_API_URL,
    STT_MODEL,
    HUGGINGFACE_TOKEN,
)

QWEN3_TTS_HOST = "https://qwen-qwen3-tts.hf.space"
QWEN3_TTS_MIRRORS = [
    {
        "name": "qwen3-official-gpu",
        "host": "https://qwen-qwen3-tts.hf.space",
        "endpoint": "generate_voice_clone",
        "mode": "clone_full",
        "model_size": "1.7B",
        "zerogpu": True,
    },
    {
        "name": "qwen3-gpu-katyado",
        "host": "https://katyado-qwen3-tts.hf.space",
        "endpoint": "generate_voice_clone",
        "mode": "clone_full",
        "model_size": "1.7B",
        "zerogpu": True,
    },
    {
        "name": "qwen3-cpu-nagatori",
        "host": "https://nagatori-qwen3-tts-voice-clone.hf.space",
        "endpoint": "generate_speech",
        "mode": "clone_simple",
        "model_size": None,
        "zerogpu": False,
    },
    {
        "name": "qwen3-cpu-ayush",
        "host": "https://ayush77uh-qwen3-tts-api.hf.space",
        "endpoint": "generate_voice_clone",
        "mode": "clone_full",
        "model_size": "0.6B",
        "zerogpu": False,
    },
    {
        "name": "qwen3-gpu-multimodalart",
        "host": "https://multimodalart-qwen3-tts.hf.space",
        "endpoint": "generate_voice_clone",
        "mode": "clone_full",
        "model_size": "1.7B",
        "zerogpu": True,
    },
    {
        "name": "qwen3-gpu-barreler",
        "host": "https://barreler-qwen3-tts.hf.space",
        "endpoint": "generate_voice_clone",
        "mode": "clone_full",
        "model_size": "1.7B",
        "zerogpu": True,
    },
    {
        "name": "qwen3-gpu-hoolatech",
        "host": "https://hoolatech-qwen3-tts.hf.space",
        "endpoint": "generate_voice_clone",
        "mode": "clone_full",
        "model_size": "1.7B",
        "zerogpu": True,
    },
    {
        "name": "qwen3-gpu-tonystark",
        "host": "https://tonystark1234-qwen3-tts.hf.space",
        "endpoint": "generate_voice_clone",
        "mode": "clone_full",
        "model_size": "1.7B",
        "zerogpu": True,
    },
    {
        "name": "qwen3-gpu-israelkw",
        "host": "https://israelkw-qwen3-tts.hf.space",
        "endpoint": "generate_voice_clone",
        "mode": "clone_full",
        "model_size": "1.7B",
        "zerogpu": True,
    },
    {
        "name": "qwen3-gpu-iceyer",
        "host": "https://iceyer-qwen3-tts.hf.space",
        "endpoint": "generate_voice_clone",
        "mode": "clone_full",
        "model_size": "1.7B",
        "zerogpu": True,
    },
]
_ZEROGPU_COOLDOWN_SEC = 900.0
_MIRROR_TIMEOUT_COOLDOWN_SEC = 180.0
_mirror_cooldown_until: dict[str, float] = {}
_fish_audio_cooldown_until: float = 0.0
_tts_lock = threading.Lock()
_VOICES_DIR = Path(__file__).resolve().parent / "voices"
QWEN3_DEFAULT_REF_URL = "https://raw.githubusercontent.com/Aledroc/DanilaTuevBot/main/voices/danila.ogg"
_KNOWN_RAW_VOICES = {
    "danila.ogg": "https://raw.githubusercontent.com/Aledroc/DanilaTuevBot/main/voices/danila.ogg",
    "kirill.ogg": "https://raw.githubusercontent.com/Aledroc/DanilaTuevBot/main/voices/kirill.ogg",
    "Valentin.ogg": "https://raw.githubusercontent.com/Aledroc/DanilaTuevBot/main/voices/Valentin.ogg",
}
_last_tts_call = 0.0
_TTS_MIN_INTERVAL = 0.1


def transcribe_audio(data: bytes, filename: str, mime: str, timeout: int = 60) -> str | None:
    """Transcribe audio with NordRouter's documented multimodal chat endpoint."""
    if not data or not NORDROUTER_API_KEY:
        return None

    audio_format = {
        "audio/ogg": "ogg",
        "audio/opus": "ogg",
        "audio/mpeg": "mp3",
        "audio/mp3": "mp3",
        "audio/wav": "wav",
        "audio/x-wav": "wav",
        "audio/mp4": "m4a",
        "audio/x-m4a": "m4a",
        "audio/flac": "flac",
        "audio/aac": "aac",
    }.get((mime or "").lower())
    if not audio_format:
        audio_format = Path(filename or "").suffix.lower().lstrip(".")
    if audio_format == "oga":
        audio_format = "ogg"
    if audio_format not in {"wav", "mp3", "ogg", "aac", "flac", "m4a"}:
        audio_format = "ogg"

    payload = {
        "model": STT_MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Дословно расшифруй речь в аудио. Автоматически определи язык. "
                        "Верни только текст речи, без пояснений и ответов на её содержание. "
                        "Если речи нет, верни пустой текст."
                    ),
                },
                {
                    "type": "input_audio",
                    "input_audio": {
                        "data": base64.b64encode(data).decode("ascii"),
                        "format": audio_format,
                    },
                },
            ],
        }],
        "temperature": 0,
        "max_tokens": 2048,
    }
    try:
        response = requests.post(
            STT_API_URL,
            headers={
                "Authorization": f"Bearer {NORDROUTER_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
        if response.status_code != 200:
            logging.warning("NordRouter transcription failed: HTTP %s %s", response.status_code, response.text[:300])
            return None

        message = response.json().get("choices", [{}])[0].get("message", {})
        content = message.get("content") or ""
        if isinstance(content, list):
            transcript = " ".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            ).strip()
        else:
            transcript = str(content).strip()
        return transcript or None
    except Exception:
        logging.exception("NordRouter transcription request failed")
        return None


_CHUNK_MAX_CHARS = 1000

# Precomputed Ogg CRC32 table
_OGG_CRC_LOOKUP = []
for _i in range(256):
    _r = _i << 24
    for _ in range(8):
        if _r & 0x80000000:
            _r = ((_r << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
        else:
            _r = (_r << 1) & 0xFFFFFFFF
    _OGG_CRC_LOOKUP.append(_r)


def _ogg_crc(page_bytes: bytearray | bytes) -> int:
    crc = 0
    for b in page_bytes:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _OGG_CRC_LOOKUP[((crc >> 24) & 0xFF) ^ b]
    return crc


def _parse_ogg_pages(data: bytes) -> list[dict]:
    import struct
    pos = 0
    pages = []
    while pos < len(data):
        if data[pos:pos+4] != b"OggS":
            break
        header_type = data[pos+5]
        granule = struct.unpack("<q", data[pos+6:pos+14])[0]
        serial = struct.unpack("<I", data[pos+14:pos+18])[0]
        seq = struct.unpack("<I", data[pos+18:pos+22])[0]
        n_segs = data[pos+26]
        seg_table = data[pos+27:pos+27+n_segs]
        body_len = sum(seg_table)
        total_page_len = 27 + n_segs + body_len
        pages.append({
            "type": header_type,
            "granule": granule,
            "serial": serial,
            "seq": seq,
            "n_segs": n_segs,
            "seg_table": seg_table,
            "body": data[pos+27+n_segs:pos+total_page_len],
        })
        pos += total_page_len
    return pages


def _stitch_ogg_opus_streams(chunks: list[bytes]) -> bytes:
    """Бесшовно объединяет несколько OGG Opus аудиопотоков в один валидный аудиофайл."""
    import struct
    if not chunks:
        return b""
    valid = [c for c in chunks if c and c.startswith(b"OggS")]
    if not valid:
        return b"".join(chunks)
    if len(valid) == 1:
        return valid[0]

    all_stream_pages = [_parse_ogg_pages(c) for c in valid]
    all_stream_pages = [p for p in all_stream_pages if p]
    if not all_stream_pages:
        return b"".join(valid)

    serial = all_stream_pages[0][0]["serial"]
    out_pages = []
    current_seq = 0
    granule_offset = 0

    for stream_idx, pages in enumerate(all_stream_pages):
        last_page_idx = len(pages) - 1
        # В первом потоке берем OpusHead (0) и OpusTags (1).
        # Во всех последующих потоках пропускаем эти заголовки.
        start_p = 0 if stream_idx == 0 else 2

        for p_idx in range(start_p, len(pages)):
            p = pages[p_idx]
            is_last_overall = (stream_idx == len(all_stream_pages) - 1) and (p_idx == last_page_idx)

            if stream_idx == 0 and p_idx == 0:
                new_type = 2  # BOS (Beginning of Stream)
            elif is_last_overall:
                new_type = 4  # EOS (End of Stream)
            else:
                new_type = 0  # Regular stream page

            new_granule = p["granule"] + granule_offset if p["granule"] != -1 else -1

            header = bytearray()
            header.extend(b"OggS\x00")
            header.append(new_type)
            header.extend(struct.pack("<q", new_granule))
            header.extend(struct.pack("<I", serial))
            header.extend(struct.pack("<I", current_seq))
            header.extend(b"\x00\x00\x00\x00")  # Checksum field zeroed for calculation
            header.append(p["n_segs"])
            header.extend(p["seg_table"])

            page_data = bytearray(header + p["body"])
            calc_crc = _ogg_crc(page_data)
            page_data[22:26] = struct.pack("<I", calc_crc)

            out_pages.append(bytes(page_data))
            current_seq += 1

        granule_offset += pages[-1]["granule"]

    return b"".join(out_pages)


def split_text_into_chunks(text: str, max_chars: int = _CHUNK_MAX_CHARS) -> list[str]:
    """
    Разбивает длинный текст на логические предложения / части (не более max_chars),
    чтобы TTS не обрезал реплику, не тайм-аутился и выдавал стабильную интонацию.
    """
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    # Делим по границам предложений (. ! ? … \n)
    sentences = re.split(r'(?<=[.!?…\n])\s+', text)
    chunks = []
    current_chunk = ""

    for s in sentences:
        s = s.strip()
        if not s:
            continue
        if len(current_chunk) + len(s) + 1 <= max_chars:
            current_chunk = f"{current_chunk} {s}".strip() if current_chunk else s
        else:
            if current_chunk:
                chunks.append(current_chunk)
                current_chunk = ""
            if len(s) <= max_chars:
                current_chunk = s
            else:
                # Если отдельное предложение длиннее лимита, делим по словам
                words = s.split(" ")
                sub_chunk = ""
                for w in words:
                    if len(sub_chunk) + len(w) + 1 <= max_chars:
                        sub_chunk = f"{sub_chunk} {w}".strip() if sub_chunk else w
                    else:
                        if sub_chunk:
                            chunks.append(sub_chunk)
                        sub_chunk = w
                if sub_chunk:
                    current_chunk = sub_chunk

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


def _throttle_tts():
    global _last_tts_call
    wait = _TTS_MIN_INTERVAL - (time.time() - _last_tts_call)
    if wait > 0:
        time.sleep(wait)
    _last_tts_call = time.time()


def _convert_audio_to_ogg(audio_bytes: bytes, timeout: int = 60) -> bytes | None:
    """Конвертирует аудио (MP3/WAV/etc) в Telegram-совместимый OGG Opus через ffmpeg."""
    if not audio_bytes:
        return None
    if audio_bytes.startswith(b"OggS"):
        return audio_bytes
    try:
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "input.bin", Path(tmp) / "voice.ogg"
            source.write_bytes(audio_bytes)
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(source), "-c:a", "libopus", "-f", "ogg", str(target)],
                check=True,
                timeout=timeout,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            ogg = target.read_bytes()
            return ogg if ogg.startswith(b"OggS") else None
    except FileNotFoundError:
        logging.debug("ffmpeg not found, skipping ogg conversion")
        return None
    except Exception:
        logging.exception("ffmpeg conversion to ogg failed")
        return None


def _stitch_audio_streams(chunks: list[bytes]) -> bytes:
    """Объединяет несколько аудиопотоков (WAV или OGG Opus)."""
    if not chunks:
        return b""
    valid = [c for c in chunks if c]
    if not valid:
        return b""
    if len(valid) == 1:
        return valid[0]

    # Если это WAV файлы:
    if valid[0].startswith(b"RIFF"):
        try:
            out_io = io.BytesIO()
            with wave.open(io.BytesIO(valid[0]), "rb") as w_first:
                params = w_first.getparams()
                with wave.open(out_io, "wb") as w_out:
                    w_out.setparams(params)
                    w_out.writeframes(w_first.readframes(w_first.getnframes()))
                    for b in valid[1:]:
                        if b.startswith(b"RIFF"):
                            with wave.open(io.BytesIO(b), "rb") as w_next:
                                w_out.writeframes(w_next.readframes(w_next.getnframes()))
            return out_io.getvalue()
        except Exception:
            logging.exception("Failed to stitch WAV files, falling back to concatenation")
            return valid[0]

    # Если это OGG Opus:
    if valid[0].startswith(b"OggS"):
        return _stitch_ogg_opus_streams(valid)

    return b"".join(valid)


def _pack_msgpack_fallback(obj) -> bytes:
    """Минимальный чистый Python-сериализатор MessagePack на случай отсутствия пакета msgpack."""
    import struct
    if obj is None:
        return b"\xc0"
    if isinstance(obj, bool):
        return b"\xc3" if obj else b"\xc2"
    if isinstance(obj, int):
        if 0 <= obj <= 0x7F:
            return bytes([obj])
        if -32 <= obj < 0:
            return struct.pack("b", obj)
        if 0 <= obj <= 0xFFFF:
            return b"\xcd" + struct.pack(">H", obj)
        if 0 <= obj <= 0xFFFFFFFF:
            return b"\xce" + struct.pack(">I", obj)
        return b"\xd3" + struct.pack(">q", obj)
    if isinstance(obj, float):
        return b"\xcb" + struct.pack(">d", obj)
    if isinstance(obj, bytes):
        n = len(obj)
        if n < 256:
            return b"\xc4" + bytes([n]) + obj
        if n < 65536:
            return b"\xc5" + struct.pack(">H", n) + obj
        return b"\xc6" + struct.pack(">I", n) + obj
    if isinstance(obj, str):
        b = obj.encode("utf-8")
        n = len(b)
        if n < 32:
            return bytes([0xA0 | n]) + b
        if n < 256:
            return b"\xd9" + bytes([n]) + b
        if n < 65536:
            return b"\xda" + struct.pack(">H", n) + b
        return b"\xdb" + struct.pack(">I", n) + b
    if isinstance(obj, (list, tuple)):
        n = len(obj)
        head = bytes([0x90 | n]) if n < 16 else (b"\xdc" + struct.pack(">H", n))
        return head + b"".join(_pack_msgpack_fallback(x) for x in obj)
    if isinstance(obj, dict):
        n = len(obj)
        head = bytes([0x80 | n]) if n < 16 else (b"\xde" + struct.pack(">H", n))
        parts = [head]
        for k, v in obj.items():
            parts.append(_pack_msgpack_fallback(k))
            parts.append(_pack_msgpack_fallback(v))
        return b"".join(parts)
    raise TypeError(f"Unsupported msgpack type: {type(obj)}")


def _fish_audio_tts(
    text: str,
    ref_b64: str = "",
    ref_mime: str = "audio/ogg",
    ref_transcript: str | None = None,
    reference_id: str | None = None,
    timeout: int = 60,
) -> bytes | None:
    """Синтезирует речь через Fish Audio API (основная модель s3-pro-free) с клонированием голоса."""
    global _fish_audio_cooldown_until
    if not FISH_AUDIO_API_KEY:
        logging.warning("Fish Audio TTS skipped: FISH_AUDIO_API_KEY is not configured")
        return None

    clean_text = _normalize_text_for_tts(text)
    if not clean_text:
        return None

    headers = {
        "Authorization": f"Bearer {FISH_AUDIO_API_KEY}",
        "model": FISH_AUDIO_MODEL or "s3-pro-free",
    }

    raw_audio_bytes = None
    transcript = (ref_transcript or "").strip()
    if ref_b64:
        try:
            raw_audio_bytes = base64.b64decode(ref_b64)
        except Exception:
            logging.exception("Failed to decode ref_b64 for Fish Audio")
    if not raw_audio_bytes and not reference_id:
        default_ogg = _VOICES_DIR / "danila.ogg"
        if default_ogg.exists():
            try:
                raw_audio_bytes = default_ogg.read_bytes()
            except Exception:
                pass
        if not transcript:
            default_txt = _VOICES_DIR / "danila.txt"
            if default_txt.exists():
                try:
                    transcript = default_txt.read_text(encoding="utf-8").strip()
                except Exception:
                    pass

    logging.info(
        "Fish Audio (%s) синтез (%d симв.): '%s'",
        headers["model"], len(clean_text), clean_text[:60],
    )
    req_timeout = (10, max(15, min(int(timeout), 45)))
    try:
        _throttle_tts()
        if raw_audio_bytes:
            headers["Content-Type"] = "application/msgpack"
            ref_item = {"audio": raw_audio_bytes}
            if transcript:
                ref_item["text"] = transcript[:500]
            payload = {
                "text": clean_text[:1500],
                "format": "opus",
                "references": [ref_item],
                "temperature": 0.65,
                "top_p": 0.8,
                "latency": "balanced",
                "normalize": True,
                "chunk_length": 200,
            }
            if reference_id:
                payload["reference_id"] = reference_id
            packed_body = (
                msgpack.packb(payload, use_bin_type=True)
                if msgpack is not None
                else _pack_msgpack_fallback(payload)
            )
            response = requests.post(
                FISH_AUDIO_TTS_URL,
                headers=headers,
                data=packed_body,
                stream=True,
                timeout=req_timeout,
            )
        else:
            headers["Content-Type"] = "application/json"
            payload = {
                "text": clean_text[:1500],
                "format": "opus",
            }
            if reference_id:
                payload["reference_id"] = reference_id
            response = requests.post(
                FISH_AUDIO_TTS_URL,
                headers=headers,
                json=payload,
                stream=True,
                timeout=req_timeout,
            )

        chunks = []
        for chunk in response.iter_content(chunk_size=16384):
            if chunk:
                chunks.append(chunk)
        data = b"".join(chunks)

        if response.status_code == 200 and data:
            _fish_audio_cooldown_until = 0.0
            logging.info("Fish Audio (%s) успешно синтезировал %d байт", headers["model"], len(data))
            if data.startswith(b"OggS"):
                return data
            converted = _convert_audio_to_ogg(data, timeout=min(int(timeout), 30))
            return converted or data

        if response.status_code in (401, 402, 403):
            _fish_audio_cooldown_until = time.time() + 300.0
        elif response.status_code == 429 or response.status_code >= 500:
            _fish_audio_cooldown_until = time.time() + 60.0
        logging.warning(
            "Fish Audio (%s) failed: HTTP %s %s",
            headers["model"], response.status_code, data[:300].decode("utf-8", errors="replace"),
        )
        return None
    except Exception as exc:
        _fish_audio_cooldown_until = time.time() + 60.0
        logging.warning("Fish Audio (%s) request failed: %s", headers["model"], exc)
        return None


def _hf_auth_headers() -> dict[str, str]:
    """Возвращает заголовки авторизации Hugging Face, если настроен токен."""
    if HUGGINGFACE_TOKEN:
        return {"Authorization": f"Bearer {HUGGINGFACE_TOKEN}"}
    return {}


def _prepare_reference_for_qwen3(
    ref_b64: str = "",
    ref_mime: str = "audio/ogg",
    ref_transcript: str | None = None,
    upload_host: str = QWEN3_TTS_HOST,
    auth_headers: dict[str, str] | None = None,
) -> tuple[dict, str]:
    """
    Готовит Gradio FileData и транскрипт референса для Qwen/Qwen3-TTS.
    Если ref_b64 совпадает с известным эталоном из voices/ — отдаёт прямую ссылку на GitHub.
    Если передан кастомный ref_b64 — загружает его на /gradio_api/upload с fallback на Данилу.
    """
    local_danila_txt = _VOICES_DIR / "danila.txt"
    transcript = (ref_transcript or "").strip()
    if not transcript and local_danila_txt.exists():
        try:
            transcript = local_danila_txt.read_text(encoding="utf-8").strip()
        except Exception:
            pass

    if ref_b64:
        try:
            raw_bytes = base64.b64decode(ref_b64)
            for filename, raw_url in _KNOWN_RAW_VOICES.items():
                local_path = _VOICES_DIR / filename
                if local_path.exists():
                    try:
                        if raw_bytes == local_path.read_bytes():
                            if not transcript:
                                txt_path = local_path.with_suffix(".txt")
                                if txt_path.exists():
                                    transcript = txt_path.read_text(encoding="utf-8").strip()
                            return {
                                "path": raw_url,
                                "url": raw_url,
                                "meta": {"_type": "gradio.FileData"},
                            }, transcript
                    except Exception:
                        pass

            ext = ".ogg"
            mime = ref_mime or "audio/ogg"
            if "wav" in mime.lower() or raw_bytes.startswith(b"RIFF"):
                ext = ".wav"
                mime = "audio/wav"
            elif "mp3" in mime.lower() or raw_bytes.startswith(b"ID3"):
                ext = ".mp3"
                mime = "audio/mpeg"

            upload_resp = requests.post(
                f"{upload_host}/gradio_api/upload",
                files={"files": (f"ref{ext}", raw_bytes, mime)},
                headers=auth_headers if auth_headers is not None else {},
                timeout=20,
            )
            if upload_resp.ok:
                uploaded = upload_resp.json()
                if isinstance(uploaded, list) and uploaded and isinstance(uploaded[0], str):
                    server_path = uploaded[0]
                    return {
                        "path": server_path,
                        "url": f"{upload_host}/gradio_api/file={server_path}",
                        "meta": {"_type": "gradio.FileData"},
                    }, transcript
            logging.warning(
                "Qwen3-TTS upload failed (%s), falling back to Danila reference",
                upload_resp.status_code,
            )
        except Exception as exc:
            logging.warning("Не удалось подготовить/загрузить ref для Qwen3-TTS: %s", exc)

    return {
        "path": QWEN3_DEFAULT_REF_URL,
        "url": QWEN3_DEFAULT_REF_URL,
        "meta": {"_type": "gradio.FileData"},
    }, transcript


def _download_gradio_audio(audio_url: str, auth_headers: dict[str, str], timeout: int = 60) -> bytes | None:
    """Скачивает сгенерированный аудиофайл с Gradio Space (с Range-fallback при обрыве потока)."""
    try:
        resp = requests.get(audio_url, headers=auth_headers, timeout=(8, min(timeout, 15)))
        resp.raise_for_status()
        if resp.content:
            return resp.content
    except Exception as direct_err:
        logging.warning("Direct audio download failed (%s), retrying with Range chunks", direct_err)

    try:
        buf = bytearray()
        pos = 0
        total = None
        chunk_size = 8192
        while total is None or pos < total:
            end = pos + chunk_size - 1
            if total is not None:
                end = min(end, total - 1)
            chunk_headers = dict(auth_headers)
            chunk_headers["Range"] = f"bytes={pos}-{end}"
            chunk_headers["Connection"] = "close"

            cr = None
            for attempt in range(3):
                try:
                    cr = requests.get(audio_url, headers=chunk_headers, timeout=(10, 15))
                    break
                except Exception:
                    if attempt == 2:
                        raise
                    time.sleep(0.25)

            if cr.status_code == 200:
                return cr.content if not buf else bytes(buf) + cr.content
            if cr.status_code == 416 and buf:
                break
            if cr.status_code != 206:
                logging.warning("Range chunk download failed: HTTP %s", cr.status_code)
                return None
            if not cr.content:
                break
            if total is None:
                content_range = cr.headers.get("content-range") or cr.headers.get("Content-Range") or ""
                if "/" in content_range:
                    try:
                        total = int(content_range.rsplit("/", 1)[-1].strip())
                    except ValueError:
                        total = None
            buf.extend(cr.content)
            pos += len(cr.content)
            if total is None:
                if len(cr.content) < chunk_size:
                    break
        return bytes(buf) if buf and (total is None or len(buf) == total) else None
    except Exception as range_err:
        logging.warning("Chunked audio download failed: %s", range_err)
        return None


def _attempt_qwen3_mirror(
    mirror: dict,
    clean_text: str,
    ref_b64: str,
    ref_mime: str,
    ref_transcript: str | None,
    auth_headers: dict[str, str],
    deadline: float,
    timeout: int,
) -> tuple[bytes | None, bool, bool]:
    """
    Выполняет одну попытку синтеза на зеркале Qwen3-TTS с заданными auth_headers.
    Возвращает (audio_bytes, should_cooldown, allow_anon_retry).
    """
    host = mirror["host"]
    endpoint = mirror["endpoint"].lstrip("/")
    is_zerogpu = bool(mirror.get("zerogpu"))
    ref_file, ref_text = _prepare_reference_for_qwen3(
        ref_b64, ref_mime, ref_transcript, upload_host=host, auth_headers=auth_headers
    )
    if mirror.get("mode") == "clone_simple":
        data = [ref_file, ref_text, clean_text]
    else:
        x_vector_only = not bool((ref_text or "").strip())
        data = [ref_file, ref_text, clean_text, "Russian", x_vector_only, mirror.get("model_size") or "0.6B"]

    post_headers = {"Content-Type": "application/json", **auth_headers}
    try:
        _throttle_tts()
        post_resp = requests.post(
            f"{host}/gradio_api/call/{endpoint}",
            json={"data": data},
            headers=post_headers,
            timeout=15,
        )
        if post_resp.status_code in (401, 403) and auth_headers:
            logging.warning("Qwen3-TTS (%s) auth HTTP %s, retrying anonymous", mirror["name"], post_resp.status_code)
            return None, True, True
        post_resp.raise_for_status()
        event_id = post_resp.json().get("event_id")
        if not event_id:
            logging.error("Qwen3-TTS (%s) не вернул event_id: %s", mirror["name"], post_resp.text[:200])
            return None, False, False

        sse_url = f"{host}/gradio_api/call/{endpoint}/{event_id}"
        result_data = None
        sse_sock_timeout = (10, max(10, int(timeout)))
        with requests.get(sse_url, headers=auth_headers, stream=True, timeout=sse_sock_timeout) as sse_resp:
            sse_resp.raise_for_status()
            current_event = None
            for raw_line in sse_resp.iter_lines(decode_unicode=True):
                if time.monotonic() > deadline:
                    logging.warning("Qwen3-TTS (%s) exceeded wall-clock timeout (%ds)", mirror["name"], timeout)
                    return None, True, False
                if raw_line is None:
                    continue
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("event:"):
                    current_event = line[6:].strip()
                elif line.startswith("data:"):
                    payload_str = line[5:].strip()
                    if current_event == "complete":
                        result_data = json.loads(payload_str)
                        break
                    if current_event == "error":
                        logging.warning("Qwen3-TTS (%s) SSE error: %s", mirror["name"], payload_str)
                        return None, True, bool(is_zerogpu and auth_headers)

        if not result_data:
            logging.warning("Qwen3-TTS (%s) SSE stream ended without result", mirror["name"])
            return None, False, False

        items = result_data if isinstance(result_data, list) else [result_data]
        audio_url = None
        for item in items:
            if isinstance(item, dict):
                audio_url = item.get("url")
                if not audio_url and item.get("path"):
                    p = item["path"]
                    audio_url = p if p.startswith("http") else f"{host}/gradio_api/file={p}"
            elif isinstance(item, str) and (item.startswith("http") or "/" in item):
                audio_url = item if item.startswith("http") else f"{host}/gradio_api/file={item}"
            if audio_url:
                break

        if not audio_url:
            logging.error("Qwen3-TTS (%s) не вернул URL аудио: %s", mirror["name"], result_data)
            return None, False, False

        remaining = deadline - time.monotonic()
        # Аудио уже сгенерировано — не выбрасываем готовый результат, даём время на скачивание.
        dl_timeout = max(15, int(min(max(remaining, 15), 40)))
        wav_bytes = _download_gradio_audio(audio_url, auth_headers, timeout=dl_timeout)
        if wav_bytes:
            logging.info("Qwen3-TTS (%s) успешно синтезировал %d байт аудио", mirror["name"], len(wav_bytes))
            return wav_bytes, False, False
        logging.error("Qwen3-TTS (%s): не удалось скачать аудио с %s", mirror["name"], audio_url)
        return None, False, False
    except requests.exceptions.Timeout as exc:
        logging.warning("Qwen3-TTS (%s) timeout: %s", mirror["name"], exc)
        return None, True, False
    except requests.exceptions.HTTPError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        logging.warning("Qwen3-TTS (%s) HTTP %s: %s", mirror["name"], status, exc)
        should_cd = status in (404, 429, 500, 502, 503, 504)
        return None, should_cd, False
    except requests.exceptions.ConnectionError as exc:
        logging.warning("Qwen3-TTS (%s) connection error: %s", mirror["name"], exc)
        return None, True, False
    except Exception as exc:
        logging.warning("Qwen3-TTS (%s) завершился ошибкой: %s", mirror["name"], exc)
        return None, False, False


def _call_qwen3_mirror(
    mirror: dict,
    clean_text: str,
    ref_b64: str = "",
    ref_mime: str = "audio/ogg",
    ref_transcript: str | None = None,
    timeout: int = 45,
) -> tuple[bytes | None, bool]:
    """
    Вызывает конкретное зеркало Qwen3-TTS.
    Для ZeroGPU-зеркал использует HUGGINGFACE_TOKEN (при наличии) с fallback на анонимный вызов.
    Возвращает (audio_bytes, should_cooldown).
    """
    is_zerogpu = bool(mirror.get("zerogpu"))
    deadline = time.monotonic() + max(5, int(timeout))
    # Не отправляем HF-токен сторонним CPU-зеркалам; для ZeroGPU-зеркал передаём токен
    # для доступа к аккаунтной квоте, а при ошибке пробуем анонимный вызов.
    token = (HUGGINGFACE_TOKEN or "").strip() if is_zerogpu else ""
    auth_headers: dict[str, str] = {"Authorization": f"Bearer {token}"} if token else {}

    wav_bytes, should_cooldown, allow_anon_retry = _attempt_qwen3_mirror(
        mirror=mirror,
        clean_text=clean_text,
        ref_b64=ref_b64,
        ref_mime=ref_mime,
        ref_transcript=ref_transcript,
        auth_headers=auth_headers,
        deadline=deadline,
        timeout=timeout,
    )
    if wav_bytes:
        return wav_bytes, False
    if allow_anon_retry and (deadline - time.monotonic()) >= 5:
        wav_anon, anon_cooldown, _ = _attempt_qwen3_mirror(
            mirror=mirror,
            clean_text=clean_text,
            ref_b64=ref_b64,
            ref_mime=ref_mime,
            ref_transcript=ref_transcript,
            auth_headers={},
            deadline=deadline,
            timeout=timeout,
        )
        if wav_anon:
            return wav_anon, False
        return None, (should_cooldown or anon_cooldown)
    return None, should_cooldown


def _qwen3_tts(
    text: str,
    ref_b64: str = "",
    ref_mime: str = "audio/ogg",
    ref_transcript: str | None = None,
    timeout: int = 150,
) -> bytes | None:
    """Синтезирует русскую речь исключительно через пул зеркал Qwen/Qwen3-TTS."""
    clean_text = _normalize_text_for_tts(text)
    if not clean_text:
        return None

    logging.info("Qwen3-TTS синтез (%d симв.): '%s'", len(clean_text), clean_text[:60])
    acquired = _tts_lock.acquire(timeout=45)
    try:
        overall_deadline = time.monotonic() + max(30, int(timeout))
        now = time.time()
        ready_mirrors = [
            m for m in QWEN3_TTS_MIRRORS
            if _mirror_cooldown_until.get(m["name"], 0.0) <= now
        ]
        cooled_mirrors = sorted(
            [m for m in QWEN3_TTS_MIRRORS if _mirror_cooldown_until.get(m["name"], 0.0) > now],
            key=lambda m: _mirror_cooldown_until.get(m["name"], 0.0),
        )
        # Если все зеркала оказались в cooldown, всё равно пробуем их (начиная с тех,
        # чей cooldown истекает раньше), чтобы не отдавать гарантированный None.
        candidate_groups = [ready_mirrors, cooled_mirrors] if ready_mirrors else [cooled_mirrors]

        for group_idx, group in enumerate(candidate_groups):
            is_fallback_pass = bool(ready_mirrors) and group_idx > 0
            for mirror in group:
                name = mirror["name"]
                remaining = overall_deadline - time.monotonic()
                if remaining < 5:
                    break
                mirror_cap = 35 if mirror.get("zerogpu") else 80
                per_mirror_timeout = int(min(remaining, mirror_cap))
                # Не ставим здоровое зеркало в cooldown, если ему достался урезанный бюджет
                starved = per_mirror_timeout < min(20, mirror_cap)
                wav_bytes, should_cooldown = _call_qwen3_mirror(
                    mirror,
                    clean_text=clean_text,
                    ref_b64=ref_b64,
                    ref_mime=ref_mime,
                    ref_transcript=ref_transcript,
                    timeout=per_mirror_timeout,
                )
                if wav_bytes:
                    _mirror_cooldown_until.pop(name, None)
                    return wav_bytes
                if should_cooldown and not starved and not is_fallback_pass:
                    cd_sec = _ZEROGPU_COOLDOWN_SEC if mirror.get("zerogpu") else _MIRROR_TIMEOUT_COOLDOWN_SEC
                    _mirror_cooldown_until[name] = time.time() + cd_sec
                    logging.info("Qwen3-TTS mirror %s placed on %.0fs cooldown", name, cd_sec)
        return None
    finally:
        if acquired:
            _tts_lock.release()


_MOOD_HINT_KEYWORDS = {
    "angry": (
        "злой", "злая", "злост", "агрес", "бешен", "ярост", "раздраж",
        "гнев", "конфликт", "груб", "хам", "руган", "бесит", "ненавист",
    ),
    "excited": (
        "дискотек", "party", "драйв", "энерг", "азарт", "паник", "шок",
        "безум", "параной", "заговор", "тревог", "эпик", "восторг",
    ),
    "happy": (
        "добр", "весел", "весёл", "радост", "смех", "кайф", "позитив",
        "ласков", "мил", "дружелюб", "праздник", "улыб", "счаст",
    ),
    "sad": (
        "груст", "печал", "тоск", "депрес", "уныл", "устал", "сонн",
        "жалоб", "плак", "обид", "траур", "меланхол", "скуч",
    ),
}

_TEXT_ANGRY_RE = re.compile(
    r"\b(бесит|заткнись|достал[аи]?|чёрт|черт|бля\w*|сук\w*|пиздец\w*|нахуй|нахер|"
    r"тупой|идиот|дебил|мразь|убью|сломаю|ненавижу|ярость|бешен\w*|тварь|какого хрена)\b",
    re.IGNORECASE,
)
_TEXT_HAPPY_RE = re.compile(
    r"\b(хаха\w*|ахах\w*|лол|кек|ура|кайф\w*|круто|класс\w*|отлично|люблю|братан|"
    r"родной|спасибо|доброе|улыб\w*|обожаю|красавчик|молодец|здорово|весело|радуюсь)\b",
    re.IGNORECASE,
)
_TEXT_SAD_RE = re.compile(
    r"\b(грустно|печально|тоска|жаль|обидно|устал|тяжело|плохо|прощай|плачу|"
    r"безысходн\w*|одинок\w*|депрес\w*|уныло|грустн\w*)\b",
    re.IGNORECASE,
)
_TEXT_EXCITED_RE = re.compile(
    r"\b(погнали|давай|огонь|жесть|вау|невероятно|срочно|тревога|шухер|офигеть|пипец)\b",
    re.IGNORECASE,
)


def detect_mood(text: str, mood_hint: str | None = None) -> str:
    """
    Определяет настроение реплики ('angry', 'happy', 'sad', 'excited', 'neutral').
    Приоритет у явного mood_hint (например, из mood_override чата), далее эвристика по тексту.
    """
    hint = (mood_hint or "").strip().lower()
    if hint:
        for mood, keywords in _MOOD_HINT_KEYWORDS.items():
            if any(kw in hint for kw in keywords):
                return mood

    body = (text or "").strip()
    if not body:
        return "neutral"

    angry_hits = len(_TEXT_ANGRY_RE.findall(body))
    happy_hits = len(_TEXT_HAPPY_RE.findall(body))
    sad_hits = len(_TEXT_SAD_RE.findall(body))
    excited_hits = len(_TEXT_EXCITED_RE.findall(body))

    caps_words = re.findall(r"\b[А-ЯЁ]{3,}\b", body)
    excl_count = body.count("!")

    if angry_hits > 0 or (len(caps_words) >= 2 and excl_count >= 1):
        return "angry"
    if sad_hits > 0:
        return "sad"
    if happy_hits > 0:
        return "happy"
    if excited_hits > 0 or excl_count >= 2:
        return "excited"
    return "neutral"


_MOOD_PROSODY_PRESETS: dict[str, tuple[float, str]] = {
    "angry": (1.06, ",equalizer=f=180:t=q:w=1.2:g=3"),
    "happy": (1.03, ",equalizer=f=3000:t=q:w=1.5:g=2"),
    "sad": (0.92, ",lowpass=f=5500"),
    "excited": (1.08, ",equalizer=f=2500:t=q:w=1.4:g=2"),
}


def _apply_mood_prosody(audio_bytes: bytes, mood: str, timeout: int = 30) -> bytes:
    """
    Мягко меняет темп и эквализацию аудио под настроение через ffmpeg
    без сдвига формант (без asetrate), сохраняя естественный тембр голоса.
    При mood='neutral' или отсутствии ffmpeg возвращает исходные байты без ошибки.
    """
    if not audio_bytes or mood not in _MOOD_PROSODY_PRESETS:
        return audio_bytes

    speed, eq_filter = _MOOD_PROSODY_PRESETS[mood]
    atempo = max(0.5, min(2.0, speed))
    af = f"atempo={atempo:.4f}{eq_filter}"
    is_ogg = audio_bytes.startswith(b"OggS")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / ("in.ogg" if is_ogg else "in.wav")
            dst = Path(tmp) / ("out.ogg" if is_ogg else "out.wav")
            src.write_bytes(audio_bytes)
            cmd = (
                ["ffmpeg", "-y", "-i", str(src), "-af", af, "-c:a", "libopus", "-f", "ogg", str(dst)]
                if is_ogg
                else ["ffmpeg", "-y", "-i", str(src), "-af", af, "-f", "wav", str(dst)]
            )
            subprocess.run(
                cmd,
                check=True,
                timeout=timeout,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            processed = dst.read_bytes()
            valid = (
                (processed.startswith(b"OggS") and len(processed) > 64)
                if is_ogg
                else (processed.startswith(b"RIFF") and len(processed) > 44)
            )
            if valid:
                logging.info("Applied mood prosody '%s' (%d -> %d bytes)", mood, len(audio_bytes), len(processed))
                return processed
    except FileNotFoundError:
        logging.debug("ffmpeg not found, skipping mood prosody '%s'", mood)
    except Exception as exc:
        logging.warning("Mood prosody '%s' failed, keeping original audio: %s", mood, exc)

    return audio_bytes


def _normalize_text_for_tts(text: str) -> str:
    """
    Нормализует русский текст перед отправкой в TTS:
    - очищает markdown, теги, действия
    - нормализует пробелы, раскрывает частые сокращения
    - оставляет естественный русский текст без искусственных ударений
    """
    if not text:
        return ""
    text = _clean_speech_text(text)

    # Раскрываем частые сокращения для естественного чтения
    abbreviations = [
        (r"\bруб\b\.?", "рублей"),
        (r"\bкоп\b\.?", "копеек"),
        (r"\bтыс\b\.?", "тысяч"),
        (r"\bмлн\b\.?", "миллионов"),
        (r"\bмлрд\b\.?", "миллиардов"),
        (r"\bг\b\.?", "года"),
        (r"\bгг\b\.?", "годов"),
        (r"\bсм\b\.?", "сантиметров"),
        (r"\bкм\b\.?", "километров"),
        (r"\bкг\b\.?", "килограмм"),
        (r"\bул\b\.?", "улица"),
        (r"\bд\b\.?\s*(\d+)", r"дом \1"),
        (r"\bкв\b\.?\s*(\d+)", r"квартира \1"),
        (r"\bт\.?е\.?\b", "то есть"),
        (r"\bт\.?д\.?\b", "так далее"),
        (r"\bт\.?п\.?\b", "тому подобное"),
        (r"\bи\.?т\.?д\.?\b", "и так далее"),
        (r"\bи\.?т\.?п\.?\b", "и тому подобное"),
        (r"\bдр\.?\b", "другие"),
        (r"\bпр\.?\b", "прочее"),
    ]
    for pattern, repl in abbreviations:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)

    # Убираем дублирование пробелов и лишние знаки
    text = re.sub(r"\s+", " ", text).strip()
    return text


_normalize_text_for_f5 = _normalize_text_for_tts


def _clean_speech_text(text: str) -> str:
    """Очищает текст от markdown, ссылок и тегов для стабильного синтеза TTS."""
    if not text:
        return ""
    # Убираем HTML
    text = re.sub(r"(?is)<.*?>", "", text)
    # Убираем блоки кода и инлайн код
    text = re.sub(r"```[\s\S]*?```", "", text)
    text = re.sub(r"`[^`]*`", "", text)
    # Убираем действия в звёздочках (*вздыхает*) и тильдах (~зевает~)
    text = re.sub(r"\*[^*]*\*", " ", text)
    text = re.sub(r"~[^~]*~", " ", text)
    # Убираем ссылки markdown [текст](url) -> текст
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    # Убираем прямые URL ссылки
    text = re.sub(r"https?://\S+", "", text)
    # Убираем символы заголовков, цитат и маркеров списков в начале строк
    text = re.sub(r"(?m)^[\s*#>\-]+", "", text)
    # Очищаем спецсимволы markdown разметки, оставляя обычную пунктуацию
    text = re.sub(r"[_*~`#><|]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def synthesize_speech(
    text: str,
    ref_b64: str = "",
    ref_mime: str = "audio/ogg",
    ref_transcript: str | None = None,
    reference_id: str | None = None,
    timeout: int = 150,
    mood: str | None = None,
    max_total_seconds: float = 180.0,
) -> bytes | None:
    """
    Озвучивает текст голосом через единственную модель Qwen/Qwen3-TTS
    с автоматической подстройкой интонации под настроение (mood) и лимитом общего времени.
    Если текст длинный, разбивает его на смысловые предложения/куски (до 3 чанков по 550 символов),
    озвучивает их в пределах max_total_seconds и склеивает аудиопоток.
    """
    resolved_mood = detect_mood(text, mood)
    text = _normalize_text_for_tts(text)
    if not text:
        logging.error("TTS unavailable: empty text after cleaning")
        return None

    chunks = split_text_into_chunks(text, max_chars=550)[:3]
    if not chunks:
        return None

    start_ts = time.monotonic()
    chunk_timeout = min(timeout, 150)
    audio_parts = []
    for idx, chunk in enumerate(chunks):
        if idx > 0 and (time.monotonic() - start_ts) >= max_total_seconds:
            logging.info(
                "TTS time budget (%.1fs) reached after %d/%d chunks; returning partial audio",
                max_total_seconds, len(audio_parts), len(chunks),
            )
            break
        audio_chunk = _synthesize_single_chunk(
            text=chunk,
            ref_b64=ref_b64,
            ref_mime=ref_mime,
            ref_transcript=ref_transcript,
            reference_id=reference_id,
            timeout=chunk_timeout,
        )
        if not audio_chunk:
            logging.warning("TTS failed on chunk %d/%d: '%s'", idx + 1, len(chunks), chunk[:40])
            continue
        audio_parts.append(audio_chunk)

    if not audio_parts:
        logging.error("Qwen3-TTS failed across all chunks")
        return None

    stitched = audio_parts[0] if len(audio_parts) == 1 else _stitch_audio_streams(audio_parts)
    modulated = _apply_mood_prosody(stitched, resolved_mood, timeout=min(chunk_timeout, 30))
    if modulated and not modulated.startswith(b"OggS"):
        ogg = _convert_audio_to_ogg(modulated, timeout=min(chunk_timeout, 30))
        if ogg:
            return ogg
    return modulated


def _synthesize_single_chunk(
    text: str,
    ref_b64: str = "",
    ref_mime: str = "audio/ogg",
    ref_transcript: str | None = None,
    reference_id: str | None = None,
    timeout: int = 150,
) -> bytes | None:
    """Синтез одного фрагмента: основной движок Fish Audio (s3-pro-free), резерв — пул зеркал Qwen3-TTS."""
    fish_skipped = False
    if FISH_AUDIO_API_KEY:
        if time.time() >= _fish_audio_cooldown_until:
            try:
                audio = _fish_audio_tts(
                    text=text,
                    ref_b64=ref_b64,
                    ref_mime=ref_mime,
                    ref_transcript=ref_transcript,
                    reference_id=reference_id,
                    timeout=min(timeout, 45),
                )
                if audio:
                    return audio
                logging.warning("Fish Audio did not produce audio, falling back to Qwen3-TTS mirrors")
            except Exception as fish_err:
                logging.warning("Fish Audio execution error: %s, falling back to Qwen3-TTS mirrors", fish_err)
        else:
            fish_skipped = True

    try:
        audio = _qwen3_tts(
            text=text,
            ref_b64=ref_b64,
            ref_mime=ref_mime,
            ref_transcript=ref_transcript,
            timeout=timeout,
        )
        if audio:
            return audio
        logging.warning("Qwen3-TTS did not produce audio")
    except Exception as qwen_err:
        logging.warning("Qwen3-TTS execution error: %s", qwen_err)

    # Если все зеркала Qwen3-TTS не ответили, а Fish Audio пропускали из-за cooldown — последняя попытка
    if fish_skipped and FISH_AUDIO_API_KEY:
        try:
            audio = _fish_audio_tts(
                text=text,
                ref_b64=ref_b64,
                ref_mime=ref_mime,
                ref_transcript=ref_transcript,
                reference_id=reference_id,
                timeout=30,
            )
            if audio:
                return audio
        except Exception as fish_retry_err:
            logging.warning("Fish Audio last-resort retry failed: %s", fish_retry_err)
    return None
