"""Authenticated API transport to the private speech workers."""
import json
import os
from threading import BoundedSemaphore
from urllib import error, request

from .store import Problem

MAX_BYTES = 30 * 16000 * 2
slots = BoundedSemaphore(1)


def transcribe(env):
    if env.get("CONTENT_TYPE","").split(";")[0] != "application/octet-stream":
        raise Problem(415,"语音须为 16 kHz 单声道 PCM16。")
    try:
        length=int(env.get("CONTENT_LENGTH",""))
    except ValueError:
        raise Problem(411,"缺少语音长度。")
    if not 3200<=length<=MAX_BYTES or length%2:
        raise Problem(413,"请录入 0.1 至 30 秒的语音。")
    if not slots.acquire(blocking=False):
        raise Problem(429,"语音识别繁忙，请稍后重试。")
    try:
        pcm=env["wsgi.input"].read(length)
        if len(pcm)!=length:
            raise Problem(400,"语音不完整，请重新录入。")
        req=request.Request(os.getenv("SPEECH_ENDPOINT","http://speech:8770/transcribe"),data=pcm,
                            headers={"Content-Type":"application/octet-stream"})
        try:
            opener=request.build_opener(request.ProxyHandler({}))
            with opener.open(req,timeout=20) as res:
                result=json.loads(res.read(8193))
                transcript=result["text"]
            if not isinstance(transcript,str) or not 0<len(transcript)<=1000:
                raise ValueError("invalid speech response")
            return transcript
        except error.HTTPError as exc:
            if exc.code==422: raise Problem(422,"未听清语音，请重录或输入文字。") from exc
            if exc.code==429: raise Problem(429,"语音识别繁忙，请稍后重试。") from exc
            raise Problem(503,"语音识别暂时不可用，可重试或输入文字。") from exc
        except (OSError,ValueError,KeyError,TypeError) as exc:
            raise Problem(503,"语音识别暂时不可用，可重试或输入文字。") from exc
    finally:
        slots.release()
