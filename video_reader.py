"""Чтение видео и видеосообщений полностью без cv2 (OpenCV).

Поддерживает многоуровневое извлечение кадров:
1. PyAV (`av`) — если установлен;
2. `imageio` / `imageio_ffmpeg` — если установлены;
3. Системный `ffmpeg` в PATH — если доступен на сервере;
4. Fallback на встроенное превью Telegram (`thumbnail` / `thumb`) + метаданные.

Нигде не импортирует `cv2` и гарантированно не падает при отсутствии видео-декодеров.
"""

from __future__ import annotations

import base64
import io
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

logger = logging.getLogger("video_reader")

VIDEO_EXTENSIONS = (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v")
MAX_VIDEO_BYTES_DEFAULT = 15 * 1024 * 1024  # 15 МБ
MAX_FRAME_DIM = 1024


@dataclass
class VideoMetadata:
    kind: str = "Видео"
    file_id: Optional[str] = None
    thumbnail_file_id: Optional[str] = None
    duration: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    file_size: Optional[int] = None
    file_name: Optional[str] = None
    mime_type: str = "video/mp4"

    def format_summary(self) -> str:
        parts = []
        if self.duration:
            parts.append(f"длительность {self.duration}с")
        if self.width and self.height:
            parts.append(f"{self.width}x{self.height}")
        if self.file_name:
            parts.append(f"файл {self.file_name}")
        return f" ({', '.join(parts)})" if parts else ""


@dataclass
class VideoReadResult:
    frames: List[Tuple[str, str]] = field(default_factory=list)  # [(base64_str, mime_type), ...]
    source: str = "none"  # "av" | "imageio" | "ffmpeg" | "thumbnail" | "metadata_only"
    metadata: VideoMetadata = field(default_factory=VideoMetadata)


def detect_image_mime(data: bytes, default: str = "image/jpeg") -> str:
    if not data:
        return default
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    return default


def is_video_message(message) -> bool:
    """Возвращает True для video, video_note и document с видео-MIME/расширением."""
    if getattr(message, "video", None) is not None:
        return True
    if getattr(message, "video_note", None) is not None:
        return True
    doc = getattr(message, "document", None)
    if doc is not None:
        mime = (getattr(doc, "mime_type", "") or "").lower()
        if mime.startswith("video/"):
            return True
        fname = (getattr(doc, "file_name", "") or "").lower()
        if fname.endswith(VIDEO_EXTENSIONS):
            return True
    return False


def _get_thumb_file_id(obj) -> Optional[str]:
    if obj is None:
        return None
    for attr in ("thumbnail", "thumb"):
        thumb = getattr(obj, attr, None)
        if thumb is not None and getattr(thumb, "file_id", None):
            return thumb.file_id
    return None


def extract_video_metadata(message) -> VideoMetadata:
    """Извлекает метаданные и file_id видео/превью из сообщения Telegram."""
    video = getattr(message, "video", None)
    if video is not None:
        return VideoMetadata(
            kind="Видео",
            file_id=getattr(video, "file_id", None),
            thumbnail_file_id=_get_thumb_file_id(video),
            duration=getattr(video, "duration", None),
            width=getattr(video, "width", None),
            height=getattr(video, "height", None),
            file_size=getattr(video, "file_size", None),
            file_name=getattr(video, "file_name", None),
            mime_type=getattr(video, "mime_type", None) or "video/mp4",
        )

    vnote = getattr(message, "video_note", None)
    if vnote is not None:
        length = getattr(vnote, "length", None)
        return VideoMetadata(
            kind="Видеокружок",
            file_id=getattr(vnote, "file_id", None),
            thumbnail_file_id=_get_thumb_file_id(vnote),
            duration=getattr(vnote, "duration", None),
            width=length,
            height=length,
            file_size=getattr(vnote, "file_size", None),
            mime_type="video/mp4",
        )

    doc = getattr(message, "document", None)
    if doc is not None:
        return VideoMetadata(
            kind="Видео",
            file_id=getattr(doc, "file_id", None),
            thumbnail_file_id=_get_thumb_file_id(doc),
            file_size=getattr(doc, "file_size", None),
            file_name=getattr(doc, "file_name", None),
            mime_type=getattr(doc, "mime_type", None) or "video/mp4",
        )

    return VideoMetadata()


def _pil_image_to_jpeg(img, max_dim: int = MAX_FRAME_DIM, quality: int = 80) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    w, h = img.size
    if max(w, h) > max_dim:
        scale = max_dim / float(max(w, h))
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _extract_frames_pyav(video_bytes: bytes, max_frames: int = 3) -> List[bytes]:
    """Извлекает до max_frames кадров через PyAV (`av`) без cv2."""
    try:
        import av  # type: ignore
    except ImportError:
        return []

    frames_jpeg: List[bytes] = []
    try:
        container = av.open(io.BytesIO(video_bytes))
        try:
            video_streams = [s for s in container.streams if s.type == "video"]
            if not video_streams:
                return []
            stream = video_streams[0]
            total_frames = stream.frames or 0

            decoded = []
            if total_frames > 0 and total_frames >= max_frames:
                targets = {
                    int(total_frames * ratio)
                    for ratio in (0.1, 0.5, 0.9)[:max_frames]
                }
                for idx, frame in enumerate(container.decode(stream)):
                    if idx in targets:
                        decoded.append(frame.to_image())
                        if len(decoded) >= max_frames:
                            break
            else:
                all_frames = []
                for frame in container.decode(stream):
                    all_frames.append(frame.to_image())
                    if len(all_frames) >= 120:
                        break
                if all_frames:
                    if len(all_frames) <= max_frames:
                        decoded = all_frames
                    else:
                        step = (len(all_frames) - 1) / float(max_frames - 1)
                        decoded = [all_frames[int(round(i * step))] for i in range(max_frames)]

            for img in decoded[:max_frames]:
                frames_jpeg.append(_pil_image_to_jpeg(img))
        finally:
            container.close()
    except Exception as e:
        logger.warning("PyAV frame extraction failed: %s: %s", type(e).__name__, e)
        return []

    return frames_jpeg


def _find_ffmpeg_binary() -> Optional[str]:
    """Ищет бинарник ffmpeg в PATH или через imageio_ffmpeg (без cv2)."""
    ffmpeg_path = shutil.which("ffmpeg")
    if ffmpeg_path:
        return ffmpeg_path
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return None


def _extract_frames_ffmpeg(
    video_bytes: bytes,
    max_frames: int = 3,
    duration: Optional[int] = None,
    ffmpeg_bin: Optional[str] = None,
) -> List[bytes]:
    """Извлекает до max_frames JPEG-кадров через ffmpeg subprocess без cv2."""
    exe = ffmpeg_bin or _find_ffmpeg_binary()
    if not exe:
        return []

    frames_jpeg: List[bytes] = []
    with tempfile.TemporaryDirectory(prefix="vid_no_cv2_") as tmpdir:
        in_path = os.path.join(tmpdir, "input.mp4")
        with open(in_path, "wb") as f:
            f.write(video_bytes)

        if duration and duration >= 2 and max_frames > 1:
            ratios = [0.1, 0.5, 0.88][:max_frames]
            for idx, r in enumerate(ratios):
                ts = max(0.0, duration * r)
                out_path = os.path.join(tmpdir, f"frame_{idx}.jpg")
                cmd = [
                    exe,
                    "-y",
                    "-ss", f"{ts:.2f}",
                    "-i", in_path,
                    "-frames:v", "1",
                    "-vf", f"scale='min({MAX_FRAME_DIM},iw)':-2",
                    "-q:v", "4",
                    out_path,
                ]
                try:
                    subprocess.run(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=15,
                        check=False,
                    )
                    if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
                        with open(out_path, "rb") as img_f:
                            frames_jpeg.append(img_f.read())
                except Exception as e:
                    logger.warning("ffmpeg single-frame failed: %s: %s", type(e).__name__, e)

        if not frames_jpeg:
            out_pattern = os.path.join(tmpdir, "seq_%02d.jpg")
            cmd = [
                exe,
                "-y",
                "-i", in_path,
                "-vf", f"fps=1,scale='min({MAX_FRAME_DIM},iw)':-2",
                "-frames:v", str(max_frames),
                "-q:v", "4",
                out_pattern,
            ]
            try:
                subprocess.run(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                    check=False,
                )
                for idx in range(1, max_frames + 1):
                    p = os.path.join(tmpdir, f"seq_{idx:02d}.jpg")
                    if os.path.exists(p) and os.path.getsize(p) > 0:
                        with open(p, "rb") as img_f:
                            frames_jpeg.append(img_f.read())
            except Exception as e:
                logger.warning("ffmpeg sequence extraction failed: %s: %s", type(e).__name__, e)

    return frames_jpeg[:max_frames]


def _extract_frames_imageio(video_bytes: bytes, max_frames: int = 3) -> List[bytes]:
    """Извлекает до max_frames кадров через imageio (если установлен) без cv2."""
    try:
        import imageio.v3 as iio  # type: ignore
        from PIL import Image
    except ImportError:
        return []

    frames_jpeg: List[bytes] = []
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
            tmp.write(video_bytes)
            tmp_path = tmp.name
        try:
            all_frames = []
            for frame in iio.imiter(tmp_path):
                all_frames.append(frame)
                if len(all_frames) >= 120:
                    break
            if all_frames:
                if len(all_frames) <= max_frames:
                    selected = all_frames
                else:
                    step = (len(all_frames) - 1) / float(max_frames - 1)
                    selected = [all_frames[int(round(i * step))] for i in range(max_frames)]
                for arr in selected[:max_frames]:
                    img = Image.fromarray(arr)
                    frames_jpeg.append(_pil_image_to_jpeg(img))
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    except Exception as e:
        logger.warning("imageio frame extraction failed: %s: %s", type(e).__name__, e)
        return []

    return frames_jpeg


def has_video_decoder() -> bool:
    """Проверяет, доступен ли хотя бы один декодер видео (без cv2)."""
    try:
        import av  # noqa: F401
        return True
    except ImportError:
        pass
    if _find_ffmpeg_binary():
        return True
    try:
        import imageio.v3  # noqa: F401
        return True
    except ImportError:
        pass
    return False


def extract_video_frames(
    video_bytes: bytes,
    max_frames: int = 3,
    duration: Optional[int] = None,
) -> Tuple[List[bytes], str]:
    """Извлекает до max_frames JPEG-кадров из байтов видео полностью без cv2.

    Возвращает (list_of_jpeg_bytes, backend_name).
    """
    if not video_bytes:
        return [], "none"

    frames = _extract_frames_pyav(video_bytes, max_frames=max_frames)
    if frames:
        return frames, "av"

    ffmpeg_bin = _find_ffmpeg_binary()
    if ffmpeg_bin:
        frames = _extract_frames_ffmpeg(
            video_bytes,
            max_frames=max_frames,
            duration=duration,
            ffmpeg_bin=ffmpeg_bin,
        )
        if frames:
            return frames, "ffmpeg"

    frames = _extract_frames_imageio(video_bytes, max_frames=max_frames)
    if frames:
        return frames, "imageio"

    return [], "none"


def _download_telegram_file(bot, file_id: str, max_bytes: int) -> Optional[bytes]:
    if not file_id:
        return None
    try:
        info = bot.get_file(file_id)
        if getattr(info, "file_size", 0) and info.file_size > max_bytes:
            logger.warning("Telegram file %s exceeds %d byte limit (%d)", file_id, max_bytes, info.file_size)
            return None
        return bot.download_file(info.file_path)
    except Exception as e:
        logger.warning("Failed to download Telegram file %s: %s: %s", file_id, type(e).__name__, e)
        return None


def read_video_for_vision(
    bot,
    message,
    max_frames: int = 3,
    max_video_bytes: int = MAX_VIDEO_BYTES_DEFAULT,
) -> VideoReadResult:
    """Читает видео для мультимодальной модели без cv2.

    1. Если доступен декодер (av / ffmpeg / imageio) и файл <= max_video_bytes,
       скачивает видео и извлекает 2–3 ключевых кадра (начало, середина, конец).
    2. Иначе (или при ошибке декодирования) скачивает встроенное превью Telegram (thumbnail/thumb).
    3. Если превью тоже нет — возвращает metadata_only, чтобы бот не падал.
    """
    meta = extract_video_metadata(message)

    # 1. Попытка извлечь реальные кадры видео, если есть декодер
    if meta.file_id and has_video_decoder():
        if not meta.file_size or meta.file_size <= max_video_bytes:
            video_bytes = _download_telegram_file(bot, meta.file_id, max_bytes=max_video_bytes)
            if video_bytes:
                raw_frames, backend = extract_video_frames(
                    video_bytes,
                    max_frames=max_frames,
                    duration=meta.duration,
                )
                if raw_frames:
                    encoded = [
                        (base64.b64encode(f).decode("ascii"), detect_image_mime(f, "image/jpeg"))
                        for f in raw_frames
                    ]
                    return VideoReadResult(frames=encoded, source=backend, metadata=meta)

    # 2. Надёжный fallback на Telegram thumbnail / thumb (не требует декодера видео)
    if meta.thumbnail_file_id:
        thumb_bytes = _download_telegram_file(bot, meta.thumbnail_file_id, max_bytes=max_video_bytes)
        if thumb_bytes:
            mime = detect_image_mime(thumb_bytes, "image/jpeg")
            b64 = base64.b64encode(thumb_bytes).decode("ascii")
            return VideoReadResult(frames=[(b64, mime)], source="thumbnail", metadata=meta)

    # 3. Только метаданные (без падений)
    return VideoReadResult(frames=[], source="metadata_only", metadata=meta)


def build_video_vision_content(
    result: VideoReadResult,
    user_name: str,
    caption: str = "",
) -> Optional[List[dict]]:
    """Формирует multimodal content (текст + 1..N image_url) для vision-модели."""
    if not result.frames:
        return None

    meta_str = result.metadata.format_summary()
    caption_part = f" Подпись: '{caption}'." if caption else ""
    kind_lower = result.metadata.kind.lower()

    if len(result.frames) > 1:
        prompt = (
            f"Тут {kind_lower} от пользователя ({user_name}){meta_str}.{caption_part} "
            f"Ниже {len(result.frames)} ключевых кадра из видео (начало, середина, конец). "
            "Посмотри, что конкретно происходит по кадрам (и прочитай текст/титры на экране, если есть), "
            "пойми прикол или ситуацию и отреагируй метко, смешно и в тему от лица персонажа — "
            "опирайся на конкретные видимые детали. НЕ пиши тупые штампы вроде «ты чего с ума сошёл», "
            "«что за бред» или «ну ты даёшь» и не уходи от темы видео! Отвечай СТРОГО на русском!"
        )
    else:
        frame_label = "кадр-превью из видео" if result.source == "thumbnail" else "кадр из видео"
        prompt = (
            f"Тут {kind_lower} от пользователя ({user_name}){meta_str}.{caption_part} "
            f"Ниже {frame_label}. "
            "Разбери, что изображено в кадре (включая текст на экране, если есть), "
            "и выдай живую, смешную и точную реакцию по сути происходящего от лица персонажа. "
            "НЕ пиши шаблоны вроде «ты чего с ума сошёл» или «ерунда какая-то» и не игнорируй кадр! "
            "Отвечай СТРОГО на русском!"
        )

    content: List[dict] = [{"type": "text", "text": prompt}]
    for b64, mime in result.frames:
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{b64}"},
        })
    return content
