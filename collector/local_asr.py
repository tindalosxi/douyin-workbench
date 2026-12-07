"""本地 Whisper 转写；输出 JSON，调用方负责记录来源。

参数说明：
- initial_prompt 用简体中文句子引导，能明显减少繁体字和同音字跑偏
- condition_on_previous_text=False 避免前一句错字把后面带串
- 模型优先 small（更准），没有才退回 base / tiny
"""
import json
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from faster_whisper import WhisperModel

root = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'models')


def pick_model():
    """按精度从高到低挑第一个可用的本地模型。"""
    for name, least in (('whisper-small', 180_000_000), ('whisper-base', 145_000_000),
                        ('whisper-tiny', 70_000_000)):
        path = os.path.join(root, name)
        blob = os.path.join(path, 'model.bin')
        if os.path.isfile(blob) and os.path.getsize(blob) >= least:
            return path
    return os.path.join(root, 'whisper-tiny')


def load_model(model_path):
    return WhisperModel(model_path, device="cpu", compute_type="int8", local_files_only=True)


def transcribe_file(path, model_path, ffmpeg="ffmpeg", *, model=None, word_timestamps=True):
    """转写单条视频；传入 model 时复用已加载的模型。"""
    model = model or load_model(model_path)
    rows = []
    transcript_parts = []
    offset = 0.0
    language = "zh"
    with tempfile.TemporaryDirectory(prefix="lct-local-asr-") as folder:
        # 限制送入模型的音频长度，避免长视频在计算频谱时耗尽内存。
        pattern = str(Path(folder) / "audio-%06d.wav")
        subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0",
                        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "segment",
                        "-segment_time", "180", pattern], check=True, timeout=180)
        for chunk in sorted(Path(folder).glob("audio-*.wav")):
            segments, info = model.transcribe(
                str(chunk), language="zh", vad_filter=True, beam_size=5,
                word_timestamps=word_timestamps,
                initial_prompt="以下是普通话简体中文口播，用简体字转写：",
                condition_on_previous_text=False)
            language = info.language
            segments = list(segments)
            if any("\ufffd" in segment.text for segment in segments):
                # 个别切分或解码结果有乱码，改用整段文本重新识别这一段音频。
                retry, _ = model.transcribe(
                    str(chunk), language="zh", vad_filter=True, beam_size=1, word_timestamps=False,
                    initial_prompt="以下是普通话简体中文口播，用简体字转写：",
                    condition_on_previous_text=False)
                alternate = list(retry)
                if alternate and all("\ufffd" not in segment.text for segment in alternate):
                    segments = alternate
            for segment in segments:
                transcript_parts.append(segment.text)
                words = segment.words
                if not words or any("\ufffd" in word.word for word in words):
                    rows.append({"start": round(offset + segment.start, 3),
                                 "end": round(offset + segment.end, 3), "text": segment.text})
                    continue
                for word in words:
                    rows.append({"start": round(offset + word.start, 3),
                                 "end": round(offset + word.end, 3), "text": word.word})
            with wave.open(str(chunk), "rb") as audio:
                offset += audio.getnframes() / audio.getframerate()
    return {"text": "".join(transcript_parts).strip(), "language": language, "segments": rows}


def transcribe_files(paths, model_path, ffmpeg="ffmpeg", *, word_timestamps=True):
    """一个进程内按顺序转写多条视频，模型只加载一次。单条失败不影响其余。"""
    model = load_model(model_path)
    results = []
    for path in paths:
        try:
            data = transcribe_file(path, model_path, ffmpeg, model=model,
                                   word_timestamps=word_timestamps)
            results.append({"path": path, **data})
        except Exception as exc:                                    # noqa: BLE001
            results.append({"path": path, "text": "", "segments": [],
                            "error": type(exc).__name__ + ": " + str(exc)[:200]})
    return results


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--many":
        manifest = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        model_path = sys.argv[3] if len(sys.argv) > 3 else pick_model()
        ffmpeg = sys.argv[4] if len(sys.argv) > 4 else "ffmpeg"
        payload = {"results": transcribe_files(
            manifest.get("paths") or [], model_path, ffmpeg,
            word_timestamps=manifest.get("word_timestamps", True))}
        print(json.dumps(payload, ensure_ascii=True))
    else:
        model_path = sys.argv[2] if len(sys.argv) > 2 else pick_model()
        ffmpeg = sys.argv[3] if len(sys.argv) > 3 else "ffmpeg"
        print(json.dumps(transcribe_file(sys.argv[1], model_path, ffmpeg), ensure_ascii=True))
