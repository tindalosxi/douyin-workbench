"""Unified execution engine.

Three selectable backends, with automatic graceful degradation:

  local  - built-in rule engine, offline, zero dependency
  llm    - any OpenAI-compatible endpoint (DeepSeek / 方舟 / 百炼 / Ollama)
  codex  - local `codex exec` CLI, uses the user's own Codex login/quota,
           supports -i image attachments for multimodal shot analysis
"""
import json
import os
import shutil
import subprocess
import tempfile
import time

from . import db, llm, trace

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODES = ("auto", "local", "llm", "codex")
LABELS = {"auto": "自动（Codex 优先）", "local": "本地规则引擎",
          "llm": "自定义模型（OpenAI 兼容）", "codex": "Codex CLI · 自动执行"}
_VERSION_CACHE = {"at": 0, "value": None}
# Codex 额度/鉴权失败后短时间内不再重试，否则每个任务都要白等 20–40 秒才回退本地规则
_CODEX_BREAK = {"at": 0.0, "err": "", "until": 0.0}
_CODEX_BREAK_SECONDS = 600          # 超时一类的临时故障，10 分钟后自动重试
_CODEX_DOWN_SECONDS = 6 * 3600      # 余额不足 / 鉴权失败要人工处理，冷却 6 小时


def human_error(err):
    """把引擎返回的技术错误翻成用户能照着处理的一句话。空错误返回空串。"""
    raw = (err or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if "insufficient balance" in low or "402" in low or ("403" in low and "balance" in low):
        return "Codex 中转返回 403（余额不足）。请给 Codex 中转充值/续期，或在「连接设置 → AI 引擎」改用自定义模型并填 API Key。"
    if "403" in low and "forbidden" in low:
        return "Codex 中转拒绝了请求（403）。请检查 Codex 中转的订阅或额度，或在「连接设置」改用自定义模型。"
    if "401" in low or "unauthorized" in low or "invalid_api_key" in low:
        return "引擎鉴权失败（401）。请重新登录 Codex CLI，或检查「连接设置」里的 API Key。"
    if "timeout" in low:
        return "AI 生成超时，没有在限定时间内返回。可缩短输入后重试，或在「连接设置」调大超时秒数。"
    if "not_found" in low:
        return "没有找到 codex 命令。请在「连接设置 → AI 引擎」指定 codex 路径，或改用自定义模型。"
    if "spawn_failed" in low:
        return "AI 引擎启动失败：" + raw[:120]
    if "rate limit" in low or "429" in low:
        return "引擎被限流（429），请稍后再试。"
    return "AI 引擎没有返回结果：" + raw[:140]


def _codex_break_seconds(err):
    """余额不足/鉴权失败这类要人工处理，冷却久一点；超时类 10 分钟后可重试。"""
    low = (err or "").lower()
    fatal = ("insufficient balance", "403", "401", "unauthorized", "forbidden",
             "spawn_failed", "not_found", "not found", "invalid_api_key")
    return _CODEX_DOWN_SECONDS if any(k in low for k in fatal) else _CODEX_BREAK_SECONDS


def _codex_break_load():
    """重启后继承上次的熔断状态，避免每次开服都白等一轮 27 秒。"""
    if _CODEX_BREAK["until"]:
        return
    try:
        until = float(db.get_setting("codex_blocked_until", "0") or 0)
        reason = db.get_setting("codex_blocked_reason", "") or ""
    except Exception:
        return
    if until > time.time():
        _CODEX_BREAK.update({"at": until - _CODEX_BREAK_SECONDS, "err": reason, "until": until})


def _codex_break_set(err, seconds=None):
    now = time.time()
    seconds = seconds or _codex_break_seconds(err)
    _CODEX_BREAK.update({"at": now, "err": err, "until": now + seconds})
    try:
        db.set_settings({"codex_blocked_until": str(int(now + seconds)),
                         "codex_blocked_reason": (err or "")[:200]})
    except Exception:
        pass


def _codex_break_clear():
    _CODEX_BREAK.update({"at": 0.0, "err": "", "until": 0.0})
    try:
        db.set_settings({"codex_blocked_until": "0", "codex_blocked_reason": ""})
    except Exception:
        pass


def _codex_blocked():
    _codex_break_load()
    if _CODEX_BREAK["until"] and time.time() < _CODEX_BREAK["until"]:
        return True, _CODEX_BREAK["err"] or "CODEX_COOLDOWN"
    return False, ""


def mode():
    m = db.get_setting("executor_mode", "auto").strip()
    return m if m in MODES else "auto"


def codex_bin():
    configured = db.get_setting("codex_bin", "").strip().strip('"')
    if configured and os.path.isfile(configured):
        return configured
    # Windows 上 npm 生成的 `codex` 是 sh 脚本（给 Git Bash 用的），
    # 直接 subprocess 起会报 "不是有效的 Win32 应用"，所以优先 .cmd/.exe
    names = ("codex.exe", "codex.cmd", "codex") if os.name == "nt" else ("codex",)
    for name in names:
        p = shutil.which(name)
        if p:
            return p
    base = os.path.join(os.environ.get("USERPROFILE", r"C:\Users\Administrator"),
                        r".workbuddy\binaries\node\versions\22.22.2-6")
    order = ("codex.cmd", "codex.exe", "codex") if os.name == "nt" else ("codex",)
    for name in order:
        p = os.path.join(base, name)
        if os.path.isfile(p):
            return p
    return ""


def _codex_command(args):
    """把 codex 的启动方式拼好：.cmd 要走 cmd /c，其它直接调。"""
    b = codex_bin()
    if not b:
        return []
    if os.name == "nt" and b.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", b] + list(args)
    return [b] + list(args)


def _codex_environment():
    """Codex 的 zero provider 从 ZERO_API_KEY 取密钥。

    服务进程通常由桌面快捷方式启动，拿不到 Codex 登录 shell 里的环境变量；
    这里从本机 Codex auth.json 读取同一把密钥补上，避免每个 AI 任务都静默降级。
    不写日志、不返回密钥本身。
    """
    env = os.environ.copy()
    if env.get("ZERO_API_KEY", "").strip():
        return env
    try:
        import pathlib
        auth = pathlib.Path.home() / ".codex" / "auth.json"
        if auth.is_file():
            value = json.loads(auth.read_text(encoding="utf-8"))
            key = str(value.get("OPENAI_API_KEY") or "").strip()
            if key:
                env["ZERO_API_KEY"] = key
    except (OSError, ValueError, TypeError):
        pass
    return env


def codex_version(timeout=12):
    if _VERSION_CACHE["value"] and time.time() - _VERSION_CACHE["at"] < 120:
        return _VERSION_CACHE["value"]
    b = codex_bin()
    if not b:
        return ""
    try:
        p = subprocess.run(_codex_command(["--version"]), capture_output=True, timeout=timeout,
                           env=_codex_environment())
        out = p.stdout.decode("utf-8", "replace").strip()
        value = out.splitlines()[-1].strip() if out else ""
        if not value:
            err = p.stderr.decode("utf-8", "replace")
            value = next((l.strip() for l in err.splitlines()
                          if "codex-cli" in l.lower()), "")
    except Exception:
        value = ""
    _VERSION_CACHE.update({"at": time.time(), "value": value})
    return value


def status():
    ver = codex_version()
    blocked, why = _codex_blocked()
    current = mode()
    order = {"auto": ("codex", "llm", "local"), "codex": ("codex", "llm", "local"),
             "llm": ("llm", "local"), "local": ("local",)}[current]
    engines = [
        {"key": "auto", "label": LABELS["auto"], "available": True,
         "detail": "Codex 优先 → 自定义模型 → 本地规则"},
        {"key": "local", "label": LABELS["local"], "available": True,
         "detail": "离线可用 · 统计 / 规则 / FFmpeg 实测"},
        {"key": "llm", "label": LABELS["llm"], "available": llm.available(),
         "detail": (db.get_setting("llm_model", "") or "未配置 API Key")},
        {"key": "codex", "label": LABELS["codex"], "available": bool(ver) and not blocked,
         "detail": (ver or "未找到 codex 命令") if not blocked else "冷却中：" + human_error(why)},
    ]
    # 当前这次调用实际会由谁来跑：跳过冷却中的 Codex、跳过没配置的自定义模型
    effective = "local"
    for eng in order:
        if eng == "codex" and ver and not blocked:
            effective = "codex"
            break
        if eng == "llm" and llm.available():
            effective = "llm"
            break
    return {"mode": current, "label": LABELS[current], "engines": engines,
            "order": list(order), "effective": effective,
            "effective_label": LABELS[effective],
            "codex": {"bin": codex_bin(), "version": ver,
                      "workdir": workdir(), "model": db.get_setting("codex_model", "").strip(),
                      "blocked": blocked, "blocked_reason": why,
                      "blocked_until": _CODEX_BREAK["until"],
                      "blocked_hint": human_error(why) if blocked else ""},
            "llm": {"configured": llm.available(),
                    "model": db.get_setting("llm_model", "")}}


def workdir():
    return db.get_setting("codex_workdir", "").strip().strip('"') or BASE


def _codex(prompt, images=None, timeout=None, json_hint=True, reasoning_effort=None, standalone=False,
           interactive=False, output_schema=None):
    blocked, why = _codex_blocked()
    if blocked:
        return None, why
    b = codex_bin()
    if not b:
        return None, "CODEX_NOT_FOUND"
    timeout = int(timeout or db.get_setting("codex_timeout", "180") or 180)
    with tempfile.TemporaryDirectory(prefix="lct-codex-") as td:
        out = os.path.join(td, "last.txt")
        cwd = td if standalone else workdir()
        cmd = _codex_command(["exec", "--skip-git-repo-check",
               "-s", db.get_setting("codex_sandbox", "read-only").strip() or "read-only",
               "-C", cwd, "-o", out, "--color", "never"])
        if standalone:
            cmd += ["--ephemeral"]
        if output_schema is not None:
            schema_path = os.path.join(td, "output-schema.json")
            with open(schema_path, "w", encoding="utf-8") as schema:
                json.dump(output_schema, schema, ensure_ascii=False)
            cmd += ["--output-schema", schema_path]
        model = db.get_setting("codex_model", "").strip()
        if model:
            cmd += ["-m", model]
        if reasoning_effort:
            cmd += ["-c", "model_reasoning_effort=" + json.dumps(reasoning_effort)]
        extra = db.get_setting("codex_extra_args", "").strip()
        if extra:
            cmd += extra.split()
        for img in (images or [])[:8]:
            if img and os.path.isfile(img):
                cmd += ["-i", os.path.abspath(img)]
        cmd += ["-"]
        final = prompt
        if json_hint and output_schema is None:
            final += ("\n\n【输出要求】只输出严格 JSON，不要 markdown 代码块，不要解释。"
                      "无法从给定材料确认的内容写「待核实」，禁止编造数据、商品名或口播。")
        try:
            p = trace.process("Codex CLI", "文本生成", cmd, model=model, input=final.encode("utf-8"),
                               capture_output=True, timeout=timeout, cwd=cwd, env=_codex_environment())
        except subprocess.TimeoutExpired:
            if not interactive:
                _codex_break_set("CODEX_TIMEOUT_%ds" % timeout)
            return None, "CODEX_TIMEOUT_%ds" % timeout
        except OSError as e:
            _codex_break_set("CODEX_SPAWN_FAILED: %s" % e)
            return None, "CODEX_SPAWN_FAILED: %s" % e
        text = ""
        if os.path.isfile(out):
            with open(out, "r", encoding="utf-8", errors="replace") as f:
                text = f.read().strip()
        if not text:
            tail = p.stderr.decode("utf-8", "replace")[-260:].replace("\n", " ")
            # 不管额度、鉴权还是 CLI 异常，空结果就进入冷却，
            # 避免每个任务都先白等 30 秒再回退本地规则。
            _codex_break_set("CODEX_EMPTY: " + tail[:140])
            return None, "CODEX_EMPTY (exit %s): %s" % (p.returncode, tail)
        _codex_break_clear()
        return text, None


def test_codex():
    # 手动测试视为一次重新探测，清掉熔断，否则永远显示冷却中
    _codex_break_clear()
    text, err = _codex("只回复两个字：OK", timeout=90, json_hint=False)
    return {"ok": bool(text), "detail": (text or err or "")[:200],
            "version": codex_version(), "bin": codex_bin()}


def text(prompt, images=None, timeout=None, json_hint=True, selected_mode=None, reasoning_effort=None, standalone=False,
         interactive=False, output_schema=None):
    """Generate free text. Returns (text, engine, error). Degrades across engines."""
    order = {"auto": ("codex", "llm", "local"),
             "codex": ("codex", "llm", "local"),
             "llm": ("llm", "local"),
             "local": ("local",)}[selected_mode or mode()]
    errs = []
    deadline = time.monotonic() + timeout if interactive and timeout else None
    trace.event("route_evaluated", candidates=list(order))
    for eng in order:
        remaining = int(deadline - time.monotonic() + .999) if deadline else timeout
        if deadline and remaining <= 0:
            break
        if eng == "codex":
            trace.event("route_selected", provider="Codex CLI")
            codex_options = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
            if standalone:
                codex_options["standalone"] = True
            if interactive:
                codex_options["interactive"] = True
            if output_schema is not None:
                codex_options["output_schema"] = output_schema
            t, e = _codex(prompt, images, remaining, json_hint, **codex_options)
            if t:
                try:
                    from . import usage
                    usage.record("ai", calls=1, units=0)   # 本地 Codex 不产生 token 账单
                except Exception:
                    pass
                return t, "codex", ""
            errs.append(e or "CODEX_FAILED")
            trace.event("route_failed", provider="Codex CLI", category="codex_unavailable")
        elif eng == "llm" and llm.available(vision=bool(images)):
            trace.event("route_selected", provider="自定义 AI 接口")
            kwargs = {"timeout": remaining, "max_tokens": 600} if interactive else {}
            t, e = llm.chat([{"role": "user", "content": prompt}],
                            temperature=0.6, json_mode=json_hint,
                            images=images, **kwargs)
            if t:
                return t, "llm", ""
            errs.append(e or "LLM_FAILED")
            trace.event("route_failed", provider="自定义 AI 接口", category="llm_unavailable")
        elif eng == "llm":
            trace.event("route_skipped", provider="自定义 AI 接口", category="not_configured")
    return None, "local", "; ".join(errs)


def generate(system, user, fallback, temperature=0.6, images=None, reasoning_effort=None, standalone=False):
    """Drop-in replacement for llm.generate. Returns (payload, engine, note)."""
    m = mode()
    if m == "local":
        trace.event("route_selected", provider="本地规则")
        return fallback(), "local", ""
    prompt = (system or "") + "\n\n" + (user or "")
    options = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
    if standalone:
        options["standalone"] = True
    txt, eng, err = text(prompt, images=images, json_hint=True, **options)
    if txt:
        parsed = llm.extract_json(txt)
        if isinstance(parsed, (dict, list)):
            return parsed, eng, ""
        note = "模型返回非 JSON，已按文本保留：" + txt[:200]
        return {"text": txt}, eng, note
    # Degrade: try a configured OpenAI-compatible endpoint, then local rules.
    if m in ("codex", "auto") and llm.available():
        trace.event("route_selected", provider="自定义 AI 接口", operation="重试生成")
        payload, sub, note = llm.generate(system, user, fallback, temperature=temperature)
        if sub == "llm":
            return payload, "llm", "Codex 不可用，已降级到自定义模型。" + (note or "")
    trace.event("route_selected", provider="本地规则", operation="降级生成")
    return fallback(), "local", "执行引擎降级到本地规则：" + err
