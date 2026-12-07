"""FFmpeg-driven shot segmentation: 8fps 32x32 gray rawvideo -> frame deltas -> cuts.

No numpy / OpenCV / Python imaging dependency. Numeric fields are measured;
semantic fields are explicitly marked as pending a vision model instead of being
invented.
"""
import json
import base64
import math
import os
import re
import statistics
import subprocess
import tempfile
import urllib.error
import urllib.request
import uuid
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import chinese_text, db, trace

FRAME_SIZE = 32 * 32
MAX_SECONDS = 900
_FRAME_WORKERS = ThreadPoolExecutor(max_workers=3, thread_name_prefix="storyboard-frame")


def _run(cmd, timeout=300):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout, shell=False)


def probe(path):
    exe = db.get_setting("ffprobe_bin", "ffprobe")
    cmd = [exe, "-v", "error", "-show_streams", "-show_format",
           "-of", "json", path]
    try:
        p = _run(cmd, 60)
    except FileNotFoundError:
        return None, "FFPROBE_NOT_FOUND"
    except subprocess.TimeoutExpired:
        return None, "FFPROBE_TIMEOUT"
    if p.returncode != 0:
        return None, p.stderr.decode("utf-8", "replace")[:300]
    try:
        data = json.loads(p.stdout.decode("utf-8", "replace"))
    except ValueError:
        return None, "FFPROBE_BAD_OUTPUT"
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    dur = float(data.get("format", {}).get("duration") or v.get("duration") or 0)
    fps = 0
    raw = v.get("avg_frame_rate", "0/1")
    try:
        num, den = raw.split("/")
        fps = round(float(num) / float(den), 2) if float(den) else 0
    except (ValueError, ZeroDivisionError):
        pass
    return {
        "duration": round(dur, 2), "fps": fps,
        "width": v.get("width", 0), "height": v.get("height", 0),
        "codec": v.get("codec_name", ""),
        "has_audio": any(stream.get("codec_type") == "audio" for stream in data.get("streams", [])),
        "bitrate": int(data.get("format", {}).get("bit_rate") or 0),
    }, None


def _frame_stats(raw):
    b = raw[:FRAME_SIZE]
    if len(b) < FRAME_SIZE:
        return None
    mean = sum(b) / FRAME_SIZE
    var = sum((x - mean) ** 2 for x in b) / FRAME_SIZE
    return mean, math.sqrt(var), b


