"""OpenAI-compatible LLM client with graceful degradation to local rules."""
import json
import os
import re
import urllib.error
import urllib.request

from . import db, trace


def available(*, vision=False):
    if vision:
        return bool(_connection(vision=True)[1])
    return bool(db.get_setting("llm_api_key", "").strip())


def status():
    s = db.all_settings()
    return {
        "configured": bool(s.get("llm_api_key", "").strip()),
        "base_url": s.get("llm_base_url", ""),
        "model": s.get("llm_model", ""),
        "engine": "llm" if s.get("llm_api_key", "").strip() else "rule",
    }


def _connection(*, vision=False):
    saved = {row["key"]: row["value"] for row in db.query(
        "SELECT key,value FROM settings WHERE key IN "
        "('llm_base_url','llm_api_key','llm_model','llm_vision_base_url','llm_vision_api_key','llm_vision_model')")}
    base = saved.get("llm_base_url", "https://api.deepseek.com/v1").strip().rstrip("/")
    key = saved.get("llm_api_key", "").strip()
    model = saved.get("llm_model", "deepseek-chat")
    if vision:
        model = saved.get("llm_vision_model", "").strip() or model
        vision_base = saved.get("llm_vision_base_url", "").strip().rstrip("/")
        if vision_base:
            base, key = vision_base, saved.get("llm_vision_api_key", "").strip()
    return base, key, model


def _post(path, payload, timeout, *, base, key):
    url = base + path
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
            "User-Agent": "media-workbench/1.0",
        },
        method="POST",
    )
    with trace.http("自定义 AI 接口", path, req, timeout=timeout, model=payload.get("model"),
                    error_ids=trace.envelope_ids) as resp:
        result = json.loads(resp.read().decode("utf-8", "replace"))
        trace.record_response_ids(trace.envelope_ids(result))
        return result


MAX_IMAGE_BYTES = 4 * 1024 * 1024


def _image_part(path):
    """Turn a local image into an OpenAI-compatible data URL part."""
    import base64
    import mimetypes
    try:
        if not path or not os.path.isfile(path):
            return None
        if os.path.getsize(path) > MAX_IMAGE_BYTES:
            return None
        mime = mimetypes.guess_type(path)[0] or "image/jpeg"
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        return {"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (mime, b64)}}
    except OSError:
        return None


def _multimodal(messages, images):
    """Attach images to the last user message (vision models only)."""
    parts = []
    for p in (images or [])[:8]:
        part = _image_part(p)
        if part:
            parts.append(part)
    if not parts:
        return messages
    out = [dict(m) for m in messages]
    if not out:
        return messages
    last = out[-1]
    content = last.get("content")
    text = content if isinstance(content, str) else ""
    out[-1] = {"role": last.get("role", "user"),
               "content": [{"type": "text", "text": text}] + parts}
    return out


def chat(messages, temperature=0.6, max_tokens=3000, json_mode=False,
         images=None, model=None, timeout=None):
    """Returns (text, error). error is None on success.

    `images` switches to a vision model (llm_vision_model, falling back to
    llm_model). Text-only models will reject it — that's why the vision model
    is configurable separately.
    """
    vision = bool(images)
    base, key, configured_model = _connection(vision=vision)
    if not key:
        return None, "LLM_NOT_CONFIGURED"
    timeout = timeout if timeout is not None else int(db.get_setting("llm_timeout", "90") or 90)
    payload = {
        "model": model or configured_model,
        "messages": _multimodal(messages, images) if vision else messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        data = _post("/chat/completions", payload, timeout, base=base, key=key)
        try:
            from . import usage
            used = (data.get("usage") or {})
            usage.record("ai", calls=1,
                         units=int(used.get("total_tokens") or 0))
        except Exception:
            pass
        content = data["choices"][0]["message"]["content"]
        trace.event("result_validated", provider="自定义 AI 接口", operation="/chat/completions",
                    model=trace.safe_model(payload["model"]), has_output=bool(content))
        return content, None
    except urllib.error.HTTPError as e:
        raw = getattr(e, "trace_error_body", None)
        if raw is None:
            with e:
                raw = e.read()
        detail = raw.decode("utf-8", "replace")[:300]
        return None, "HTTP %s: %s" % (e.code, detail)
    except Exception as e:  # network, timeout, malformed response
        if isinstance(e, (KeyError, IndexError, TypeError)):
            trace.event("result_rejected", provider="自定义 AI 接口", operation="/chat/completions",
                        model=trace.safe_model(payload["model"]), category="invalid_response")
        return None, "%s: %s" % (type(e).__name__, str(e)[:300])


def extract_json(text):
    """Tolerate fenced blocks, leading prose, and trailing notes."""
    if not text:
        return None
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = text.find(opener), text.rfind(closer)
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except (ValueError, TypeError):
                continue
    return None


def generate(system, user, fallback, temperature=0.6):
    """JSON-producing call. fallback(ctx) -> dict, invoked when LLM is absent or fails.

    Returns (payload_dict, engine, note).
    """
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    text, err = chat(messages, temperature=temperature, json_mode=True)
    if text:
        parsed = extract_json(text)
        if isinstance(parsed, (dict, list)):
            return parsed, "llm", ""
    ctx = fallback()
    note = "" if err == "LLM_NOT_CONFIGURED" else ("LLM fallback: " + str(err))
    return ctx, "rule", note


def test_connection():
    text, err = chat([{"role": "user", "content": "Reply with exactly: OK"}], max_tokens=16)
    return {"ok": err is None, "detail": err or (text or "").strip()[:100]}
