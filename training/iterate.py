"""Offline supervised LoRA training and paired validation for the visual recognizer."""
import argparse
import base64
from collections import Counter
from contextlib import contextmanager, nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import time
from zipfile import ZipFile

from batches import eligibility, project_dir, receipts, training_lock, training_rows

import torch
from PIL import Image
from peft import LoraConfig, PeftModel, get_peft_model
from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.images import inference_photo
from app.vision import EVIDENCE_PREFIX, RECOGNITION_PROMPT, ModelError, items
from app.knowledge import RULES


PROMPT_SHA=hashlib.sha256((EVIDENCE_PREFIX+RECOGNITION_PROMPT).encode()).hexdigest()


def fingerprint(folder):
    digest=hashlib.sha256()
    for p in sorted(folder.iterdir()):
        if p.is_file() and p.suffix in (".safetensors",".json",".model",".txt",".jinja") and p.name not in ("training.json","validation.json"):
            digest.update(p.name.encode()+b"\0")
            with p.open("rb") as f:
                for block in iter(lambda:f.read(4*1024*1024),b""):
                    digest.update(block)
    return digest.hexdigest()


@contextmanager
def new_output(dest):
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        stage=Path(temp)/"output"
        stage.mkdir(mode=0o700)
        yield stage
        stage.rename(dest)


def read_set(bundle):
    meta=json.loads(bundle.read("dataset.json"))
    raw=bundle.read("labels.jsonl")
    if meta["format"]!=1 or hashlib.sha256(raw).hexdigest()!=meta["manifest_sha256"]:
        raise ValueError("数据集格式或清单摘要不匹配。")
    rows=[json.loads(s) for s in raw.splitlines()]
    seen=set()
    for r in rows:
        key=r["digest"]
        split="validation" if int(key[:8],16)%5==0 else "train"
        if key in seen or r["split"]!=split:
            raise ValueError("重复图片或训练与验证分组异常。")
        items({"items":r["items"]})
        seen.add(key)
    return meta,rows


def device_type():
    if torch.cuda.is_available():return torch.device("cuda")
    if torch.backends.mps.is_available():return torch.device("mps")
    return torch.device("cpu")


def load_base(base,device):
    dtype=torch.float32
    if device.type=="cuda":
        dtype=torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    elif device.type=="mps":
        dtype=torch.float16
    model=Qwen2_5_VLForConditionalGeneration.from_pretrained(base,dtype=dtype,local_files_only=True)
    return model.to(device),AutoProcessor.from_pretrained(base,local_files_only=True)


def encode(bundle,row,processor,device):
    blob=bundle.read("images/"+row["digest"]+".jpg")
    if hashlib.sha256(blob).hexdigest()!=row["digest"]:
        raise ValueError("照片摘要不匹配。")
    uri=inference_photo("data:image/jpeg;base64,"+base64.b64encode(blob).decode())
    with Image.open(io.BytesIO(base64.b64decode(uri.split(",",1)[1]))) as source:
        image=source.convert("RGB")
    messages=[{"role":"user","content":[{"type":"text","text":EVIDENCE_PREFIX+RECOGNITION_PROMPT},{"type":"image"}]}]
    prompt=processor.apply_chat_template(messages,tokenize=False,add_generation_prompt=True)
    return processor(text=[prompt],images=[image],return_tensors="pt").to(device)


def train(args):
    smoke=args.cmd=="smoke"
    with ZipFile(args.dataset) as bundle:
        meta,records=read_set(bundle)
        if meta.get("manifest_only"):
            raise ValueError("训练需要包含原图的快照。")
        folder=project_dir(args.state_dir,meta["site"]) if not smoke else None
        lock=nullcontext() if smoke else training_lock(folder)
        with lock:
            consumed,last_run=(set(),None) if smoke else receipts(folder)
            batch=None if smoke else eligibility(records,consumed,last_run)
            if batch is not None and not batch["ready"]:
                print(json.dumps({k:v for k,v in batch.items() if k!="new_badcases"},ensure_ascii=False))
                return
            rows=([r for r in records if r["split"]=="train"] if smoke
                  else training_rows(records,batch,consumed,args.seed))
            selection=hashlib.sha256("\n".join(r["digest"] for r in rows).encode()).hexdigest()
            dest=args.output if smoke else folder/"batches"/selection
            with new_output(dest) as out:
                fit(args,bundle,meta,rows,out,batch)
            print("候选已保存："+str(dest))