def _delta(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / FRAME_SIZE


def _representative_frame(exe, path, middle, frame_path):
    try:
        result = _run([exe, "-v", "error", "-ss", "%.3f" % middle, "-i", path,
                       "-frames:v", "1", "-q:v", "4", "-y", frame_path], 60)
        if result.returncode == 0 and os.path.isfile(frame_path):
            return "data/frames/" + os.path.basename(frame_path)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def segment(path, threshold=None, fps=8, max_seconds=MAX_SECONDS, detailed=False):
    """Returns (list_of_shots, meta, error)."""
    info, err = probe(path)
    if err:
        return [], {}, err
    duration = min(info["duration"] or 0, max_seconds)
    if duration < 0.2:
        return [], info, "VIDEO_TOO_SHORT"
    exe = db.get_setting("ffmpeg_bin", "ffmpeg")
    cmd = [exe, "-v", "error", "-i", path, "-an",
           "-vf", "fps=%d,scale=32:32,format=gray" % fps,
           "-t", str(duration), "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    try:
        p = _run(cmd, 420)
    except FileNotFoundError:
        return [], info, "FFMPEG_NOT_FOUND"
    except subprocess.TimeoutExpired:
        return [], info, "FFMPEG_TIMEOUT"
    if p.returncode != 0:
        return [], info, p.stderr.decode("utf-8", "replace")[:300]
    buf = p.stdout
    total = len(buf) // FRAME_SIZE
    if not total:
        return [], info, "NO_FRAMES_DECODED"
    frames = []
    for i in range(total):
        st = _frame_stats(buf[i * FRAME_SIZE:(i + 1) * FRAME_SIZE])
        if st:
            frames.append(st)
    deltas = [0.0] + [_delta(frames[i - 1][2], frames[i][2]) for i in range(1, len(frames))]
    series = deltas[1:] or [0.0]
    # Robust baseline: hard cuts are outliers, so mean/std (which the cuts
    # themselves inflate) must not drive the threshold. Median + MAD does.
    med = statistics.median(series)
    mad = statistics.median([abs(d - med) for d in series])
    mean = statistics.mean(series)
    std = statistics.pstdev(series) if len(series) > 1 else 0
    user_thr = float(threshold if threshold is not None
                     else db.get_setting("scene_threshold", "28") or 28)
    cut_thr = max(user_thr, med + 3.0 * mad, 12.0)
    cuts = [0]
    min_gap = max(1, math.ceil(fps * 0.4))
    for i, delta in enumerate(deltas[1:], 1):
        if delta <= cut_thr or duration - i / fps < 0.25:
            continue
        if i - cuts[-1] >= min_gap:
            cuts.append(i)
        elif len(cuts) > 1 and delta > deltas[cuts[-1]]:
            cuts[-1] = i
    cuts.append(len(frames))
    detected = set(cuts)
    if detailed:
        try:
            scene = _run([exe, "-hide_banner", "-nostats", "-i", path, "-t", str(duration), "-an",
                          "-vf", "scale=96:96,scdet=threshold=9", "-f", "null", "-"], 90)
            if not scene.returncode:
                for at in re.findall(rb"lavfi\.scd\.time:\s*([\d.]+)", scene.stderr):
                    cut = round(float(at) * fps)
                    if 0 < cut < len(frames) and all(abs(cut - old) >= min_gap for old in detected):
                        detected.add(cut)
        except (OSError, subprocess.TimeoutExpired):
            pass
        cuts = sorted(detected)
        # 长连续镜头按约 8 秒拆成分析段，保留真实切点的来源。
        max_frames = fps * 8
        cuts = [point for start, end in zip(cuts, cuts[1:])
                for point in [start + round((end - start) * i / math.ceil((end - start) / max_frames))
                              for i in range(math.ceil((end - start) / max_frames))]] + [cuts[-1]]
    shots = []
    frame_dir = os.path.join(db.DATA_DIR, "frames")
    os.makedirs(frame_dir, exist_ok=True)
    tag = uuid.uuid4().hex[:8]
    frame_jobs = []
    for idx in range(len(cuts) - 1):
        s, e = cuts[idx], cuts[idx + 1]
        start, end = round(s / fps, 2), round(duration if e == len(frames) else min(e / fps, duration), 2)
        seg_brightness = statistics.mean(f[0] for f in frames[s:e])
        seg_contrast = statistics.mean(f[1] for f in frames[s:e])
        seg_motion = statistics.mean(deltas[s + 1:e]) if e > s + 1 else 0
        motion_label = "高动态" if seg_motion > 25 else ("中动态" if seg_motion > 10 else "静态")
        middle = start + (end - start) / 2
        frame_path = os.path.join(frame_dir, "%s_%03d.jpg" % (tag, idx + 1))
        frame_jobs.append((middle, frame_path))
        shots.append({
            "idx": idx + 1, "start": start, "end": end,
            "boundary": "开始" if not s else "检测切点" if s in detected else "长镜细分",
            "duration": round(end - start, 2),
            "framing": "待视觉模型判定",
            "motion": "%s（帧差 %.1f）" % (motion_label, seg_motion),
            "subtitle": "",
            "description": "第 %d 镜｜%.1fs–%.1fs｜平均亮度 %.0f/255｜画面复杂度 %.0f｜%s" % (
                idx + 1, start, end, seg_brightness, seg_contrast, motion_label),
            "prompt": "竖屏 9:16 短视频分镜，第 %d 镜，时长 %.1f 秒，%s镜头，"
                      "平均亮度 %.0f/255，画面层次 %s，真实拍摄质感，浅景深，自然光，"
                      "主体占位居中偏上，留出字幕安全区" % (
                          idx + 1, end - start, motion_label, seg_brightness,
                          "丰富" if seg_contrast > 45 else "简洁"),
            "brightness": round(seg_brightness, 1),
            "contrast": round(seg_contrast, 1),
            "motion_value": round(seg_motion, 1),
            "delta": round(deltas[s] if s < len(deltas) else 0, 1),
        })
    if len(frame_jobs) == 1:
        shots[0]["frame"] = _representative_frame(exe, path, *frame_jobs[0])
    else:
        futures = [_FRAME_WORKERS.submit(_representative_frame, exe, path, *job) for job in frame_jobs]
        for shot, future in zip(shots, futures):
            shot["frame"] = future.result()
    meta = dict(info)
    meta.update({"sampled_frames": len(frames), "cut_threshold": round(cut_thr, 2),
                 "delta_mean": round(mean, 2), "delta_std": round(std, 2),
                 "sampled_duration": round(duration, 2), "sampling_fps": fps})
    return shots, meta, None


def make_clip(path, shot, video_id):
    """生成可独立播放的片段，缓存按保存的视频和分段主键定位。"""
    clip_dir = os.path.join(db.DATA_DIR, "clips")
    os.makedirs(clip_dir, exist_ok=True)
    from hashlib import sha256

    if not os.path.isfile(path):
        return ""
    key = sha256(("%s|%s|%s|%s" % (os.path.realpath(path), os.path.getmtime(path),
                                   shot["start"], shot["duration"])).encode("utf-8")).hexdigest()[:20]
    dest = os.path.join(clip_dir, "%d-%d-%s.mp4" % (video_id, shot["id"], key))
    if os.path.isfile(dest) and os.path.getsize(dest):
        return dest
    tmp = dest + "." + uuid.uuid4().hex + ".mp4"
    try:
        result = _run([db.get_setting("ffmpeg_bin", "ffmpeg"), "-v", "error", "-ss", str(shot["start"]),
                       "-i", path, "-t", str(shot["duration"]), "-map", "0:v:0", "-map", "0:a?",
                       "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                       "-c:a", "aac", "-movflags", "+faststart", "-y", tmp], 60)
        if result.returncode or not os.path.isfile(tmp):
            return ""
        os.replace(tmp, dest)
        return dest
    except (OSError, subprocess.TimeoutExpired):
        return ""
    finally:
        if os.path.isfile(tmp):
            os.unlink(tmp)


def video_subtitles(path):
    """读取视频容器里的文字字幕。"""
    try:
        result = _run([db.get_setting("ffmpeg_bin", "ffmpeg"), "-v", "error", "-nostdin",
                       "-i", path, "-map", "0:s:0", "-t", "600", "-f", "srt", "-"], 45)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode:
        return ""
    blocks = re.split(r"\r?\n\s*\r?\n", result.stdout.decode("utf-8", "replace"))
    lines = []
    for block in blocks:
        parts = block.splitlines()
        if len(parts) >= 3 and "-->" in parts[1]:
            text = re.sub(r"<[^>]+>", "", " ".join(parts[2:])).strip()
            if text and (not lines or text != lines[-1]):
                lines.append(text)
    return chinese_text.simplify("\n".join(lines))


def _local_asr_model_dir():
    for root in (db.DATA_DIR, os.path.join(db.BASE_DIR, "data")):
        for name, size in (("whisper-base", 145000000), ("whisper-tiny", 75000000)):
            path = os.path.join(root, "models", name)
            model = os.path.join(path, "model.bin")
            if os.path.isfile(model) and os.path.getsize(model) >= size:
                return path
    return ""


def _local_asr_runtime():
    return os.path.expanduser(r'~\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe')


def asr_status():
    if db.get_setting("asr_provider", "auto") == "aliyun":
        return "aliyun" if all(db.get_setting(key, "").strip()
                              for key in ("asr_aliyun_base_url", "asr_aliyun_api_key")) else "unconfigured"
    if db.get_setting("llm_api_key", "").strip():
        return "remote"
    if os.path.isfile(_local_asr_runtime()) and _local_asr_model_dir():
        return "local"
    return "unconfigured"


def local_asr_source():
    return 'asr_local_whisper_base' if os.path.basename(_local_asr_model_dir()) == 'whisper-base' else 'asr_local_whisper_tiny'


def asr_source(prefer_local=False):
    if db.get_setting("asr_provider", "auto") == "aliyun":
        return "asr_aliyun"
    if db.get_setting("llm_api_key", "").strip() and not (prefer_local and _local_asr_model_dir()):
        return "asr"
    return local_asr_source()


def _aliyun_transcribe(path):
    base = db.get_setting("asr_aliyun_base_url", "").rstrip("/")
    key = db.get_setting("asr_aliyun_api_key", "").strip()
    if not base or not key:
        return "", [], "ASR_ALIYUN_UNCONFIGURED"
    try:
        # 180 秒的单声道 WAV 编码后低于百炼的 10 MB 请求限制。
        with tempfile.TemporaryDirectory(prefix="lct-aliyun-asr-") as tmp:
            pattern = str(Path(tmp) / "audio-%05d.wav")
            result = _run([db.get_setting("ffmpeg_bin", "ffmpeg"), "-v", "error", "-i", path, "-vn",
                           "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "segment",
                           "-segment_time", "180", pattern], 300)
            if result.returncode:
                return "", [], "AUDIO_EXTRACT_FAILED"
            parts = []
            for chunk in sorted(Path(tmp).glob("audio-*.wav")):
                audio = "data:audio/wav;base64," + base64.b64encode(chunk.read_bytes()).decode("ascii")
                model = "qwen3-asr-flash"
                body = {"model": model, "stream": False, "messages": [{"role": "user", "content": [
                    {"type": "input_audio", "input_audio": {"data": audio}}]}]}
                request = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode("utf-8"),
                    headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"}, method="POST")
                with trace.http("阿里云百炼", "/chat/completions", request, timeout=180, model=model) as response:
                    choice = json.loads(response.read())["choices"][0]
                if choice.get("finish_reason") != "stop":
                    return "", [], "ASR_ALIYUN_INCOMPLETE"
                text = choice["message"]["content"].strip()
                if text:
                    parts.append(text)
        transcript = "\n".join(parts)
        return transcript, [], None if transcript else "ASR_EMPTY"
    except Exception as exc:
        status = exc.code if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
        return "", [], "ASR_ALIYUN_" + str(status)


def transcribe_details(path, prefer_local=False):
    """返回整段文本、可用的分段时间戳和错误。"""
    text, segments, error = _transcribe_details(path, prefer_local)
    return chinese_text.simplify(text), [
        {**segment, "text": chinese_text.simplify(segment["text"])}
        if isinstance(segment, dict) and isinstance(segment.get("text"), str) else segment
        for segment in segments
    ], error


def _transcribe_details(path, prefer_local):
    if db.get_setting("asr_provider", "auto") == "aliyun":
        return _aliyun_transcribe(path)
    model_dir = _local_asr_model_dir()
    if not db.get_setting("llm_api_key", "").strip() or (prefer_local and model_dir):
        runtime = _local_asr_runtime()
        script = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'collector', 'local_asr.py')
        if not os.path.isfile(runtime) or not model_dir:
            return "", [], "ASR_LOCAL_UNAVAILABLE"
        try:
            ffmpeg = db.get_setting("ffmpeg_bin", "ffmpeg")
            result = trace.process("本地 Whisper", "转写音频", [runtime, script, path, model_dir, ffmpeg],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
            if result.returncode:
                return "", [], "ASR_LOCAL_FAILED: " + result.stderr.decode('utf-8', 'replace')[-300:]
            payload = json.loads(result.stdout.decode('utf-8', 'replace'))
            text = (payload.get('text') or '').strip()
            return text, payload.get('segments') or [], None if text else 'ASR_EMPTY'
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            return '', [], 'ASR_LOCAL_FAILED: ' + str(exc)[:160]
    exe = db.get_setting("ffmpeg_bin", "ffmpeg")
    audio_dir = os.path.join(db.DATA_DIR, "frames")
    os.makedirs(audio_dir, exist_ok=True)
    wav = os.path.join(audio_dir, "asr_%s.wav" % uuid.uuid4().hex[:8])
    p = _run([exe, "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", "16000",
              "-t", "600", "-y", wav], 300)
    if p.returncode != 0:
        return "", [], "AUDIO_EXTRACT_FAILED"
    try:
        boundary = "----workbench" + uuid.uuid4().hex
        with open(wav, "rb") as f:
            audio = f.read()
        body = b""
        for name, value in (("model", "whisper-1"), ("language", "zh")):
            body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                     % (boundary, name, value)).encode()
        body += ("--%s\r\nContent-Disposition: form-data; name=\"file\"; "
                 "filename=\"audio.wav\"\r\nContent-Type: audio/wav\r\n\r\n" % boundary).encode()
        body += audio + ("\r\n--%s--\r\n" % boundary).encode()
        base = db.get_setting("llm_base_url", "").rstrip("/")
        req = urllib.request.Request(
            base + "/audio/transcriptions", data=body,
            headers={"Content-Type": "multipart/form-data; boundary=" + boundary,
                     "Authorization": "Bearer " + db.get_setting("llm_api_key", "")},
            method="POST")
        with trace.http("自定义 AI 接口", "/audio/transcriptions", req, timeout=180, model="whisper-1") as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        text = (data.get("text") or "").strip()
        return text, data.get("segments") or [], None if text else "ASR_EMPTY"
    except Exception as e:
        return "", [], "ASR_%s: %s" % (type(e).__name__, str(e)[:160])
    finally:
        try:
            os.remove(wav)
        except OSError:
            pass


def transcribe(path):
    text, _, error = transcribe_details(path)
    return text, error


def transcribe_many(paths, *, word_timestamps=True):
    """一个本地进程内批量转写多条视频，复用同一份模型。

    返回 {path: (text, segments, error)}。只用于本地 Whisper；其它引擎返回空字典，
    由调用方回退到逐条转写。
    """
    paths = [path for path in paths if path]
    if not paths:
        return {}
    model_dir = _local_asr_model_dir()
    runtime = _local_asr_runtime()
    script = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'collector', 'local_asr.py')
    if not os.path.isfile(runtime) or not model_dir:
        return {path: ("", [], "ASR_LOCAL_UNAVAILABLE") for path in paths}
    with tempfile.TemporaryDirectory(prefix="lct-asr-manifest-") as folder:
        manifest = os.path.join(folder, "manifest.json")
        with open(manifest, "w", encoding="utf-8") as handle:
            json.dump({"paths": paths, "word_timestamps": bool(word_timestamps)}, handle, ensure_ascii=False)
        try:
            result = trace.process("本地 Whisper", "批量转写音频",
                                   [runtime, script, "--many", manifest, model_dir,
                                    db.get_setting("ffmpeg_bin", "ffmpeg")],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=300 + 300 * len(paths))
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {path: ("", [], "ASR_LOCAL_FAILED: " + type(exc).__name__) for path in paths}
        if result.returncode:
            error = "ASR_LOCAL_FAILED: " + result.stderr.decode("utf-8", "replace")[-300:]
            return {path: ("", [], error) for path in paths}
        try:
            payload = json.loads(result.stdout.decode("utf-8", "replace"))
        except ValueError:
            return {path: ("", [], "ASR_LOCAL_FAILED: invalid output") for path in paths}
    output = {}
    for item in payload.get("results") or []:
        path = item.get("path")
        if not path:
            continue
        text = chinese_text.simplify((item.get("text") or "").strip())
        output[path] = (text, item.get("segments") or [],
                        item.get("error") or (None if text else "ASR_EMPTY"))
    for path in paths:
        output.setdefault(path, ("", [], "ASR_EMPTY"))
    return output


def align_transcript(shots, transcript, segments=None):
    """使用时间戳对齐，纯文本逐字稿按句估算。"""
    if segments and shots:
        boundaries = [s["end"] for s in shots]
        first = shots[0]["start"]
        for shot in shots:
            shot["subtitle"] = ""
        for part in segments:
            midpoint = (float(part["start"]) + float(part["end"])) / 2
            if first <= midpoint < boundaries[-1]:
                shot = shots[bisect_right(boundaries, midpoint)]
                shot["subtitle"] += part["text"]
        for shot in shots:
            shot["subtitle"] = shot["subtitle"].strip()
        return shots
    text = (transcript or "").strip()
    if not text or not shots:
        return shots
    parts = [p.strip() for p in re.split(r"(?<=[。！？!?；;\n])", text) if p.strip()]
    if not parts:
        parts = [text]
    total = sum(s["duration"] for s in shots) or 1
    boundaries = [s["end"] - shots[0]["start"] for s in shots]

    grouped = [[] for s in shots]
    chars = sum(map(len, parts))
    pos = 0
    for part in parts:
        midpoint = (pos + len(part) / 2) * total / chars
        index = min(len(shots) - 1, bisect_right(boundaries, midpoint))
        grouped[index].append(part)
        pos += len(part)
    for shot, sentences in zip(shots, grouped):
        shot["subtitle"] = "".join(sentences)
    return shots


def analyze(path, transcript="", threshold=None, do_asr=False, detailed=False):
    shots, meta, err = segment(path, threshold=threshold, detailed=detailed)
    if err:
        return None, err
    asr_note, segments = "", []
    if not transcript and do_asr:
        if meta.get("has_audio") is False:
            asr_note = "视频无音轨"
        else:
            transcript, segments, asr_err = transcribe_details(path)
            asr_note = asr_err or "ASR 已完成"
    shots = align_transcript(shots, transcript, segments)
    video_id = db.insert("videos", {
        "name": os.path.basename(path), "path": path,
        "duration": meta.get("duration", 0), "fps": meta.get("fps", 0),
        "width": meta.get("width", 0), "height": meta.get("height", 0),
        "transcript": transcript,
    })
    for s in shots:
        db.insert("shots", {
            "video_id": video_id, "idx": s["idx"], "start": s["start"],
            "end": s["end"], "duration": s["duration"], "framing": s["framing"],
            "motion": s["motion"], "subtitle": s["subtitle"],
            "description": s["description"], "prompt": s["prompt"], "frame": s["frame"],
            "brightness": s["brightness"], "contrast": s["contrast"], "boundary": s["boundary"],
            "motion_value": s["motion_value"], "delta": s["delta"],
        })
    return {
        "video_id": video_id, "meta": meta, "shots": shots,
        "transcript": transcript, "asr_note": asr_note,
        "transcript_alignment": "timestamp" if segments else "estimated" if transcript else "",
        "note": "时长/切点/亮度/对比度/帧差为实测；景别、画面语义、字幕为待填项，"
                "可接入多模态模型或粘贴逐字稿后补全。",
    }, None
