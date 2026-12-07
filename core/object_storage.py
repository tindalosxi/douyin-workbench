"""腾讯云 COS 对象存储适配层（标准库实现，可选启用）。

本地开发不需要任何云配置；配置以下环境变量后即可上传/下载/删除对象：

  LCT_COS_SECRET_ID
  LCT_COS_SECRET_KEY
  LCT_COS_BUCKET            例如 workbench-1250000000
  LCT_COS_REGION            例如 ap-guangzhou
  LCT_COS_PREFIX            可选，默认 lct
  LCT_COS_ENDPOINT          可选，自定义 endpoint（默认按 bucket/region 拼）
  LCT_COS_DOMAIN            可选，CDN/自定义域名，用于生成公开 URL
  LCT_COS_INSECURE=1        仅测试：允许 http endpoint，且不校验证书

只使用 COS XML API 的 SHA1 签名，不依赖第三方 SDK；凭据只从环境读取，
不会写进数据库或日志。
"""
from __future__ import annotations

import hashlib
import hmac
import mimetypes
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass


class ObjectStorageError(RuntimeError):
    def __init__(self, message, status=0, body=""):
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass(frozen=True)
class CosConfig:
    secret_id: str
    secret_key: str
    bucket: str
    region: str
    prefix: str = "lct"
    web_prefix: str = ""
    endpoint: str = ""
    domain: str = ""
    insecure: bool = False

    @property
    def host(self):
        if self.endpoint:
            parsed = urllib.parse.urlparse(self.endpoint)
            return parsed.netloc
        return "%s.cos.%s.myqcloud.com" % (self.bucket, self.region)

    @property
    def base_url(self):
        if self.endpoint:
            return self.endpoint.rstrip("/")
        return "https://" + self.host


def load_config():
    secret_id = (os.environ.get("LCT_COS_SECRET_ID") or "").strip()
    secret_key = (os.environ.get("LCT_COS_SECRET_KEY") or "").strip()
    bucket = (os.environ.get("LCT_COS_BUCKET") or "").strip()
    region = (os.environ.get("LCT_COS_REGION") or "ap-guangzhou").strip()
    endpoint = (os.environ.get("LCT_COS_ENDPOINT") or "").strip()
    return CosConfig(
        secret_id=secret_id,
        secret_key=secret_key,
        bucket=bucket,
        region=region,
        prefix=(os.environ.get("LCT_COS_PREFIX") or "lct").strip().strip("/"),
        web_prefix=(os.environ.get("LCT_COS_WEB_PREFIX") or "").strip().strip("/"),
        endpoint=endpoint,
        domain=(os.environ.get("LCT_COS_DOMAIN") or "").strip().rstrip("/"),
        insecure=os.environ.get("LCT_COS_INSECURE") == "1",
    )


def configured():
    config = load_config()
    return bool(config.secret_id and config.secret_key
                and (config.bucket or config.endpoint))


def status():
    config = load_config()
    return {
        "configured": configured(),
        "bucket": config.bucket,
        "region": config.region,
        "prefix": config.prefix,
        "web_prefix": config.web_prefix,
        "host": config.host if (config.bucket or config.endpoint) else "",
        "domain": config.domain,
        "mode": "cos" if configured() else "local",
        "note": ("COS 已配置；备份/静态资源可上传。" if configured()
                 else "未配置 COS；当前仍使用本地 data/ 目录。"),
    }


def _quote_path(path):
    return urllib.parse.quote("/" + path.lstrip("/"), safe="/~")


def _signature(method, path, headers, secret_id, secret_key, now=None):
    """返回 COS XML API 的 Authorization 头。"""
    start = int(now if now is not None else time.time())
    end = start + 3600
    key_time = "%d;%d" % (start, end)
    sign_time = key_time
    # 只签 host，其他头不参与签名；这是 COS 允许的最小签名集合。
    host = headers.get("Host") or headers.get("host") or ""
    header_list = "host"
    canonical_headers = "host=" + urllib.parse.quote(str(host), safe="")
    canonical_request = "\n".join([method.lower(), _quote_path(path), "", canonical_headers, ""])
    string_to_sign = "\n".join([
        "sha1", sign_time,
        hashlib.sha1(canonical_request.encode("utf-8")).hexdigest(), "",
    ])
    sign_key = hmac.new(secret_key.encode("utf-8"), key_time.encode("utf-8"), hashlib.sha1).digest()
    signature = hmac.new(sign_key, string_to_sign.encode("utf-8"), hashlib.sha1).hexdigest()
    return ("q-sign-algorithm=sha1&q-ak=%s&q-sign-time=%s&q-key-time=%s"
            "&q-header-list=%s&q-url-param-list=&q-signature=%s"
            % (secret_id, sign_time, key_time, header_list, signature))


def _object_key(key, prefix=""):
    clean = str(key or "").strip().lstrip("/")
    prefix = str(prefix or "").strip().strip("/")
    return (prefix + "/" + clean) if prefix else clean


def _request(method, key, data=None, content_type="", cache_control="", timeout=60,
             config=None, prefix=None):
    config = config or load_config()
    if not configured():
        raise ObjectStorageError("COS_NOT_CONFIGURED")
    object_key = _object_key(key, config.prefix if prefix is None else prefix)
    path = "/" + object_key
    headers = {"Host": config.host}
    if data is not None:
        headers["Content-Length"] = str(len(data))
    if content_type:
        headers["Content-Type"] = content_type
    if cache_control:
        headers["Cache-Control"] = cache_control
    headers["Authorization"] = _signature(
        method, path, headers, config.secret_id, config.secret_key)
    request = urllib.request.Request(
        config.base_url + _quote_path(object_key), data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            return response.status, body
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")[:500]
        raise ObjectStorageError("COS_HTTP_%d: %s" % (error.code, body),
                                 status=error.code, body=body) from error
    except urllib.error.URLError as error:
        raise ObjectStorageError("COS_NETWORK: %s" % error.reason) from error


def put_bytes(key, data, content_type="", cache_control="", timeout=60, prefix=None):
    return _request("PUT", key, data=bytes(data), content_type=content_type,
                    cache_control=cache_control, timeout=timeout, prefix=prefix)


def put_file(key, path, content_type="", cache_control="", timeout=120, prefix=None):
    with open(path, "rb") as handle:
        body = handle.read()
    guessed = content_type or mimetypes.guess_type(path)[0] or "application/octet-stream"
    return put_bytes(key, body, content_type=guessed, cache_control=cache_control,
                     timeout=timeout, prefix=prefix)


def get_bytes(key, timeout=60, prefix=None):
    _, body = _request("GET", key, timeout=timeout, prefix=prefix)
    return body


def delete(key, timeout=30, prefix=None):
    return _request("DELETE", key, timeout=timeout, prefix=prefix)


def public_url(key, prefix=None):
    config = load_config()
    object_key = _object_key(key, config.prefix if prefix is None else prefix)
    if config.domain:
        return config.domain + "/" + urllib.parse.quote(object_key, safe="/~")
    return config.base_url + _quote_path(object_key)