def fit(args,bundle,meta,rows,out,batch):
    if not any(r["corrections"] for r in rows):
        raise ValueError("训练分组没有人工纠错样本。")
    device=device_type()
    torch.manual_seed(args.seed)
    rng=random.Random(args.seed)
    model,processor=load_base(args.base,device)
    model=get_peft_model(model,LoraConfig(r=8,lora_alpha=16,lora_dropout=0.05,
                        target_modules=["q_proj","v_proj"],bias="none",task_type="CAUSAL_LM"))
    model.config.use_cache=False
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant":False})
    model.train()
    parameters=[p for p in model.parameters() if p.requires_grad]
    optim=torch.optim.AdamW(parameters,lr=args.lr)
    steps=0
    for _ in range(args.epochs):
        rng.shuffle(rows)
        for row in rows:
            inputs=encode(bundle,row,processor,device)
            prompt=inputs["input_ids"]
            answer=json.dumps({"items":row["items"]},ensure_ascii=False,separators=(",",":"))
            tokens=processor.tokenizer.encode(answer,add_special_tokens=False)+[processor.tokenizer.eos_token_id]
            response=prompt.new_tensor([tokens])
            inputs["input_ids"]=torch.cat([prompt,response],dim=1)
            inputs["attention_mask"]=torch.cat([inputs["attention_mask"],torch.ones_like(response)],dim=1)
            labels=torch.cat([torch.full_like(prompt,-100),response],dim=1)
            optim.zero_grad(set_to_none=True)
            loss=model(**inputs,labels=labels,use_cache=False).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(parameters,1.0,error_if_nonfinite=True)
            optim.step()
            steps+=1
    model.save_pretrained(out)
    provenance=out/"training-data"
    provenance.mkdir()
    for name in ("labels.jsonl","dataset.json"):
        (provenance/name).write_bytes(bundle.read(name))
    if batch is not None:
        batch["completed_at"]=int(time.time())
    (provenance/"selected.json").write_text(json.dumps([r["digest"] for r in rows]))
    summary=dict(batch=batch,smoke=batch is None,base_sha=fingerprint(args.base),adapter_sha=fingerprint(out),dataset=meta["manifest_sha256"],
                 site=meta["site"],prompt_sha=PROMPT_SHA,seed=args.seed,epochs=args.epochs,lr=args.lr,images=len(rows),steps=steps,
                 max_side=os.environ["VISION_MAX_SIDE"],last_loss=float(loss.detach()))
    (out/"training.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2))
    print(json.dumps(summary,ensure_ascii=False))

def predict(model,processor,batch,max_new_tokens):
    with torch.inference_mode():
        seq=model.generate(**batch,do_sample=False,max_new_tokens=max_new_tokens)
    text=processor.tokenizer.decode(seq[0,batch["input_ids"].shape[1]:],skip_special_tokens=True).strip()
    try:
        return items(json.loads(text))
    except (ModelError,ValueError):
        return None


def measure(pairs):
    false_pos=Counter()
    missed=Counter()
    invalid=negative_fp=badcase_exact=scene_errors=uncertain=0
    for row,pred in pairs:
        target=row["items"]
        valid=pred is not None
        if not valid:
            invalid+=1
            pred=[]
        truth=Counter(i["code"] for i in target)
        unsure=sum(i["uncertain"] for i in pred)
        uncertain+=unsure
        certain=[i for i in pred if not i["uncertain"]]
        inferred=Counter(i["code"] for i in certain)
        missed.update(truth-inferred)
        false_pos.update(inferred-truth)
        def scenes(rows):return Counter((i["code"],tuple(sorted(i["scenes"]))) for i in rows)
        gt,got=scenes(target),scenes(certain)
        scene_errors+=sum((gt-got).values())+sum((got-gt).values())
        negative_fp+=bool(not target and pred)
        badcase_exact+=bool(row["corrections"] and gt==got and not unsure and valid)
    return dict(missed=dict(missed),false_pos=dict(false_pos),invalid=invalid,negative_fp=negative_fp,
                scene_errors=scene_errors,uncertain=uncertain,badcase_exact=badcase_exact)


def gate(rows,baseline,candidate,min_validation):
    reasons=[]
    if len(rows)<min_validation or not all((any(r["items"] for r in rows),any(not r["items"] for r in rows),
                                            any(r["corrections"] for r in rows))):
        reasons.append("独立验证集样本不足，或缺少有隐患、无隐患、人工纠错覆盖")
    if candidate["invalid"] or candidate["negative_fp"]>baseline["negative_fp"]:
        reasons.append("候选输出无效或负例误报增加")
    for metric in ("missed","false_pos"):
        if any(candidate[metric].get(code,0)>baseline[metric].get(code,0) for code in RULES):
            reasons.append("有类目漏检或误报增加")
            break
    if candidate["scene_errors"]>baseline["scene_errors"] or candidate["uncertain"]>baseline["uncertain"]:
        reasons.append("场景判定或待人工确认数量回退")
    if candidate["badcase_exact"]<=baseline["badcase_exact"]:
        reasons.append("纠错验证图的按类目及场景完全匹配数没有提升")
    return reasons


def verify_adapter(args):
    log=json.loads((args.adapter/"training.json").read_text())
    if fingerprint(args.base)!=log["base_sha"] or fingerprint(args.adapter)!=log["adapter_sha"]:
        raise ValueError("基座或适配器内容已变化。")
    return log


def compare(args):
    log=verify_adapter(args)
    if os.environ["VISION_MAX_SIDE"]!=log["max_side"] or PROMPT_SHA!=log["prompt_sha"]:
        raise ValueError("验证提示词和图像尺寸须与训练设置一致。")
    with ZipFile(args.dataset) as bundle, new_output(args.output) as out:
        meta,records=read_set(bundle)
        if meta["site"]!=log["site"]:
            raise ValueError("训练与验证项目不一致。")
        rows=[r for r in records if r["split"]=="validation"]
        device=device_type()
        scores={}
        if rows:
            model,processor=load_base(args.base,device)
            model=PeftModel.from_pretrained(model,args.adapter).eval()
            baseline=[]
            candidate=[]
            for row in rows:
                batch=encode(bundle,row,processor,device)
                with model.disable_adapter():
                    baseline.append((row,predict(model,processor,batch,args.max_new_tokens)))
                candidate.append((row,predict(model,processor,batch,args.max_new_tokens)))
            scores=dict(baseline=measure(baseline),candidate=measure(candidate))
            with (out/"predictions.jsonl").open("w") as audit:
                for (row,old),(_,new) in zip(baseline,candidate):
                    audit.write(json.dumps(dict(digest=row["digest"],expected=row["items"],baseline=old,candidate=new),
                                          ensure_ascii=False)+"\n")
        reasons=gate(rows,**scores,min_validation=args.min_validation) if rows else ["尚无独立验证图"]
        if log.get("smoke"):
            reasons.append("链路测试权重不可发布")
        result=dict(**scores,base_sha=log["base_sha"],adapter_sha=log["adapter_sha"],dataset=meta["manifest_sha256"],
                    images=len(rows),max_new_tokens=args.max_new_tokens,min_validation=args.min_validation,passed=not reasons,reasons=reasons)
        (out/"validation.json").write_text(json.dumps(result,ensure_ascii=False,indent=2))
        print(json.dumps(result,ensure_ascii=False))


def merge(args):
    log=verify_adapter(args)
    result=json.loads(args.report.read_text())
    if log.get("smoke") or result.get("passed") is not True or any(result.get(k)!=log[k] for k in ("base_sha","adapter_sha")):
        raise ValueError("该候选未通过配对验证。")
    with new_output(args.output) as out:
        base,processor=load_base(args.base,device_type())
        model=PeftModel.from_pretrained(base,args.adapter).merge_and_unload(safe_merge=True)
        model.save_pretrained(out)
        processor.save_pretrained(out)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    subs=parser.add_subparsers(dest="cmd",required=True)
    for cmd in ("train","smoke","compare","merge"):
        sub=subs.add_parser(cmd)
        sub.add_argument("--base",type=Path,required=True,help="本地 Hugging Face Qwen2.5-VL 权重目录")
        if cmd=="train":sub.add_argument("--state-dir",type=Path,required=True)
        else:sub.add_argument("--output",type=Path,required=True)
        if cmd in ("compare","merge"):sub.add_argument("--adapter",type=Path,required=True)
        if cmd!="merge":sub.add_argument("--dataset",type=Path,required=True)
        if cmd in ("train","smoke"):
            sub.add_argument("--seed",type=int,default=41)
            sub.add_argument("--epochs",type=int,default=1)
            sub.add_argument("--lr",type=float,default=0.0001)
        if cmd=="compare":
            sub.add_argument("--min-validation",type=int,default=20)
            sub.add_argument("--max-new-tokens",type=int,default=1536)
        if cmd=="merge":sub.add_argument("--report",type=Path,required=True)
    args=parser.parse_args()
    if getattr(args,"epochs",1)<1 or not 0<getattr(args,"lr",.001)<1 or min(getattr(args,"min_validation",1),getattr(args,"max_new_tokens",1))<1:
        parser.error("轮数、学习率或验证样本下限无效。")
    os.environ.setdefault("VISION_MAX_SIDE","672")
    {"train":train,"smoke":train,"compare":compare,"merge":merge}[args.cmd](args)


if __name__=="__main__":main()
