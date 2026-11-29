"""Mandarin transcription within the deployment. No audio or transcript is logged."""
import json
import os
from http import HTTPStatus
from threading import BoundedSemaphore

from vosk import KaldiRecognizer, Model, SetLogLevel

SetLogLevel(-1)
model=Model(os.getenv("SPEECH_MODEL","/models/mandarin"))
slots=BoundedSemaphore(1)
MAX_BYTES=960000


def application(env,start_response):
    def reply(status,body):
        raw=json.dumps(body,ensure_ascii=False).encode()
        start_response(f"{status} {HTTPStatus(status).phrase}",[("Content-Type","application/json"),("Content-Length",str(len(raw))),("Cache-Control","no-store")])
        return [raw]
    if env["PATH_INFO"]=="/readyz" and env["REQUEST_METHOD"]=="GET":
        return reply(200,{"ready":True})
    if env["PATH_INFO"]!="/transcribe" or env["REQUEST_METHOD"]!="POST": return reply(404,{})
    if env.get("CONTENT_TYPE")!="application/octet-stream": return reply(415,{})
    try:
        length=int(env.get("CONTENT_LENGTH",""))
    except ValueError:
        return reply(411,{})
    if not 3200<=length<=MAX_BYTES or length%2: return reply(413,{})
    if not slots.acquire(blocking=False): return reply(429,{})
    try:
        decoder=KaldiRecognizer(model,16000)
        parts=[]
        while length:
            chunk=env["wsgi.input"].read(min(8000,length))
            if not chunk: return reply(400,{})
            length-=len(chunk)
            if decoder.AcceptWaveform(chunk): parts.append(json.loads(decoder.Result())["text"])
        parts.append(json.loads(decoder.FinalResult())["text"])
        text="".join("".join(parts).split())
        return reply(200,{"text":text}) if text else reply(422,{})
    finally:
        slots.release()
