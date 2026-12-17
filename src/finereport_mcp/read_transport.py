"""One bounded read-only request to an operator-configured endpoint. No redirect, proxy or cookies."""
from __future__ import annotations

from http.client import HTTPSConnection,HTTPConnection
from time import monotonic
from urllib.parse import urlsplit


def trusted_base(base):
    url=urlsplit(base)
    if (url.scheme not in ("http","https") or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment or "\\" in base or
            any(ord(ch)<33 for ch in base) or (url.scheme=="http" and url.hostname not in ("127.0.0.1","localhost","::1"))):
        raise ValueError("远程服务需要 HTTPS，本地仅允许环回地址")
    return url


def request_bytes(base,path,headers,timeout,limit):
    url=trusted_base(base)
    if not path.startswith("/") or path.startswith("//") or len(path)>16384:
        raise ValueError("无效请求路径")
    end=monotonic()+timeout
    conn=(HTTPSConnection if url.scheme=="https" else HTTPConnection)(url.hostname,url.port,timeout=timeout)
    def remaining():
        delay=end-monotonic()
        if delay<=0:
            raise TimeoutError("读取超时")
        return delay
    try:
        conn.connect()
        sock=conn.sock
        sock.settimeout(remaining())
        conn.request("GET",path,headers={**headers,"Accept-Encoding":"identity"})
        sock.settimeout(remaining())
        with conn.getresponse() as response:
            status=response.status
            mime=response.getheader("Content-Type","")
            if 300<=status<400:
                # Never follow a redirect with authentication headers.
                location=response.getheader("Location","").lower()
                return (401 if "login" in location or "signin" in location else status),mime,b""
            if status == 401 or (status == 403 and not mime.lower().startswith("application/json")) or status>=500:
                return status,mime,b""
            length=response.getheader("Content-Length")
            if length is not None and not 0<=int(length)<=limit:
                raise ValueError("响应过大")
            if response.getheader("Content-Encoding","identity").casefold()!="identity":
                raise ValueError("不接受压缩传输")
            body=bytearray()
            while not response.isclosed():
                sock.settimeout(remaining())
                chunk=response.read1(min(65536,limit+1-len(body)))
                if not chunk:
                    break
                body.extend(chunk)
                if len(body)>limit:
                    raise ValueError("响应过大")
            remaining()
            if length is not None and len(body)!=int(length):
                raise ValueError("响应不完整")
            return status,mime,bytes(body)
    finally:
        conn.close()